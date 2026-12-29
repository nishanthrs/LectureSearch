# LectureSearch Backend (C++ / Drogon)

Small C++20 Drogon web server with one endpoint: `GET /search`. It translates keyword + metadata filters into a Typesense search query and awaits the async Typesense HTTP client from a coroutine. Design discussion and diagrams: [`WEB_SERVER_DESIGN.md`](WEB_SERVER_DESIGN.md).

## Prerequisites

- macOS/Linux with a C++20 compiler and CMake (`cmake`; `brew install drogon cmake` on macOS installs Drogon).
- Local Typesense running and transcription logs indexed:

```sh
./transcription_pipeline/typesense_local.sh start
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.search_index transcription_pipeline/logs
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
| `TYPESENSE_POOL_SIZE` | `32` | Async HTTP client pool size |
| `MAX_INFLIGHT_TYPESENSE` | pool size (`32`) | Max concurrent Typesense calls; excess → 429 |
| `TYPESENSE_TIMEOUT_SECONDS` | `2.0` | Per-request upstream timeout; timeout → 504 |
| `CORS_ORIGIN` | `*` | `Access-Control-Allow-Origin` value for browser clients (set to your frontend origin in production) |

## API

### `GET /search`

All parameters are optional; no `q` means browse with `q=*`.

| Query param | Maps to Typesense | Notes |
|---|---|---|
| `type` (alias `search_type`) | selects collection(s) | `videos` (default), `webpages`, or `both` |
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
| `sort_by` | `sort_by` | `relevance` (default) or `segment_index` (ascending transcript order, videos only) |
| `domain` | `domain:=...` | Webpage domain filter (e.g. `blog.janestreet.com`) |
| `author` | `author:=...` | Webpage author filter |
| `site_name` | `site_name:=...` | Webpage site name filter |
| `extractor` | `extractor:=...` | Webpage extractor filter (`GenericExtractor`, `JaneStreetBlogExtractor`, `UberBlogExtractor`) |
| `page_id` | `page_id:=...` | Filter webpage passages to a single page |

Response shape:
- `type=videos` or `type=webpages` returns the raw Typesense search response for that collection.
- `type=both` runs both Typesense searches concurrently (`drogon::when_all` on two coroutines) and returns `{"videos": <typesense response>, "webpages": <typesense response>}`.
- Webpage passage hits include `passage_url` (appends `#:~:text=...` or `#anchor` to the page URL so clicking scrolls to the exact matched text), plus `anchor`, `text_fragment`, `char_start`, `char_end`, `heading`, `domain`, `title`, `author`, etc.

Fixed query settings: `query_by=content`, `sort_by=_text_match:desc,view_count:desc`, `prefix=true`, `text_match_type=max_score`, `highlight_full_fields=content` (`<mark>...</mark>` tags). The Typesense JSON response (hits/grouped_hits/found/highlights, etc.) is returned as-is with the upstream status code.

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

# Search videos + webpages in parallel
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
