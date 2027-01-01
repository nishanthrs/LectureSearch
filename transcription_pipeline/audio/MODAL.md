# Modal Batch Transcription (Autoscaling GPU Pool)

[`modal_app.py`](modal_app.py) runs the transcription pipeline on Modal with a cost-aware split: CPU containers handle downloading, audio extraction, `.log` writing, and Typesense indexing; only Whisper inference runs in the autoscaling GPU pool.

## Table of Contents

- [Setup](#setup)
- [Usage](#usage)
- [Configuration](#configuration)
- [Responsibilities breakdown](#responsibilities-breakdown)
- [Data flow](#data-flow)
- [Step-by-step pipeline](#step-by-step-pipeline)
  - [Handoff and streaming summary](#handoff-and-streaming-summary)
- [Task fan-out and submission](#task-fan-out-and-submission)
- [Container startup, warmup, and scheduling](#container-startup-warmup-and-scheduling)
- [Startup latency and potential bottlenecks](#startup-latency-and-potential-bottlenecks)
- [Where resources live](#where-resources-live)
- [Resources created](#resources-created)
- [Log and search index integration](#log-and-search-index-integration)
- [Cost notes](#cost-notes)
- [Errors Encountered](#errors-encountered)
  - [CUDA container image tag](#cuda-container-image-tag)
  - [Modal entrypoint module path](#modal-entrypoint-module-path)
  - [Missing Typesense Modal Secret](#missing-typesense-modal-secret)
  - [YouTube bot detection](#youtube-bot-detection)
    - [Possible solutions](#possible-solutions)

## Setup

The `modal` client is already in `transcription_pipeline/requirements.txt` / the venv.

```sh
# one-time authentication
transcription_pipeline/.venv/bin/modal setup
```

Create a Modal Secret with a Typesense endpoint reachable from Modal containers. A local `127.0.0.1:8108` Typesense is **not** reachable from Modal; use a hosted/cluster endpoint (or a tunnel).

```sh
transcription_pipeline/.venv/bin/modal secret create lecturesearch-typesense \
  TYPESENSE_HOST=typesense.example.com \
  TYPESENSE_PORT=443 \
  TYPESENSE_PROTOCOL=https \
  TYPESENSE_API_KEY=...
```

The secret name can be changed with `LECTURESEARCH_TYPESENSE_SECRET` or `--typesense-secret`. Alternatively, if any `TYPESENSE_HOST` / `TYPESENSE_PORT` / `TYPESENSE_PROTOCOL` / `TYPESENSE_API_KEY` env var is set locally, the local entrypoint packages those values into a temporary Modal Secret for the run.

## Usage

Run the whole pipeline (single video, playlist, or channel):

```sh
transcription_pipeline/.venv/bin/modal run --detach \
  transcription_pipeline/audio/modal_app.py \
  --url "https://www.youtube.com/playlist?list=..." \
  --limit 25
```

`--detach` lets the batch keep running after the local process exits. Logs are persisted in the `lecturesearch-logs` Modal Volume; use the Modal dashboard or:

```sh
transcription_pipeline/.venv/bin/modal volume ls lecturesearch-logs /
transcription_pipeline/.venv/bin/modal volume get lecturesearch-logs / /tmp/lecturesearch-logs
```

Foreground smoke test without Typesense (prints per-video results):

```sh
transcription_pipeline/.venv/bin/modal run \
  transcription_pipeline/audio/modal_app.py \
  --url "https://www.youtube.com/watch?v=..." \
  --limit 1 --no-index --wait
```

Options for `modal run ... --url ...`:

- `--url URL` — YouTube video, playlist, or channel URL (required)
- `--limit N` — only process the first N videos (0 = no limit, default 0)
- `--language CODE` — ISO-639-1 language code, or `auto` for Whisper language detection (default `en`)
- `--skip-existing` — skip videos whose `.log` already exists in the `lecturesearch-logs` Volume (with indexing enabled, existing logs are indexed instead)
- `--index / --no-index` — index completed transcripts into Typesense (default enabled)
- `--wait / --no-wait` — with `--wait`, run in the foreground via `.map` and print summary; default uses `.spawn_map` for background batch processing (use with `modal run --detach`)
- `--typesense-secret NAME` — Modal Secret name (default `lecturesearch-typesense`)

To backfill existing local logs into the remote volume, upload them first:

```sh
transcription_pipeline/.venv/bin/modal volume put \
  lecturesearch-logs transcription_pipeline/audio/logs /
transcription_pipeline/.venv/bin/modal run --detach \
  transcription_pipeline/audio/modal_app.py \
  --url "..." --skip-existing --index
```

## Configuration

Set these locally when invoking `modal run`.

| Variable | Default | Meaning |
|---|---|---|
| `LECTURESEARCH_GPU` | `L40S` | Modal GPU type (`L40S`, `A100`, `L4`, `H100`, ...) |
| `LECTURESEARCH_WHISPER_MODEL` | `turbo` | faster-whisper model name (`turbo`, `large-v3`, `distil-large-v3`, ...) |
| `LECTURESEARCH_WHISPER_COMPUTE_TYPE` | `float16` | CTranslate2 compute type (`float16`, `int8_float16`, ...) |
| `LECTURESEARCH_WHISPER_BATCH_SIZE` | `16` | BatchedInferencePipeline batch size |
| `LECTURESEARCH_WHISPER_BEAM_SIZE` | `5` | Beam size |
| `LECTURESEARCH_MAX_GPU_CONTAINERS` | `8` | Max concurrent GPU containers (GPU pool cap) |
| `LECTURESEARCH_MAX_CPU_CONTAINERS` | `32` | Max concurrent CPU containers (download/convert/index pool cap) |
| `LECTURESEARCH_CPU_TIMEOUT_SECONDS` | `3600` | CPU task timeout |
| `LECTURESEARCH_GPU_TIMEOUT_SECONDS` | `3600` | GPU transcription timeout |
| `LECTURESEARCH_TYPESENSE_SECRET` | `lecturesearch-typesense` | Default Modal Secret name |

GPU image pins `faster-whisper==1.2.1` on an `nvidia/cuda:12.4.1-cudnn-runtime-ubuntu22.04` base (CUDA 12 + cuBLAS + cuDNN 9). CPU image installs only `ffmpeg`, `yt-dlp`, `requests`, and `typesense` — no torch/MLX.

## Responsibilities breakdown

| Component | Where it runs | What it does | Resources / limits |
|---|---|---|---|
| **Local entrypoint** (`main`) | Your machine, invoked by `modal run` | Resolves the YouTube URL into `VideoRef`s; pre-warms the model via `ensure_model.remote()`; builds task dicts; resolves Typesense secret; dispatches one task per video with `.spawn_map()` (or waits with `.map()` under `--wait`) | No GPU/remote filesystem; prints summary and exits/returns after dispatch |
| **Model pre-warm** (`ensure_model`) | Modal CPU container using the GPU image (no GPU attached) | Downloads/caches the faster-whisper model once into `lecturesearch-model-cache` using `faster_whisper.utils.download_model()`; avoids concurrent cold-start downloads by GPU containers | Timeout 1800s; mounts `/models` |
| **CPU worker** (`process_video`) | Modal CPU containers, autoscaling | Checks `--skip-existing`; runs yt-dlp download → ffmpeg MP3 conversion; writes MP3 to `/audio`; calls the GPU worker; deletes scratch MP3; renders/writes `.log` to `/logs`; optionally parses the log and indexes it into Typesense; returns a status summary | `max_containers=LECTURESEARCH_MAX_CPU_CONTAINERS` (default 32); timeout 3600s; volumes `/audio` + `/logs`; mounts the Typesense Modal Secret when `--index` |
| **GPU worker** (`TranscribeGPU`) | Modal GPU containers, autoscaling | `@modal.enter()` loads faster-whisper once per container from the model cache; `transcribe()` reloads `/audio`, runs `BatchedInferencePipeline` on CUDA, returns all segments/timings in one payload | `gpu=LECTURESEARCH_GPU` (default `L40S`); `max_containers=LECTURESEARCH_MAX_GPU_CONTAINERS` (default 8); timeout 3600s; volumes `/audio` + `/models`; no Typesense access |

GPU containers scale to zero when idle and are capped by `LECTURESEARCH_MAX_GPU_CONTAINERS` so a large playlist does not start dozens of concurrent GPUs at once.

## Data flow

```
                         ┌──────────────────────────────────────────────────────────────┐
                         │ LOCAL MACHINE — modal run entrypoint                         │
                         │                                                              │
                         │  1. resolve_videos(url) ──► [VideoRef, VideoRef, ...]        │
                         │  2. ensure_model.remote() ───────────────┐                   │
                         │  3. build task dicts                     │                   │
                         │  4. resolve Typesense Secret (if --index)│                   │
                         │  5. process_video.spawn_map(tasks)       │                   │
                         └──────────────────────────────────────────┼───────────────────┘
                                                                    │
                     ┌──────────────────────────────────────────────┘
                     ▼
        ┌────────────────────────────────────────────┐
        │ MODAL CPU CONTAINER — ensure_model         │
        │  faster_whisper.utils.download_model()     │
        │  writes model cache to /models Volume      │
        └──────────────────┬─────────────────────────┘
                           │ commit
                           ▼
                 ┌─────────────────────┐
                 │ lecturesearch-     │
                 │ model-cache Volume  │◄─────────── loaded on GPU container startup
                 │ (/models)           │
                 └─────────────────────┘

   For each task, Modal runs one CPU container:

        ┌─────────────────────────────────────────────────────────────────────────────┐
        │ MODAL CPU CONTAINER — process_video(task)                                  │
        │                                                                             │
        │  a. yt-dlp ──► download bestaudio into ephemeral local disk                 │
        │  b. ffmpeg ──► 16 kHz mono MP3 into ephemeral local disk                    │
        │  c. copy MP3 ──► /audio/<video_id>.mp3, commit audio Volume                │
        │  d. TranscribeGPU().transcribe.remote(audio_path, language) ──┐            │
        │                                                               │            │
        │  h. reconstruct TranscriptResult ◄─────────────────────────────┼────────────┘
        │  i. render .log ──► /logs/<video_id>.log, commit logs Volume   │
        │  j. delete scratch MP3 from /audio, commit audio Volume       │
        │  k. if --index: parse .log ──► Typesense (videos,             │
        │                                transcript_segments)           │
        │  l. return {status, segments, indexed, timings, errors, ...}  │
        └───────────────────────────────────────────────────────────────┼─────────────┘
                                                                        │
         Modal RPC (synchronous call, full result returned at end)      │
                                                                        ▼
        ┌─────────────────────────────────────────────────────────────────────────────┐
        │ MODAL GPU CONTAINER — TranscribeGPU                                        │
        │                                                                             │
        │  container startup (@modal.enter):                                          │
        │    load faster-whisper model (CTranslate2 CUDA) from /models                 │
        │                                                                             │
        │  transcribe(audio_path, language):                                          │
        │    e. audio_volume.reload() to see CPU container's committed MP3            │
        │    f. BatchedInferencePipeline.transcribe(...) on GPU; iterate segments     │
        │    g. return single dict {provider, model, segments, text, language,        │
        │                            duration, timings, device="cuda"}                │
        └─────────────────────────────────────────────────────────────────────────────┘
                           │
                           │ stdout/print from GPU + CPU containers
                           ▼
                 ┌─────────────────────┐
                 │ Modal logs/dashboard│
                 └─────────────────────┘
```

## Step-by-step pipeline

1. **Resolve inputs (local entrypoint)** — `resolve_videos(url, limit=...)` expands a video, playlist, or channel URL into `VideoRef` objects. `limit` caps the list.
2. **Pre-warm model (CPU container via `ensure_model`)** — downloads `LECTURESEARCH_WHISPER_MODEL` (default `turbo`) using `faster_whisper.utils.download_model(..., cache_dir=/models/faster-whisper)` and commits `/models`. Running this once on CPU avoids racing downloads when several GPU containers cold-start together.
3. **Dispatch tasks (local entrypoint)** — builds one dict per video containing `video_id`, `url`, language, playlist metadata, index/skip flags, and model name. If `--index` is on, resolves the Typesense Modal Secret. Calls `process_video.spawn_map(tasks)` (background batch; use `modal run --detach`) or `process_video.map(tasks)` (`--wait`, foreground).
4. **Skip existing (CPU worker)** — reloads `/logs`; if `--skip-existing` and `/logs/<video_id>.log` exists, skips download/transcription and optionally re-indexes the existing log.
5. **Download audio (CPU worker)** — `yt-dlp` fetches the best audio stream into the container's ephemeral temp directory, retrying transient download failures.
6. **Convert audio (CPU worker)** — `ffmpeg` converts to 16 kHz mono MP3 (48 kbps) in the temp directory. Metadata/chapters are extracted from the yt-dlp info dict.
7. **Hand off audio (CPU → Volume → GPU)** — copies MP3 to the `lecturesearch-audio` Volume at `/audio/<video_id>.mp3` and calls `audio_volume.commit()`. This is the only audio transfer; large audio bytes are never sent through the function RPC payload.
8. **GPU model load (GPU container, once per container)** — `@modal.enter()` checks for a local HF cache under `/models/faster-whisper`, loads `WhisperModel` with `device="cuda"` and `compute_type=float16` (configurable), wraps it in `BatchedInferencePipeline`, and commits the model Volume.
9. **GPU transcription (GPU worker)** — `transcribe()` calls `audio_volume.reload()` to see the CPU container's committed MP3 (important for warm GPU containers), transcribes with `batch_size=16`/`beam_size=5` defaults, collects all segments into a list, and returns one Python dict payload.
10. **Return result over RPC (GPU → CPU)** — the synchronous `.remote()` call in `process_video` receives the complete payload once GPU transcription finishes. GPU `print()` logs go to Modal's log stream/dashboard, not to the CPU container. The CPU worker converts segments into `TranscriptResult` and logs `gpu_model_load`/`gpu_inference` timings.
11. **Clean up audio (CPU worker)** — in a `finally` block, deletes `/audio/<video_id>.mp3` and commits the audio Volume so scratch storage does not grow.
12. **Write log (CPU worker)** — renders `[TRANSCRIPTION: GPU (faster-whisper)]` plus video metadata and timings, atomically writes `/logs/<video_id>.log` (`write_video_log` uses `.tmp` + `os.replace`), and commits the logs Volume. On download/convert/GPU failure, an error log is still written so the failure and available metadata are durable.
13. **Index Typesense (CPU worker, `--index` only)** — reads the just-written log, parses it, and upserts into the `videos` and `transcript_segments` collections. Indexing failures do not delete the log; it can be re-indexed later with `audio.search_index` or `--skip-existing --index`. The GPU container never talks to Typesense.
14. **Return summary (CPU → local entrypoint)** — `process_video` returns a small JSON-serializable dict (`status`, `segments`, `indexed`, `index_segments`, `errors`, `timings`, `log_path`). With `--wait`, the local entrypoint collects these via `.map()` and prints a summary; with `.spawn_map()` and `--detach`, the local entrypoint exits and Modal keeps the batch running in the background.

### Handoff and streaming summary

- **Audio CPU → GPU**: via shared `lecturesearch-audio` Modal Volume; CPU commits, GPU calls `.reload()` before reading.
- **Transcript GPU → CPU**: via the return value of `TranscribeGPU().transcribe.remote(...)`. It is **not streamed**: segments are collected on the GPU and returned as one serialized dict when transcription completes.
- **Logs CPU → persistent storage**: via `lecturesearch-logs` Modal Volume; the log file is also the input to Typesense indexing.
- **Model cache**: via `lecturesearch-model-cache` Volume, populated once by `ensure_model` and read by GPU containers.
- **Stdout/stderr**: each container's `print()` output is available in Modal logs/dashboard; only the explicit return dict crosses between containers.
- **Typesense**: only CPU `process_video` containers connect to the cluster configured in the Typesense Modal Secret (`TYPESENSE_HOST` / `TYPESENSE_PORT` / `TYPESENSE_PROTOCOL` / `TYPESENSE_API_KEY`).

## Task fan-out and submission

For a command like:

```sh
modal run --detach transcription_pipeline/audio/modal_app.py \
  --url "https://www.youtube.com/playlist?list=..." --limit 25
```

1. **Playlist → video refs (local entrypoint)** — `resolve_videos(url, limit=25)` in `youtube.py` expands the playlist into an ordered, deduplicated list of 25 `VideoRef` objects (one per video, with playlist IDs/titles attached).
2. **Video refs → tasks (local entrypoint)** — `main()` creates 25 plain dicts, one per video:
   ```python
   {
       "video_id": ...,
       "url": ...,
       "title": ...,
       "playlist_ids": [...],
       "playlist_titles": [...],
       "source_url": playlist_url,
       "language": ...,
       "index": True/False,
       "skip_existing": True/False,
       "model": ...,
   }
   ```
3. **Tasks → Modal CPU pool** — `process_video.spawn_map(tasks)` submits one Modal function input per task dict. Each dict is serialized by Modal and becomes an independent `process_video(task)` invocation in the CPU pool. `--wait` uses `.map(tasks)` instead so the local process collects the result dicts; `.spawn_map()` with `--detach` is fire-and-forget.
4. **Task → GPU pool** — Each CPU `process_video` invocation calls:
   ```python
   TranscribeGPU().transcribe.remote(audio_path, language=language)
   ```
   Only the audio path string + language are sent through this RPC call; the MP3 itself is transferred through the `lecturesearch-audio` Volume.

## Container startup, warmup, and scheduling

Modal manages an internal request queue and autoscaler for each Function/Cls pool; no explicit `modal.Queue`/Redis queue is used by this app.

- **CPU scheduling**: `spawn_map` produces 25 pending inputs. Modal schedules them onto CPU containers, starting new containers when no warm CPU container is free, up to `LECTURESEARCH_MAX_CPU_CONTAINERS` (default `32`). Each `process_video` invocation runs independently.
- **GPU scheduling**: each `.transcribe.remote(...)` call becomes a request in the `TranscribeGPU` pool queue. If a warm GPU container is free, it receives the request. If none is free and running GPU containers `< LECTURESEARCH_MAX_GPU_CONTAINERS` (default `8`), Modal's autoscaler starts a new GPU container. If all 8 are busy, the request waits in Modal's internal queue until a container finishes a call. Note that a CPU task blocks at `.remote()` while waiting for GPU capacity.
- **Container reuse**: GPU containers are pooled, not per-video. A GPU container runs `@modal.enter()` once, keeps the loaded faster-whisper model in VRAM, and processes queued `.transcribe()` calls sequentially (one at a time per container). For a continuous 25-video batch, at most 8 GPU containers run concurrently, so normally at most ~8 model loads occur rather than 25. A CPU container may likewise be reused for multiple inputs depending on Modal scheduling.
- **When the model loads**: `@modal.enter()` runs at GPU container *startup*, before that container is considered warm and before any queued input is routed to it. In this app, a GPU container for the first task is started only after that task's CPU container has finished downloading/converting/uploading audio and called `.remote()`; model loading does not overlap with that same video's CPU work. It can overlap with other CPU tasks' downloads in the same batch. `ensure_model` only pre-caches model files into the Volume; it does not start GPU containers or preload VRAM.
- **Scale-down**: `min_containers` defaults to 0 and `scaledown_window` defaults to 60 seconds; we do not override them in `modal_app.py`. Idle containers can scale down, so a later batch can pay cold-start costs again. If all containers remain needed continuously, they stay up through the batch.
- **Modal startup optimizations**: Modal's container runtime is a custom container stack (gVisor-based sandboxing, not Firecracker-style microVMs); Modal documents container boot at roughly one second, but a container is not warm until global imports and all `@modal.enter()` methods complete. Modal also offers `min_containers`, `buffer_containers`, a longer `scaledown_window`, prebuilt Images, distributed Volume caches, and optional Memory Snapshots to reduce cold-start overhead.

## Startup latency and potential bottlenecks

The first GPU invocations in a batch pay a larger tail latency than later ones. Components of GPU cold-start time include:

| Component | Notes |
|---|---|
| Container provisioning + boot | Modal container stack boot; typically ~1s per Modal docs but can vary with capacity/image layers |
| Python imports | Importing `faster_whisper`, CTranslate2, PyAV, tokenizers, etc. inside the GPU image |
| CUDA / GPU initialization | CUDA context creation and library initialization for the L40S container |
| Model load (`@modal.enter`) | Reading cached faster-whisper weights from `/models` Volume, initializing `WhisperModel`, and copying weights into VRAM; this is real work and happens per GPU container |
| Warmup / first forward pass | Some frameworks initialize kernels/lazy state on the first request; `faster-whisper`'s batched pipeline also builds state then |
| Queue wait | CPU tasks waiting while all GPU containers are busy or still starting |

Other bottlenecks and tuning points:

- **Model loading is per GPU container**: 8 concurrent GPU containers each load their own copy of the model into VRAM. `ensure_model` removes the *network download* cost and prevents concurrent cold downloads, but does not remove disk/VRAM load cost. Memory Snapshots are not enabled in `modal_app.py`; Modal has CPU Memory Snapshots and alpha GPU Memory Snapshots, but Modal's docs note GPU snapshots mainly help imports/JIT/warmup and may not speed up loading weights from storage.
- **Warm pools trade cost for latency**: `min_containers`, `buffer_containers`, and larger `scaledown_window` reduce cold starts but keep idle GPU containers (and their costs) around. They are not configured in the app yet.
- **CPU and GPU capacity mismatch**: with 25 videos, up to 25 CPU containers (cap 32) can download/convert/upload quickly while only 8 GPU containers transcribe (cap 8). Excess CPU tasks block at `.remote()`, and their MP3s may sit in `lecturesearch-audio` until GPU capacity frees up. Lowering `LECTURESEARCH_MAX_CPU_CONTAINERS` closer to the GPU cap can avoid excessive queued scratch audio.
- **Download/preprocessing is on CPU**: `yt-dlp` download speed, YouTube throttling/bot checks (we observed “Sign in to confirm you’re not a bot” from Modal datacenter IPs), and `ffmpeg` conversion can dominate or fail a task before GPU work even starts.
- **Volume I/O and commits**: every video incurs MP3 write + commit on `/audio`, a `/audio` reload on the GPU container, and a log write + commit on `/logs`; concurrent Volume commits/writes can contend under large fan-out.
- **No transcript streaming**: the GPU method returns one payload containing all segments after transcription finishes, so long videos delay the CPU worker and require serializing the full transcript once. GPU failures propagate back to the CPU task, which still writes an error log.
- **Typesense indexing is best-effort inside CPU tasks**: indexing happens after log write; if the Typesense endpoint is slow/unreachable, the log is still durable on `/logs` but the task is marked failed and indexing can be retried later (`--skip-existing --index` or `audio.search_index`).
- **Local entrypoint prelude**: URL resolution and `ensure_model.remote()` run before any task dispatch, so the local CLI blocks on playlist resolution and model cache preparation before the batch starts.

## Where resources live

- **Modal Volumes** (`lecturesearch-audio`, `lecturesearch-logs`, `lecturesearch-model-cache`) live in your Modal workspace/environment (`nishanthrs` / `main` in the current runs), in Modal's managed distributed filesystem — not on your Mac or attached to one fixed worker node. Containers mount them at `/audio`, `/logs`, and `/models` respectively. Inspect them with `modal volume ls <volume> /` or download with `modal volume get <volume> / <local-dir>`.
- **Modal Secret** (`lecturesearch-typesense`) lives in the same workspace/environment and injects `TYPESENSE_*` env vars only into CPU `process_video` containers when `--index` is enabled.
- **Modal logs/dashboard** capture container stdout/stderr for both CPU and GPU containers.

## Resources created

All resources are created lazily (`create_if_missing=True`), using Volumes v2:

| Resource | Type | Purpose |
|---|---|---|
| `lecturesearch-audio` | Modal Volume | Scratch handoff of MP3 files from CPU → GPU; deleted after each video |
| `lecturesearch-logs` | Modal Volume | Persistent per-video `.log` files (source of truth) |
| `lecturesearch-model-cache` | Modal Volume | Persistent faster-whisper model weights cache |
| `lecturesearch-typesense` | Modal Secret (default) | `TYPESENSE_HOST`, `TYPESENSE_PORT`, `TYPESENSE_PROTOCOL`, `TYPESENSE_API_KEY` |

## Log and search index integration

Modal-produced logs use the standard per-video format with a GPU provider section:

```
[TRANSCRIPTION: GPU (faster-whisper)]
model: turbo
status: ok
language: en
audio_duration: 00:12:34.000
segments: 312
...
```

The existing indexer/search UI understands this provider: `transcript_source` is `gpu`, `available_transcript_sources` includes `gpu`, and `search_index --source auto` prefers `openrouter`, then `gpu`, then `local`. Use `--source gpu` to index only Modal GPU transcripts.

## Cost notes

- GPU containers only pay for cold-start model load + GPU inference; they scale down after the batch.
- Model weights are cached in `lecturesearch-model-cache`; before fan-out, the local entrypoint runs a CPU `ensure_model` step that downloads/caches weights once so concurrent GPU containers do not race to download them. First run may take a little longer while downloading the model.
- MP3 files are removed from `lecturesearch-audio` after each video; `.log` files persist in `lecturesearch-logs` so Typesense outages never lose expensive transcription output (re-index later with `search_index` / `--skip-existing --index`).
- `LECTURESEARCH_MAX_GPU_CONTAINERS` and `LECTURESEARCH_MAX_CPU_CONTAINERS` bound burst cost; raise them for very large batches.

## Errors Encountered

Issues hit while bringing up the Modal pipeline, with causes and fixes.

### CUDA container image tag

- **Error:**
  ```
  starting cuda container time="..." level=fatal msg="initializing source docker://nvidia/cuda:12.4.0-cudnn-runtime-ubuntu22.04: reading manifest 12.4.0-cudnn-runtime-ubuntu22.04 in docker.io/nvidia/cuda: manifest unknown"
  ```
- **Cause:** `12.4.0-cudnn-runtime-ubuntu22.04` does not exist on Docker Hub; the CUDA 12.4 cuDNN runtime tag is `12.4.1-cudnn-runtime-ubuntu22.04`.
- **Fix:** Changed `gpu_image` in `modal_app.py` to use `nvidia/cuda:12.4.1-cudnn-runtime-ubuntu22.04` (amd64/arm64 verified on Docker Hub) and updated this doc. Image builds and containers start.

### Modal entrypoint module path

- **Error:**
  ```
  File "/root/modal_app.py", line 33, in <module>
    _REPO_ROOT = Path(__file__).resolve().parents[2]
  IndexError: 2
  Function modal_app.ensure_model is crash-looping: containers are repeatedly failing to start.
  ```
- **Cause:** Modal mounts the local entrypoint script as `/root/modal_app.py`, while the Python package is mounted at `/root/transcription_pipeline`; the file is not at `repo/transcription_pipeline/audio/modal_app.py` inside the container, so `parents[2]` is out of range.
- **Fix:** Replaced the fixed parent lookup with a loop over `Path(__file__).resolve().parents` that finds the ancestor containing `transcription_pipeline` and inserts it into `sys.path`. Startup import now works both locally and inside Modal containers.

### Missing Typesense Modal Secret

- **Error:**
  ```
  NotFoundError: Secret 'lecturesearch-typesense' not found in environment 'main'.
  ```
- **Cause:** `--index` is enabled by default and the local entrypoint calls `process_video.with_options(secrets=[...])` before submitting tasks. No Modal Secret existed, and local Typesense (`127.0.0.1:8108`) is not reachable from Modal containers.
- **Resolution / required configuration:** Create a Modal Secret with a reachable Typesense endpoint (see [Setup](#setup)), or provide `TYPESENSE_HOST` / `TYPESENSE_PORT` / `TYPESENSE_PROTOCOL` / `TYPESENSE_API_KEY` locally to package a temporary secret. Use `--no-index` for a smoke test without Typesense. For this environment, indexing remains blocked until a remote-reachable Typesense endpoint/secret is configured.

### YouTube bot detection

- [ ] Add a supported authentication/egress strategy for `yt-dlp` in `process_video` so Modal CPU workers do not get blocked with:
  ```
  ERROR: [youtube] <video_id>: Sign in to confirm you're not a bot.
  ```
  This was observed from Modal's datacenter IP even though `yt-dlp` works locally from a residential IP. Trying alternate `youtube:player_client` values (`default`, `android`, `ios`, `tv`, `mweb`, `web_embedded`, `web_safari`, `tv_simply`, `android_vr`, etc.) did **not** bypass it; the current `download_video_audio()` in `youtube.py` supports neither cookies nor proxies.

#### Possible solutions

1. **YT-DLP cookies via Modal Secret / Volume (recommended first)**
   - Export a Netscape-format `cookies.txt` from an authenticated browser session (for example with a `yt-dlp --cookies-from-browser ...` helper or a browser cookie-export extension).
   - Store it in a Modal Secret (e.g. `YOUTUBE_COOKIES`) if it fits Modal's per-value secret limit, or store the file in a dedicated Modal Volume and mount it read-only.
   - Update `download_video_audio()` in `transcription_pipeline/youtube.py` to accept a `cookiefile` option and pass it to `yt_dlp.YoutubeDL` (`opts["cookiefile"] = ...`).
   - In `modal_app.py`, have the local entrypoint resolve a `lecturesearch-youtube` secret (or `--youtube-secret`), inject it into `process_video`, and write `YOUTUBE_COOKIES` to a temp file per CPU container before calling yt-dlp.
   - Tradeoffs: cookies expire and need refreshing; use a dedicated account where possible; never commit or log the cookie contents.

2. **PO Token provider plugin**
   - Install [`bgutil-ytdlp-pot-provider`](https://github.com/Brainicism/bgutil-ytdlp-pot-provider) (or a similar yt-dlp PO-token plugin) and its runtime (Node.js/Deno) in `cpu_image`.
   - Configure yt-dlp's `extractor_args` to use the provider for YouTube clients that require Proof of Origin tokens.
   - Tradeoffs: extra image/runtime complexity and YouTube-side changes can break plugins; keep yt-dlp and the provider pinned and tested.

3. **Residential/clean egress proxy**
   - Route yt-dlp through a proxy with `opts["proxy"]` / `--proxy`, configured via a Modal Secret (`YOUTUBE_PROXY` or `HTTPS_PROXY`) or a proxy provider.
   - Tradeoffs: datacenter proxies may still be blocked; residential proxies add cost and latency; verify Terms of Service compliance.

4. **Decouple downloading from Modal**
   - Download audio on a residential/egress-capable machine or a separate downloader fleet, then upload MP3s to the `lecturesearch-audio` Volume and submit tasks that skip download (`process_video` optional prefetched-audio mode).
   - Tradeoffs: adds another moving component and requires coordination, but keeps expensive GPU transcription independent from YouTube bot checks.

5. **Retry/fallback chain**
   - Try the default yt-dlp path first, then fall back to cookies, PO-token provider, and/or proxy if available; emit a clear actionable error if all fail.
   - Tradeoffs: masks configuration problems unless failures are reported with the attempted strategies; still requires one of the mechanisms above to work.
