# LectureSearch Pipeline Design Notes (Current + Future)

Reference for pipeline architecture tradeoffs and future stages. For the search schema and query model see [`DATA_MODEL.md`](DATA_MODEL.md).

## Measured baseline (per ~1-hour lecture)

From the logs in `transcription_pipeline/logs` (53–56 min videos) and local benchmarks:

| Stage | Measured |
|---|---|
| Local MLX Whisper inference | 49.5–58.5 s (~55–65× realtime) |
| OpenRouter transcription request (single chunk) | ~15.4 s |
| Audio download / MP3 convert | ~4.7 s / ~4.7 s |
| Log write (160–282 KB, SSD) | ~0.2–0.3 ms |
| Parse log + build Typesense docs | 3–10 ms |
| Segment docs JSON payload | 0.47–0.93 MB/video |
| Bulk Typesense index (delete + batched upsert) | 0.19–0.31 s/video (668–1,236 segments) |

Napkin-math reference numbers used below (sirupsen/napkin-math, Oct–Dec 2026): memory seq read 30–200 GiB/s, SSD seq read/write 5/3 GiB/s, HDD seq read 200 MiB/s, same-zone network 32 KiB = 250 µs, CPU JSON serialize ~1 GiB/s, blob zonal read 128 KiB = 20 ms.

## Decision: logging to disk vs in-memory vs streaming per segment

**Conclusion: keep writing the `.log` file (canonical/rebuildable source of truth), then bulk-index per video. Memory-vs-disk is noise.**

- Disk vs memory per byte is 6–1,000×, but the data is only ~0.2–0.3 MB (log) / ~0.5–0.9 MB (docs JSON) per hour of video:
  - 160 KB log read: memory ~5 µs, SSD ~32 µs, HDD ~0.8 ms, blob zonal ~20 ms latency.
  - Log write: ~0.05 ms SSD (measured 0.2 ms for 282 KB).
- The Python parse/build (~3–10 ms) is larger than the disk read; the Typesense bulk write (~0.2–0.3 s) dominates post-processing. Both are <1% of transcription (15–75 s/video).
- Keeping the log on disk gives durability, replay/rebuild (`--recreate`), failure isolation (Typesense outage doesn't lose expensive transcription), and lets indexing be retried/backfilled.
- Skipping the disk re-read (index from in-memory `TranscriptResult`) saves only ~3–10 ms/video. Optional if indexing in-process; not worth removing the log.
- **Do not stream one HTTP request per transcript segment:** per-request overhead (~0.84 ms localhost; ≥0.25 ms same-zone RTT) × ~700–1,200 segments = 0.6–1.5 s/video sequentially, worse than one 0.2–0.3 s bulk import. Also current APIs (`mlx_whisper.transcribe`, OpenRouter transcription endpoint) return the full result at the end, not incremental segments. If ever streaming, micro-batch 50–100 segments in a background thread; still only hides ~0.2–0.3 s/video.
- **Bottleneck is model inference**, not I/O or indexing. 50 videos: serial both-modes ~63 min; OpenRouter-only ~21 min; local-only ~54 min; indexing all 50 logs ~10–16 s total (parse ~0.2–0.5 s, Typesense ~10–15 s). Single-node Typesense capacity measured ~3–5 hour-long videos/sec vs a local worker ~0.013–0.018 videos/sec (~200× headroom).

## Decision: combined worker vs separate transcription/index workers

### Current choice: keep transcription + transcript indexing in one worker

Implemented via `python3 -m transcription_pipeline <url> --index` (plus optional `--typesense-*` flags / `TYPESENSE_*` env vars). Worker loop per video: download → convert → transcribe → write `.log` → parse the just-written log → bulk upsert for that video. With `--skip-existing --index`, existing logs are indexed without re-transcribing.

Why:
- Indexing is ~0.2–0.3 s vs 55–75 s transcription (~0.4% overhead); each worker indexes the video it just produced immediately, so results are searchable right away.
- No shared-state protocol, no polling, no dedupe/claiming logic; scaling workers scales both (and indexing load is ~3–7% of one CPU core at 8–16 workers, while Typesense has ~200× headroom).
- If Typesense is unavailable/slow: catch/retry briefly, log the failure, and let the standalone `search_index` CLI backfill/repair from logs later. Never block or fail transcription because indexing failed.
- Keep the standalone indexer (`python3 -m transcription_pipeline.search_index <logs_dir>`) as the rebuild/backfill/repair path.

### When to split out a separate index worker

Split if:
- Transcription workers are ephemeral/distributed without a shared filesystem (then logs need shared storage/object store or a real queue).
- Typesense/indexing failures must be fully isolated from transcription workers (combined best-effort already mitigates most of this).
- Indexing becomes heavier (embeddings, summaries) or needs independent scaling/deploy/restart.
- Strict freshness/backfill decoupling is needed.

### If split: no queue needed on shared filesystem — the log directory is the queue

Filesystem-as-queue works at this scale if:
- Workers share a filesystem (same machine/shared volume). Without shared disk, use object storage or a queue instead.
- Handoff is atomic: `log_writer` already writes `<id>.log.tmp` then `os.replace()` to `<id>.log`, and `collect_log_files` only reads `*.log` — no partial files are indexed.
- Index worker tracks what's new: **current `search_index` re-indexes every file given each run**; a polling worker must pass only new files or maintain a state manifest (path → `mtime_ns`/size or content hash, e.g. `indexed_state.json`) / marker in the `videos` doc. Otherwise every poll redoes all videos.
- Idempotency remains: delete segments by `video_id` then upsert (safe to retry a video after a crash).
- Single index worker (enough for 50–thousands of videos) or per-file claim/lock if multiple indexers are ever needed.

Trigger choice if separate:
- **Time-based poll every 15–30 s** + **drain/flush on job completion** (so trailing videos are indexed). Optionally also flush when pending ≥5–10 videos.
- Avoid count-only thresholds like 50 (delays searchability by ~1 h on one worker). Per-video batching vs all-at-once batching is only seconds of difference (~10–16 s for 50 videos total), so don't trade freshness for batch size.
- Separate CLI invocation per video is wasteful (~0.2–0.4 s Python startup × 50 = 10–20 s); run one long-lived indexer process or call indexing in-process.

### Future stages: embeddings and summaries

Planned future stages (not implemented yet):
1. **Transcription worker** (GPU/MLX + optional OpenRouter) → writes `.log` (atomic).
2. **Transcript indexer** — cheap; currently stays inside the transcription worker; split only per the criteria above.
3. **Embedding generator** (GPU workers) — runs after transcription on the durable log/segment data; produces embeddings (e.g., sentence-transformer/embedding model, versioned).
4. **Embedding indexer** — writes vectors into the search index (e.g., Typesense `float[]` `embedding` field on `transcript_segments`/passages, or a vector store). Cheap relative to GPU embedding generation; can be combined with the embedding worker or kept separate for batching/backfill.
5. **Summary generator + summary indexer combined** (GPU workers, after transcription) — summary generation is GPU-heavy, summary indexing is cheap, so combine them in one worker as planned. Still persist the generated summary to the canonical artifact (e.g. sidecar JSON or append to log) before upserting into `videos`, so a Typesense failure doesn't lose paid GPU output; index upsert is idempotent.

Design notes for future stages:
- **Dependency graph**: transcript indexing, embedding generation, and summary generation all depend only on the completed transcription artifact; they can fan out in parallel per video once the `.log` is atomically written. Don't serialize them behind each other unless sharing GPU capacity.
- **State/provenance per stage**: store `model`, `version`, and `source_hash` (or log mtime/size) per stage so changing an embedding model or summary prompt can target only stale videos; add fields like `summary`, `summary_model`, `embedding_model`/`embedding_dim` in `videos`/`transcript_segments` (stored, versioned).
- **Vectors**: embed merged passages (~15–30 s) rather than every tiny segment to cut vector count/cost; segment-level vectors for 1 hour ≈ 700–1,200 × 1.5–6 KB (384–1536 dims fp32) ≈ 1–7 MB/video — plan Typesense RAM/vector scale accordingly.
- **Triggers**: per-stage "artifact ready" (new/updated log) → stage worker; at current scale a lightweight poller (15–30 s) + final drain per stage is enough; add a queue (or object storage + worker claim) only when workers become distributed/ephemeral or video counts reach 10k+ and stage coordination/retries matter.
- **Failure isolation/backfill**: every stage should write its canonical artifact before indexing and be idempotent per video; a periodic repair/backfill pass can re-run any stage from logs (e.g. compare logs vs Typesense doc presence or per-stage state manifest).
- **When to split further**: split a stage out of the combined worker when its GPU/CPU profile differs significantly (GPU embedding/summary generation vs cheap CPU indexing), when it needs independent scaling/deploy/restart, or when failure of its downstream (Typesense) must not block expensive GPU work. For cheap indexers (summary indexer, embedding indexer if small), combine with the producer while persisting artifacts first.

## Open questions / revisit later

- Add an incremental state manifest (`indexed_state.json` by mtime/size or content hash) for any separate polling indexer and for per-stage backfills.
- Decide whether to emit a machine-readable JSON sidecar per video (metadata + selected transcript segments + timings) alongside `.log` to make future embedding/summary pipelines less brittle than parsing log text.
- Consider larger Typesense import batch sizes / co-locating the indexer in the same region as the cluster when moving beyond localhost.
- Re-evaluate hybrid search (BM25-like Typesense `_text_match` + vector similarity fusion) once embeddings exist.
