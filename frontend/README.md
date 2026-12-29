# LectureSearch Frontend

Next.js 16 (App Router) + TypeScript + plain CSS search UI for LectureSearch.

## Features

- Keyword search across lecture transcripts via the Drogon backend (`GET /search`), with debounced search-as-you-type and shareable `?q=...` URLs.
- Result cards grouped by video: channel name, upload date, duration, view count, video title, embedded YouTube player, and matching transcript segments with highlights + clickable timestamps.
- Clicking a matching moment (or “Play first match”) jumps the embedded YouTube player to that timestamp (reloads iframe with `start=<seconds>&autoplay=1`). The initial player loads with `start=<first match seconds>`, so pressing play starts at the first match.
- **Transcript** button opens a side panel with the full transcript (fetched from the backend in pages via `video_id` + `sort_by=segment_index`) and clickable timestamps that seek the video player. Query terms are highlighted in the transcript; `Esc`, backdrop click, or the close button closes the panel.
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
