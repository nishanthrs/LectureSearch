# LectureSearch Transcription & Data Pipeline

ETL pipelines that turn videos, web pages, EPUBs, and PDFs into `.log` files and index them into Typesense for LectureSearch.

## Layout

| Path | Purpose | Details |
|---|---|---|
| `audio/` | Video transcription pipeline (local MLX Whisper / OpenRouter / Modal GPU) | [`audio/README.md`](audio/README.md), [`audio/MODAL.md`](audio/MODAL.md) |
| `webpages/` | Web page scraper + passage indexer | [`webpages/README.md`](webpages/README.md) |
| `epub/` | EPUB + PDF book extractor + passage indexer | [`epub/README.md`](epub/README.md) |
| `youtube.py` | YouTube URL resolution, audio download, metadata/chapters | — |
| `typesense_local.sh` | Download/run a local Typesense server for development | — |
| `requirements.txt` | Python dependencies for the pipeline | — |

Each pipeline writes one `.log` file per source item. The `.log` files are the canonical source of truth; Typesense collections can be rebuilt from them at any time.

## Setup

Requires Python 3 and `ffmpeg`/`ffprobe` on PATH for audio/video processing (`brew install ffmpeg` on macOS).

```sh
# from repository root
python3 -m venv transcription_pipeline/.venv
transcription_pipeline/.venv/bin/pip3 install -r transcription_pipeline/requirements.txt
```

Optional:

- **OpenRouter transcription**: set `OPENROUTER_API_KEY` in the environment (the CLI also checks `~/.zshrc`, `~/.bashrc`, `~/.zprofile`, `~/.profile`).
- **Modal GPU batch transcription**: `transcription_pipeline/.venv/bin/modal setup` and create a Typesense secret (see below).

## Local Typesense

Start the local development Typesense server (downloads the binary once and generates a gitignored API key in `transcription_pipeline/.typesense/api-key`):

```sh
./transcription_pipeline/typesense_local.sh start
./transcription_pipeline/typesense_local.sh status
./transcription_pipeline/typesense_local.sh stop
./transcription_pipeline/typesense_local.sh reset   # wipe local index data
```

Default endpoint: `http://127.0.0.1:8108`. Connection defaults can be overridden with `TYPESENSE_HOST`, `TYPESENSE_PORT`, `TYPESENSE_PROTOCOL`, `TYPESENSE_API_KEY`, or per-command `--host`/`--port`/`--protocol`/`--api-key` flags where supported.

## Video / Audio Transcription

Local CLI (single video, playlist, or channel):

```sh
# local MLX Whisper on Apple Silicon + OpenRouter, or pick one mode
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.audio \
  "https://www.youtube.com/watch?v=HtSuA80QTyo" --mode both

# single mode + limit + write logs to a custom directory
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.audio \
  "https://www.youtube.com/playlist?list=..." \
  --mode local --limit 5 --output-dir transcription_pipeline/audio/logs

# transcribe and index each video into Typesense immediately
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.audio \
  "https://www.youtube.com/watch?v=HtSuA80QTyo" --index

# re-index existing logs without re-transcribing
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.audio \
  "https://www.youtube.com/watch?v=HtSuA80QTyo" --skip-existing --index
```

Useful audio options:

- `--mode {local,openrouter,both}` — transcription backend(s), default `both`
- `--language CODE` — Whisper language, default `en` (`auto` for detection)
- `--limit N` — only process the first N videos of a playlist/channel
- `--skip-existing` — skip videos whose `.log` already exists
- `--output-dir DIR` — log directory, default `transcription_pipeline/audio/logs`
- `--index` / `--index-typesense` — index each log into `videos` + `transcript_segments`
- `--typesense-host`, `--typesense-port`, `--typesense-protocol`, `--typesense-api-key`

Batch-index existing audio logs:

```sh
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.audio.search_index \
  transcription_pipeline/audio/logs

# rebuild both video collections from scratch
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.audio.search_index \
  transcription_pipeline/audio/logs --recreate

# pick a transcript provider (default auto: openrouter -> gpu -> local)
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.audio.search_index \
  transcription_pipeline/audio/logs --source gpu
```

### Modal GPU Batch Transcription

For large-scale batches, run the split CPU/GPU pipeline on Modal: CPU containers download audio, convert to MP3, write logs, and index into Typesense; autoscaling GPU containers run only faster-whisper inference.

```sh
# one-time: create a Modal Secret with a Typesense endpoint reachable from Modal
# (a local 127.0.0.1 Typesense is NOT reachable from Modal containers)
transcription_pipeline/.venv/bin/modal secret create lecturesearch-typesense \
  TYPESENSE_HOST=typesense.example.com \
  TYPESENSE_PORT=443 \
  TYPESENSE_PROTOCOL=https \
  TYPESENSE_API_KEY=...

# run a playlist/channel as a background batch
transcription_pipeline/.venv/bin/modal run --detach \
  transcription_pipeline/audio/modal_app.py \
  --url "https://www.youtube.com/playlist?list=..." \
  --limit 25

# foreground smoke test without indexing
transcription_pipeline/.venv/bin/modal run \
  transcription_pipeline/audio/modal_app.py \
  --url "https://www.youtube.com/watch?v=..." \
  --limit 1 --no-index --wait
```

Logs are persisted in the `lecturesearch-logs` Modal Volume; list/download them with:

```sh
transcription_pipeline/.venv/bin/modal volume ls lecturesearch-logs /
transcription_pipeline/.venv/bin/modal volume get lecturesearch-logs / /tmp/lecturesearch-logs
```

Tunable environment variables include `LECTURESEARCH_GPU` (default `L40S`), `LECTURESEARCH_WHISPER_MODEL` (default `turbo`), `LECTURESEARCH_MAX_GPU_CONTAINERS` (default `8`), `LECTURESEARCH_MAX_CPU_CONTAINERS` (default `32`), and `LECTURESEARCH_TYPESENSE_SECRET`. See [`audio/MODAL.md`](audio/MODAL.md) for the full architecture, options, and cost notes.

## Web Pages

Scrape a URL, write a `.log`, and optionally index pages + passages (`webpages` + `webpage_passages`):

```sh
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.webpages \
  "https://example.com/blog/post" --index

# skip already-written pages and index existing logs
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.webpages \
  "https://example.com/blog/post" --skip-existing --index
```

Batch-index existing webpage logs:

```sh
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.webpages.search_index \
  transcription_pipeline/webpages/logs --recreate
```

See [`webpages/README.md`](webpages/README.md) for options, log format, and collection schemas.

## Books (EPUB + PDF)

Extract metadata/text from an EPUB or PDF, write a `.log`, and optionally index the book and its passages (`books` + `book_passages`):

```sh
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.epub book.epub --index
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.epub paper.pdf --index

# skip existing logs and index them instead
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.epub book.epub \
  --skip-existing --index
```

Batch-index existing book logs:

```sh
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.epub.search_index \
  transcription_pipeline/epub/logs --recreate
```

EPUB passages are indexed with a 1-based reading-order character `loc`; PDF passages carry `page_number`. Metadata collections (`videos`, `webpages`, `books`) are separate from their passage collections (`transcript_segments`, `webpage_passages`, `book_passages`). See [`epub/README.md`](epub/README.md) for details.

## Running the Search Stack Locally

After indexing, start the backend and frontend (see [`../backend/README.md`](../backend/README.md) and [`../frontend/README.md`](../frontend/README.md)):

```sh
./backend/build/lecture_search_backend                # http://127.0.0.1:8080
cd frontend && npm run dev                            # http://localhost:3000
```

Search API examples:

```sh
# videos
curl -sG "http://127.0.0.1:8080/search" --data-urlencode "q=peak finding" --data-urlencode "type=videos"

# webpages
curl -sG "http://127.0.0.1:8080/search" --data-urlencode "q=microservices" --data-urlencode "type=webpages"

# books
curl -sG "http://127.0.0.1:8080/search" --data-urlencode "q=attention mechanism" --data-urlencode "type=books"

# all three in parallel
curl -sG "http://127.0.0.1:8080/search" --data-urlencode "q=attention" --data-urlencode "type=both"
```
