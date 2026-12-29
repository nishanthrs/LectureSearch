# LectureSearch Frontend

Next.js 16 (App Router) + TypeScript + plain CSS search UI for LectureSearch.

## Features

- **Source selector**: `All` / `Videos` / `Webpages` / `Books`. `All` (the default, value `both`) calls the backend with `type=both`, which runs the three Typesense searches (videos, webpages, books) concurrently; single-source modes call `type=videos|webpages|books`. Shareable URL params: `?q=...&type=videos|webpages|books` (`All` omits `type`; `type=all` is also accepted as an alias for `All`).
- **Result cards grouped by source**:
  - **Videos**: channel name, upload date, duration, view count, embedded YouTube player starting at the first match, and matching transcript segments with highlights + clickable timestamps. Clicking a moment jumps the player to that timestamp. A **Transcript** button opens a side panel with the full transcript (fetched from the backend in pages via `video_id` + `sort_by=segment_index`) and clickable timestamps that seek the player.
  - **Webpages**: domain/site/author/published date/word count, the matched passage with highlights and section heading, and a link to the exact passage (`passage_url`, a `#:~:text=…` text fragment or DOM `#anchor`) so clicking scrolls to and highlights the matching text on the source page.
  - **Books**: publisher/author/date/format (`EPUB`/`PDF`)/ISBN/page count/word count, the matched passage with highlights, section heading, and a **Page N** (PDF) or **Loc N** (EPUB) label. Clicking the passage or “View all passages” opens a side panel listing **all text passages** for that book (fetched via `book_id` + `sort_by=passage_index`), each with its Page/Loc label and heading; it scrolls to the matching passage, highlights query terms, and lets you click any Page/Loc label to mark a passage. `Esc`, backdrop click, or the close button closes the panel.
- Keyword search via the Drogon backend (`GET /search`) with debounced search-as-you-type.
- Loading skeletons, empty state, error/retry state, responsive layout, and reduced-motion support.

## Prerequisites

Run the local Typesense server, index some logs, and run the Drogon backend:

```sh
# from repo root
./transcription_pipeline/typesense_local.sh start

# videos (required for the video source; webpages/books optional)
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.audio.search_index transcription_pipeline/audio/logs
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.webpages.search_index transcription_pipeline/webpages/logs
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.epub.search_index transcription_pipeline/epub/logs

./backend/build/lecture_search_backend        # http://127.0.0.1:8080
```

Extract and index EPUB/PDF books directly with:

```sh
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.epub book.epub --index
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
