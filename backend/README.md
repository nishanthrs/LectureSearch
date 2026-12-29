# LectureSearch Backend (C++ / Drogon)

Small C++20 Drogon web server with one endpoint: `GET /search`. It translates keyword + metadata filters into a Typesense search query and awaits the async Typesense HTTP client from a coroutine. Design discussion and diagrams: [`WEB_SERVER_DESIGN.md`](WEB_SERVER_DESIGN.md).

## Prerequisites

- macOS/Linux with a C++20 compiler and CMake (`cmake`; `brew install drogon cmake` on macOS installs Drogon).
- Local Typesense running and transcription logs indexed:

```sh
./transcription_pipeline/typesense_local.sh start
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.audio.search_index transcription_pipeline/audio/logs
# optional: index webpages and books too
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.webpages.search_index transcription_pipeline/webpages/logs
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.epub.search_index transcription_pipeline/epub/logs
```

## Build & run

From the repository root:

```sh
cmake -S backend -B backend/build -DCMAKE_BUILD_TYPE=Release
cmake --build backend/build -j
./backend/build/lecture_search_backend
```

The binary looks for the Typesense API key in this order:
1. `TYPESENSE_API_KEY` env var
2. file at `TYPESENSE_API_KEY_FILE`
3. local gitignored key file `transcription_pipeline/.typesense/api-key` (also tries relative paths from `backend/` and `backend/build/`)

The key is only sent server-side to Typesense, never to clients.

## Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `BACKEND_HOST` | `127.0.0.1` | Listen address |
| `BACKEND_PORT` | `8080` | Listen port |
| `BACKEND_THREADS` | `0` (hardware cores) | Drogon IO event-loop threads |
| `TYPESENSE_HOST` | `127.0.0.1` | Typesense host |
| `TYPESENSE_PORT` | `8108` | Typesense port |
| `TYPESENSE_PROTOCOL` | `http` | `https` enables TLS |
| `TYPESENSE_API_KEY` / `TYPESENSE_API_KEY_FILE` | local key file | Typesense API key |
| `TYPESENSE_COLLECTION` | `transcript_segments` | Video transcript search collection |
| `TYPESENSE_WEBPAGE_COLLECTION` | `webpage_passages` | Webpage passage search collection |
| `TYPESENSE_BOOK_COLLECTION` | `book_passages` | Book passage search collection |
| `TYPESENSE_POOL_SIZE` | `32` | Async HTTP client pool size |
| `MAX_INFLIGHT_TYPESENSE` | pool size (`32`) | Max concurrent Typesense calls; excess → 429 |
| `TYPESENSE_TIMEOUT_SECONDS` | `2.0` | Per-request upstream timeout; timeout → 504 |
| `CORS_ORIGIN` | `*` | `Access-Control-Allow-Origin` value for browser clients (set to your frontend origin in production) |

### Backpressure vs upstream connection pool (two independent features)

The backend has two separate mechanisms that are easy to conflate:

1. **Backpressure / admission control — `MAX_INFLIGHT_TYPESENSE` + atomic `inflight` counter**
   - Implemented with a single `std::atomic<size_t>` (`fetch_add` before the upstream call, RAII `InflightGuard` `fetch_sub` on every exit path, including timeouts/errors).
   - Checks/consumes 1 slot for `type=videos|webpages|books` and 3 slots for `type=both`/`type=all` (three concurrent Typesense calls). If admitting would exceed `MAX_INFLIGHT_TYPESENSE`, the request is rejected immediately with `429` before calling Typesense.
   - This is **only about bounding in-flight work** to protect the backend (parked coroutines/memory) and Typesense from bursts. It is O(1) and does not depend on the client pool/vector at all.

2. **Upstream connection pool — `TYPESENSE_POOL_SIZE` + `clients` vector (like a DB connection pool)**
   - Each Drogon `HttpClient` owns one keep-alive HTTP connection and, with Drogon's default `pipeliningDepth_ = 0`, allows **one in-flight request at a time**; additional requests queue in that client's internal buffer.
   - A single shared client would serialize all Typesense searches through one connection (head-of-line blocking). A fixed pool of `TYPESENSE_POOL_SIZE` clients enables concurrent keep-alive connections, reuses TCP connections across requests, and checks out an idle/least-loaded client via `pick_client()` (round-robin start via atomic `next_client`, scanning `outstandingRequests()`).
   - The pool also **bounds upstream resource usage** (sockets/file descriptors/`HttpClient` objects) to a fixed number allocated at startup, independent of the backpressure limit.

They are configured separately: the default `MAX_INFLIGHT_TYPESENSE == TYPESENSE_POOL_SIZE == 32` aligns them. If `MAX_INFLIGHT_TYPESENSE > TYPESENSE_POOL_SIZE`, requests beyond pool capacity are admitted and then wait inside a busy `HttpClient`'s buffer (queueing/latency) instead of receiving `429`; if lower, excess requests are shed early while some pool connections may sit idle. `pick_client()` is an O(pool_size) scan over a tiny fixed vector (32 entries, negligible vs. multi-ms Typesense calls); client checkout is not the backpressure check.

## API

### `GET /search`

All parameters are optional; no `q` means browse with `q=*`.

| Query param | Maps to Typesense | Notes |
|---|---|---|
| `type` (alias `search_type`) | selects collection(s) | `videos` (default), `webpages`, `books`, or `both` (alias `all`) |
| `q` | `q` | Keyword query (max 1000 chars; default `*`) |
| `video_id` | `video_id:=...` | Filter to a single video (videos) |
| `channel` | `filter_by=channel:=`...`` | Channel name filter |
| `channel_id` | `channel_id:=...` | Channel id filter |
| `playlist_title` (alias `playlist`) | `playlist_titles:=...` | Playlist name filter |
| `playlist_id` | `playlist_ids:=...` | Playlist id filter |
| `min_view_count` | `view_count:>N` | Non-negative integer |
| `language` | `language:=...` | ISO language code |
| `transcript_source` (alias `source`) | `transcript_source:=...` | `local` or `openrouter` |
| `page` | `page` | ≥ 1, default 1 |
| `per_page` | `per_page` | 1–100, default 20 |
| `group_by_video` | `group_by=video_id` | `true`/`false`, default false |
| `group_limit` | `group_limit` | 1–50, default 3 (used with group_by_video) |
| `sort_by` | `sort_by` | `relevance` (default); `segment_index` ascending transcript order (videos only); `passage_index` ascending book passage order (books only) |
| `domain` | `domain:=...` | Webpage domain filter (e.g. `blog.janestreet.com`) |
| `author` | `author:=...` | Webpage or book author filter |
| `site_name` | `site_name:=...` | Webpage site name filter |
| `extractor` | `extractor:=...` | Webpage or book extractor filter (`GenericExtractor`, `JaneStreetBlogExtractor`, `UberBlogExtractor`, `EpubExtractor`, `PdfExtractor`) |
| `page_id` | `page_id:=...` | Filter webpage passages to a single page |
| `publisher` | `publisher:=...` | Book publisher filter |
| `isbn` | `isbn:=...` | Book ISBN filter |
| `format` | `format:=...` | Book format filter (`epub` or `pdf`) |
| `book_id` | `book_id:=...` | Filter book passages to a single book |

Response shape:
- `type=videos`, `type=webpages`, or `type=books` returns the raw Typesense search response for that collection.
- `type=both` (or `type=all`) runs all three Typesense searches concurrently (`drogon::when_all` on three coroutines) and returns `{"videos": <typesense response>, "webpages": <typesense response>, "books": <typesense response>}`.
- Webpage passage hits include `passage_url` (appends `#:~:text=...` or `#anchor` to the page URL so clicking scrolls to the exact matched text), plus `anchor`, `text_fragment`, `char_start`, `char_end`, `heading`, `domain`, `title`, `author`, etc.
- Book passage hits include `book_id`, `passage_index`, `location_type` (`page` or `loc`), `page_number` (PDF), `loc` (EPUB reading-order character location), `char_start`, `char_end`, `heading`, plus denormalized book metadata (`title`, `author`, `publisher`, `published_date`, `published_ts`, `isbn`, `format`, `page_count`, `passage_count`, `word_count`).

Fixed query settings: `prefix=true`, `text_match_type=max_score`, `highlight_full_fields=content` (`<mark>...</mark>` tags). Videos use `query_by=content` and sort by `_text_match:desc,view_count:desc` (or `segment_index:asc`); webpages/books use `query_by=content,heading` with weights `3,1` and sort by `_text_match:desc,word_count:desc` (or `passage_index:asc` for books). The Typesense JSON response (hits/grouped_hits/found/highlights, etc.) is returned as-is with the upstream status code.

Example requests:

```sh
# Keyword search
curl -sG "http://127.0.0.1:8080/search" \
  --data-urlencode "q=peak finding" \
  --data-urlencode "per_page=5"

# Channel + minimum views filter
curl -sG "http://127.0.0.1:8080/search" \
  --data-urlencode "q=performance" \
  --data-urlencode "channel=Jane Street" \
  --data-urlencode "min_view_count=1000"

# Group matching segments by video
curl -sG "http://127.0.0.1:8080/search" \
  --data-urlencode "q=netflix" \
  --data-urlencode "group_by_video=true" \
  --data-urlencode "group_limit=2"

# Fetch one page of a video's full transcript in segment order
curl -sG "http://127.0.0.1:8080/search" \
  --data-urlencode "q=*" \
  --data-urlencode "video_id=HtSuA80QTyo" \
  --data-urlencode "sort_by=segment_index" \
  --data-urlencode "per_page=100" \
  --data-urlencode "page=1"

# Search web page passages
curl -sG "http://127.0.0.1:8080/search" \
  --data-urlencode "q=microservice architecture" \
  --data-urlencode "type=webpages" \
  --data-urlencode "domain=martinfowler.com"

# Search book passages
curl -sG "http://127.0.0.1:8080/search" \
  --data-urlencode "q=attention mechanism" \
  --data-urlencode "type=books" \
  --data-urlencode "format=epub" \
  --data-urlencode "per_page=5"

# Fetch one page of a book's full passages in order (for the side panel)
curl -sG "http://127.0.0.1:8080/search" \
  --data-urlencode "q=*" \
  --data-urlencode "type=books" \
  --data-urlencode "book_id=559069fe5bcd4958" \
  --data-urlencode "sort_by=passage_index" \
  --data-urlencode "per_page=100" \
  --data-urlencode "page=1"

# Search videos + webpages + books in parallel (alias: type=all)
curl -sG "http://127.0.0.1:8080/search" \
  --data-urlencode "q=microservices" \
  --data-urlencode "type=both" \
  --data-urlencode "group_by_video=true" \
  --data-urlencode "group_limit=3"
```

Errors are JSON `{"error": "..."}`:

- `400` invalid parameter value
- `429` overloaded (`MAX_INFLIGHT_TYPESENSE` reached)
- `502` Typesense unreachable / upstream failure
- `504` Typesense request timed out
