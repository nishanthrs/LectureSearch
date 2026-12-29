# LectureSearch Web Server Design Notes

Summary of the web server design discussion: event loops, thread pools, request data flow, serialization/deserialization, and what happens under traffic bursts. See `backend/README.md` for the implemented Drogon server and `transcription_pipeline/DATA_MODEL.md` for the Typesense schema.

## Framework choice

The backend is a C++20 **Drogon** HTTP server exposing one endpoint: `GET /search`. Drogon runs non-blocking event loops (`epoll` on Linux, `kqueue` on macOS) via the `trantor` library, supports C++20 coroutines, and includes an asynchronous HTTP client used to call Typesense.

Alternatives considered:
- **Proxygen** (Meta/Facebook C++ HTTP framework): same event-loop-per-worker-thread model, with a clean `Session → Codec → Transaction → Handler` architecture and heavy use of move semantics; depends on Folly/fbthrift and is heavily Linux-oriented, so build/ops cost is high for this project.
- **cpp-httplib**: blocking thread-per-request; simplest to write, fine for small traffic, but no async model.
- **Apache Thrift**: an RPC framework (IDL → generated client/server stubs, binary protocols over raw sockets), not an HTTP/REST web framework; browsers can't call it directly and Typesense already speaks HTTP/JSON. Not used.

## Thread model: I/O threads are CPU threads

Drogon and Proxygen both run **one event loop per I/O thread**; parsing/serialization/handler code runs on that thread. There is no separate hidden CPU pool for HTTP/JSON serde by default.

| | Drogon | Proxygen `HTTPServer` |
|---|---|---|
| Default I/O worker threads | 1 (`setThreadNum` default) | 1 (`HTTPServerOptions.threads = 1`) |
| Auto-detect cores | `setThreadNum(0)` → `std::thread::hardware_concurrency()` | `threads = 0` → `folly::available_concurrency()` |
| Extra threads | Main thread runs a separate event loop | Calling thread runs the main event base + a 1-thread accept executor in addition to `threads` workers |
| Guidance | Docs: number is usually ≤ CPU cores | Header note: 0 = 1 thread per CPU |

**Do not add “way more” I/O threads than cores.** Each event-loop thread is a real CPU thread doing parsing, routing, handler steps, JSON building, and response serialization. Concurrency comes from non-blocking multiplexing (one loop can serve thousands of open sockets), not from thread count. Oversubscribing adds context switches, cache pressure, per-thread memory/event-loop overhead, and does not increase throughput once cores are busy. Keep threads ≈ cores (e.g. 16 on the M4 Max; maybe fewer when co-located with MLX/ffmpeg). If a handler must block or do heavy CPU work, offload it to a separate bounded worker pool instead of inflating the I/O thread count.

*NOTE: **In thrift services at Meta, there are actually more I/O threads than cores.** This is because the parsing, serde, routing work is delegated to a separate CPU thread pool on Thrift that handle the actual CPU work and thrift I/O threads literally only do I/O work: reading from and writing data to sockets.*

## Architecture: one event loop per core

```
                    incoming HTTP connections (clients)
                    /       |         |        \
                   v        v         v         v
        ┌─────────────────┐   ┌─────────────────┐   ┌─────────────────┐
        │  IO Thread 1    │   │  IO Thread 2    │   │  IO Thread N    │
        │  (CPU core 1)   │   │  (CPU core 2)   │   │  (CPU core N)   │
        │                 │   │                 │   │                 │
        │  Event loop     │   │  Event loop     │   │  Event loop     │
        │  epoll/kqueue   │   │  epoll/kqueue   │   │  epoll/kqueue   │
        │  ready queue    │   │  ready queue    │   │  ready queue    │
        │  parked coros   │   │  parked coros   │   │  parked coros   │
        └───────┬─────────┘   └───────┬─────────┘   └───────┬─────────┘
                │                     │                     │
                └────────── async HttpClient pool ──────────┘
                           (keep-alive connections)
                                      │
                                      v
                        ┌───────────────────────────┐
                        │ Typesense cluster         │
                        │ (CPU / memory bound)      │
                        └───────────────────────────┘
```

- Each client connection is assigned to one event-loop thread and stays there (no per-connection locking).
- Each loop owns its own kernel readiness set (`epoll`/`kqueue`), ready queue, and the coroutine frames of requests currently awaiting I/O on that loop.
- On a 16-core machine with `setThreadNum(0)` / `BACKEND_THREADS=0`, 16 loop threads run in parallel across cores; each loop itself is single-threaded.
- Drogon's async `HttpClient` sockets run on an event loop as well (for this simple server, clients use the app's main event loop); when Typesense replies, the awaiting coroutine resumes. The request-handling loop is free while waiting either way.

## Inside one event loop: non-blocking sockets + coroutines

```
EVENT LOOP THREAD (one core)
────────────────────────────────────────────────────────────────────────
while running:
    events = epoll_wait / kevent(fd_set, timeout)   # sleeps until >=1 socket ready
                                                     # (or a timer/queue wakeup)
    for each ready event:
        if readable:  recv_nonblocking()   # EAGAIN if nothing there → skip
                      append bytes to per-connection buffer
        if writable:  send_nonblocking()   # partial write → keep residual buffer,
                                           # register writability again
        resume coroutines/callbacks that became runnable
```

What “non-blocking / multiplexing” means: a socket with no data is just an fd registered with `epoll`/`kqueue`; the kernel notifies the loop when it becomes readable/writable. One thread can therefore manage thousands of idle or slow connections without one thread per connection. Parsing, routing, handler code, and JSON serde run only when events actually deliver data — but they are **CPU work on that loop thread**, so long/blocking code stalls every connection on that loop.

## Request data flow under heavy traffic

```
TIME ───────────────────────────────────────────────────────────────────────►

Conn A (request arrives)
  │ [1] socket readable → recv bytes → HTTP parse (deserialize request)
  │ [2] route GET /search → validate query params/filters
  │ [3] build Typesense GET request (query params) → start async HTTP call
  │     coroutine A hits co_await → PARKED (buffers + coroutine frame in memory;
  │     no thread is blocked)
  │
Conn B (request arrives while A waits)
  │ [4] loop handles another ready event → recv → parse → route
  │ [5] start async Typesense call for B → coroutine B PARKED
  │
Conn C (slow client / writable event)
  │ [6] write buffered response bytes for C (partial → stays writable-registered)
  │
Typesense response for A arrives
  │ [7] event loop wakes on Typesense socket event / client callback
  │ [8] coroutine A RESUMED:
  │       receive/parse Typesense JSON → forward JSON response
  │       serialize HTTP response → non-blocking write to client A
  │       (if client slow: buffer residual bytes, register writability)
  │
Conn D (request arrives) → same cycle ...
```

Important nuances:
- At any moment one loop thread executes one piece of CPU code; many requests can be parked/in flight awaiting Typesense or client sockets. They interleave only at yield points (`co_await` / socket ready events); synchronous code between yields is not preempted.
- **CPU-bound/blocking work is not async.** A synchronous/blocking Typesense call, heavy JSON parsing/serialization, or blocking computation blocks every connection on that loop. Keep per-request CPU small (small DTOs; simdjson is an option later), use the async HTTP client, and offload blocking/CPU-heavy work to a separate worker pool.
- **Parked requests are not free.** Each parked coroutine holds request/response buffers, coroutine state, and an HTTP-client slot/queue entry. Without limits, memory and client latency grow under load.
- **Slow clients:** writes can be partial (`EAGAIN`); the loop buffers residual bytes and registers writability rather than blocking. Large/slow responses consume buffer memory and need bounds.

## Traffic bursts, backpressure, and bottlenecks

```
~ burst of search requests
   │
   ▼
Drogon IO loops ── parse/validate as fast as CPU allows ──► coroutines await Typesense
   │                                                          (parked, bounded by semaphore)
   │  Backpressure: MAX_INFLIGHT_TYPESENSE limit (atomic counter)
   │       ├── slot free → pick least-loaded HttpClient from pool → async GET Typesense
   │       └── limit hit → fail fast 429 JSON {"error": "overloaded..."}
   │
   │  HttpClient pool (TYPESENSE_POOL_SIZE, keep-alive, 1 in-flight/connection)
   │       └── if all busy, selection picks least-loaded; load beyond capacity queues/waits
   │
   ▼
Typesense cluster: fixed CPU/memory/thread capacity + its own queue
   → when saturated: search_time_ms ↑, CPU ↑ (often ~100%), then errors/timeouts
   → backend timeout (TYPESENSE_TIMEOUT_SECONDS) returns 504; upstream errors → 502
```

Async I/O frees threads while waiting, but it does **not** create capacity at Typesense. If unlimited requests are accepted, waiting moves into parked coroutines and client buffers until memory/latency fail. Mitigations:
- Bound concurrency to Typesense (semaphore / client pool; reject excess with 429/503 + Retry-After or short bounded wait).
- Timeouts on every upstream call (implemented: `TYPESENSE_TIMEOUT_SECONDS`) and Typesense query limits (`per_page`, `max_facet_values`, `search_cutoff_ms` if needed).
- Rate limiting per client/IP/API key; frontend debounce + cancel stale requests.
- Cache popular queries/facets (channel list, playlist list, autocomplete prefixes) in an LRU with TTL.
- Circuit breaker + limited jittered retries; avoid retry storms when Typesense is slow.
- Scale the bottleneck: Typesense read replicas/CPU/memory; keep 2–3× headroom.

### Detecting overload

- **Backend**: latency to Typesense (p50/p95/p99), total `/search` latency, error/timeout counts, 429/5xx rate, in-flight count/semaphore occupancy, client pool busy connections, process CPU/memory.
- **Typesense**: `search_time_ms` vs client-side time (difference = queue/network/connection wait), QPS, error rate, slow-request logs, `/metrics.json` and `/stats.json` (CPU, memory, thread/queue metrics), container CPU throttling.
- **CPU utilization is supporting evidence, not the only signal**: latency rises before CPU hits 100% as queues form; Typesense can also slow on memory/I/O/lock contention while CPU is not pinned. Alert on SLO p95 latency, error rate, in-flight saturation, and Typesense CPU (>70–80%).
- Load-test `/search` (`wrk`/`k6`) to find sustainable QPS at target p95; our local Typesense queries are ~1–4 ms for this dataset but must be measured under concurrency on the real cluster.

## Implemented backend summary

`backend/src/main.cc` implements the design above:

- Drogon server, `GET /search`; IO thread count `BACKEND_THREADS=0` → `hardware_concurrency()`.
- Coroutine handler (`Task<>` + `co_await client->sendRequestCoro(...)`).
- Pool of `TYPESENSE_POOL_SIZE` (default 32) async `HttpClient` connections with least-outstanding selection; keep-alive reuse.
- Global `MAX_INFLIGHT_TYPESENSE` bound (default 32) → 429 when exceeded.
- Upstream timeout `TYPESENSE_TIMEOUT_SECONDS` (default 2.0) → 504 on timeout, 502 on connection/upstream errors.
- Whitelisted metadata filters → Typesense `filter_by` (channel, channel_id, playlist_title/playlist, playlist_id, language, transcript_source/source, min_view_count); query params `q`, `page`, `per_page`, `group_by_video`, `group_limit`.
- Typesense API key read from `TYPESENSE_API_KEY` / `TYPESENSE_API_KEY_FILE` / local gitignored `transcription_pipeline/.typesense/api-key` (never hardcoded, never sent to clients).
- Typesense JSON response is passed through with its status code / content type.
