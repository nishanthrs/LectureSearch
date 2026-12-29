# LectureSearch Frontend

Next.js 16 (App Router) + TypeScript + plain CSS search UI for LectureSearch.

## Features

- **Source selector**: `Both` / `Videos` / `Webpages` (URL param `type=videos|webpages|both`); `Both` calls the backend with `type=both` which runs both Typesense searches in parallel.
- Result cards grouped by source: video cards have channel/date/views, matching snippet moments with clickable timestamps, embedded YouTube player starting at the first match, and a full **Transcript** side panel.
- Webpage result cards show domain/site/author/published date/word count, the matched passage with highlights and section heading, and link to the exact passage (`passage_url`, a `#:~:text=…` text fragment or DOM `#anchor`) so clicking scrolls to and highlights the matching text on the source page.
- Keyword search via the Drogon backend (`GET /search`) with debounced search-as-you-type and shareable `?q=...&type=...` URLs.
- Result cards grouped by video: channel name, upload date, duration, view count, video title, embedded YouTube player, and matching transcript segments with highlights + clickable timestamps.
- Clicking a matching moment (or “Play first match”) jumps the embedded YouTube player to that timestamp (reloads iframe with `start=<seconds>&autoplay=1`). The initial player loads with `start=<first match seconds>`, so pressing play starts at the first match.
- **Transcript** button opens a side panel with the full transcript (fetched from the backend in pages via `video_id` + `sort_by=segment_index`) and clickable timestamps that seek the video player. Query terms are highlighted in the transcript; `Esc`, backdrop click, or the close button closes the panel.
- Webpage searches query `webpage_passages` via the backend; results show metadata + a passage excerpt linking to the matched text (`#:~:text=...` text fragment) on the original page.
- Loading skeletons, empty state, error/retry state, responsive layout, and reduced-motion support.

## Prerequisites

Run the local Typesense server, index some transcription logs, and run the Drogon backend:

```sh
# from repo root
./transcription_pipeline/typesense_local.sh start
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.search_index transcription_pipeline/logs
./backend/build/lecture_search_backend        # http://127.0.0.1:8080
```

## Run the frontend

```sh
cd frontend
npm install
npm run dev            # http://localhost:3000
# or production build:
npm run build
npm run start
```

If port 3000 is taken, use `npm run dev -- -p 3100` / `npm run start -- -p 3100`.

The backend base URL defaults to `http://127.0.0.1:8080`. Override it with `frontend/.env.local`:

```sh
NEXT_PUBLIC_API_BASE_URL=http://127.0.0.1:8080
```

The backend sends CORS headers (`CORS_ORIGIN`, default `*`) so the browser can call it directly during local development.
