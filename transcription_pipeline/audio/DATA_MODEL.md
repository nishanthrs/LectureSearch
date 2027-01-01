# LectureSearch Search Data Model

## TL;DR

Use **Typesense** as the only database for search, with two collections:

1. **`videos`** — one lean document per video. Holds all video-level metadata (title, channel, playlists, upload date, duration, view counts, description, chapters). Used for metadata browse, filters, sorting, facets and **distinct channel/playlist lists**.
2. **`transcript_segments`** — one denormalized document per transcript segment. This is the **inverted index** for spoken-text search: Typesense tokenizes `content`, builds the inverted index (with stemming for English), and returns matched segments with a small set of denormalized video fields attached so a result card and timestamp link need no second lookup.

The per-video `.log` files remain the source of truth (cheap to re-parse and rebuild the index from). Typesense is a derived, rebuildable search index. See [`DESIGN.md`](DESIGN.md) for worker architecture, trigger/queue tradeoffs, and future embedding/summary stages.

Why two collections instead of one giant segment index or a separate SQL database:
- **Facets and distinct values are cheap on `videos`** — computing distinct channels or playlists over a few thousand video docs is ~1000x less work than over millions of segment docs.
- **The segment index stays lean.** Long fields (`description`, `chapters_json`, `channel_url`, `source_url`) are only stored once per video in `videos`, not repeated on every segment. Typesense keeps documents + indexes in RAM, so not duplicating metadata across ~1,000 segments per lecture matters.
- **No joins are needed for search results.** Fields needed on a result card (`title`, `channel`, `thumbnail_url`, `start_ms`, `end_ms`, `chapter_title`, `view_count`, etc.) are denormalized onto each segment doc.
- **Title matches don't pollute transcript search.** `title` is stored on segment docs (for display) but only indexed on `videos`. Searching `content` only means a query like "peak finding" doesn't return all 1,236 segments of a matching-title lecture.

### Why one document per segment in `transcript_segments` (not one doc per video)?

Typesense's unit of matching, ranking, highlighting, and returning a hit is a document. If all segments of a video lived in one document (`content` = full transcript, or a `segments: object[]` array), a query would match the whole video:

- **No timestamp per hit.** Typesense returns the parent video doc, not which segment matched; you'd have to load the transcript and re-run matching/scoring/timestamp lookup in app code. Typesense nested fields don't provide per-element hits (no `inner_hits` equivalent), so the matched segment's `start_ms`/`end_ms` aren't returned.
- **Passage-level ranking is lost.** One doc means the match score is computed over the entire 50–90 minute transcript; a video that mentions a term 20 times is one hit instead of ranked, timestamped moments. You can't paginate the best matching passages across lectures.
- **Highlighting is per matched value.** Segment docs give a clean snippet like `...of <mark>peak</mark> <mark>finding</mark>.` for that exact timestamp; a single concatenated field would highlight one span inside a 50–100 KB blob.
- **Grouping still gives video-level UX.** `group_by=video_id&group_limit=3` collapses segment hits into one result per video with its top matching moments — you can't recover multiple ranked passages from a single video doc.
- **Cheaper updates.** Re-indexing replaces small per-segment docs; a single transcript doc would be rewritten in full on every change.

One doc per video would only be preferable if the product were "which videos mention X" with no timestamps or snippets.

---

## Does this satisfy every search requirement?

| Requirement | How this model handles it | Efficient? |
|---|---|---|
| Full-text search on transcript | `transcript_segments.content` is the only tokenized/indexed field on segments. Uses Typesense's inverted index: tokenization, typo tolerance, prefix search, phrase/proximity ranking, highlighting (`highlight_full_fields=content`), and English stemming (`stem: true`, `locale: "en"`). | Yes — one postings structure, no tokenizing stored-only fields (`index: false`). |
| BM25-style relevance search | Typesense computes a per-field **text-match score** from term overlap/frequency, edit distance (typos), token proximity, and field weights, exposed as `_text_match`. See the BM25 caveat below. Default sort: `_text_match:desc,view_count:desc` so ties break toward popular videos. | Yes — built-in; no application-side scoring. |
| Filter by channel | `channel` and `channel_id` are `facet: true` string fields on **both** collections: `filter_by=channel:=\`MIT OpenCourseWare\`` or `channel_id:=UCEBb1b_L6zDS3xTUrIALZOw`. | Yes — faceted fields are indexed verbatim for O(1) filter lookups. |
| Filter by playlist name | `playlist_ids` and `playlist_titles` are `string[]` fields with `facet: true` on both collections: `filter_by=playlist_titles:=\`MIT 6.006 ...\`` or `playlist_ids:=PL...`. Arrays support a video belonging to multiple playlists. | Yes — array facets are indexed per-element. |
| Filter by view count (e.g. `> X`) | `view_count` is `int64` (not `int32`: some YouTube videos exceed 2.1B views) with `sort: true` on both collections: `filter_by=view_count:>1000000`. | Yes — numeric range filter on a single indexed numeric field. |
| Distinct channel names | Facet query on the small `videos` collection: `q=*&facet_by=channel&per_page=0&max_facet_values=250` returns every distinct channel and its video count. Same for `facet_by=playlist_titles`. | Yes — operates on one doc per video, not on segments. `max_facet_values` caps the list; if you ever have >1000 channels, add a tiny `channels` collection or cache the facet result. |
| Other metadata filters/sorts | `upload_date_ts` (int64, sortable/filterable for date ranges), `duration_seconds` (int32, range filter "long lectures only"), `language` (facet), `transcript_source` (`local`/`gpu`/`openrouter` facet), `like_count` (int64, sortable), and `view_count` as default popularity tiebreaker. | Yes — all numeric/enum fields are filterable/sortable; long text fields are stored-only. |
| Result → exact moment link | Every segment hit returns `video_id`, `start_ms`, `end_ms`; link to `https://www.youtube.com/watch?v={video_id}&t={start_ms // 1000}s`. | Yes — returned in the same query. |

### BM25 caveat (read this)

Typesense is **not a literal BM25 engine**. Its text-match score is built from BM25-like components (term overlap/frequency, proximity of query tokens, field weights, plus typo/edit-distance and prefix matching) but it does not expose tunable BM25 `k1`/`b` parameters. For this product that is usually *better* than strict BM25 because lecture transcripts are noisy (Whisper errors) and users type partial words; typo tolerance and prefix matching matter more than exact BM25 IDF math.

If you ever need **literal BM25** with configurable `k1`/`b` and exact BM25 scores, the schema maps directly to:
- **Postgres + ParadeDB `pg_search`** (BM25 over a `content` column, with regular SQL filters on videos/segments), or
- **SQLite FTS5** (`bm25()` ranking; fine for single-machine read-mostly), or
- **OpenSearch/Elasticsearch** (BM25 by default, heavier ops).

The rest of this document describes the implemented Typesense index.

---

## Collections and schemas

### 1. `videos`

One document per video. `id` is the YouTube `video_id` (Typesense's `id` field is implicit and not listed in `fields`).

```json
{
  "name": "videos",
  "fields": [
    {"name": "title", "type": "string", "index": true},
    {"name": "channel", "type": "string", "facet": true},
    {"name": "channel_id", "type": "string", "facet": true, "optional": true},
    {"name": "channel_url", "type": "string", "index": false, "optional": true},
    {"name": "upload_date", "type": "string", "index": false, "optional": true},
    {"name": "upload_date_ts", "type": "int64", "sort": true, "optional": true},
    {"name": "duration_seconds", "type": "int32", "sort": true, "optional": true},
    {"name": "view_count", "type": "int64", "sort": true},
    {"name": "like_count", "type": "int64", "sort": true, "optional": true},
    {"name": "comment_count", "type": "int64", "optional": true},
    {"name": "thumbnail_url", "type": "string", "index": false, "optional": true},
    {"name": "webpage_url", "type": "string", "index": false, "optional": true},
    {"name": "source_url", "type": "string", "index": false, "optional": true},
    {"name": "description", "type": "string", "index": false, "optional": true},
    {"name": "chapters_json", "type": "string", "index": false, "optional": true},
    {"name": "playlist_ids", "type": "string[]", "facet": true, "optional": true},
    {"name": "playlist_titles", "type": "string[]", "facet": true, "optional": true},
    {"name": "language", "type": "string", "facet": true, "optional": true},
    {"name": "transcript_source", "type": "string", "facet": true, "optional": true},
    {"name": "transcript_model", "type": "string", "index": false, "optional": true},
    {"name": "available_transcript_sources", "type": "string[]", "facet": true, "optional": true}
  ],
  "default_sorting_field": "view_count"
}
```

Design notes:
- `title` and `channel` are searchable (for "find the video/channel named X" from the videos collection); `channel`, `channel_id`, `playlist_ids`, `playlist_titles`, `language`, `transcript_source`, `available_transcript_sources` are `facet: true` for filters and distinct-value facets.
- `view_count`, `upload_date_ts`, `duration_seconds`, `like_count` are numeric and `sort: true` for range filters/sorts. `view_count` is required on every doc (default `0`) because it is `default_sorting_field`.
- `description`, `chapters_json`, URLs and model strings use `index: false`: they are stored on disk and returned, but not loaded into the search index (memory savings).
- `chapters_json` is a JSON string of `[{"start": seconds, "end": seconds|null, "title": "..."}]`; kept as a string because chapters only need to be displayed, not searched. If chapter-title search is ever required, promote it to a nested/array field or index it on segments (segments already carry the resolved `chapter_title`).
- `playlist_ids` / `playlist_titles` are populated from the playlist URL when the input URL is a playlist (including nested playlists on a channel's playlists tab).

Example document:

```json
{
  "id": "HtSuA80QTyo",
  "title": "Lecture 1: Algorithmic Thinking, Peak Finding",
  "channel": "MIT OpenCourseWare",
  "channel_id": "UCEBb1b_L6zDS3xTUrIALZOw",
  "channel_url": "https://www.youtube.com/channel/UCEBb1b_L6zDS3xTUrIALZOw",
  "upload_date": "2013-01-14",
  "upload_date_ts": 1358121600,
  "duration_seconds": 3201,
  "view_count": 6037136,
  "like_count": 76138,
  "comment_count": 2200,
  "thumbnail_url": "https://i.ytimg.com/...",
  "webpage_url": "https://www.youtube.com/watch?v=HtSuA80QTyo",
  "source_url": "https://www.youtube.com/watch?v=HtSuA80QTyo",
  "description": "MIT 6.006 Introduction to Algorithms, Fall 2011 ...",
  "chapters_json": "[{\"start\": 0.0, \"end\": 21.0, \"title\": \"Introduction\"}, ...]",
  "language": "en",
  "transcript_source": "openrouter",
  "transcript_model": "openai/whisper-large-v3-turbo",
  "available_transcript_sources": ["local", "openrouter"]
}
```

### 2. `transcript_segments`

One document per transcript segment (the unit returned by the transcription log). This is the collection queried for spoken-text search.

```json
{
  "name": "transcript_segments",
  "fields": [
    {"name": "video_id", "type": "string", "facet": true},
    {"name": "segment_index", "type": "int32"},
    {"name": "content", "type": "string", "index": true, "stem": true, "locale": "en"},
    {"name": "start_ms", "type": "int32", "sort": true},
    {"name": "end_ms", "type": "int32", "optional": true},
    {"name": "title", "type": "string", "index": false, "optional": true},
    {"name": "channel", "type": "string", "facet": true},
    {"name": "channel_id", "type": "string", "facet": true, "optional": true},
    {"name": "playlist_ids", "type": "string[]", "facet": true, "optional": true},
    {"name": "playlist_titles", "type": "string[]", "facet": true, "optional": true},
    {"name": "chapter_title", "type": "string", "index": false, "optional": true},
    {"name": "upload_date_ts", "type": "int64", "sort": true, "optional": true},
    {"name": "duration_seconds", "type": "int32", "sort": true, "optional": true},
    {"name": "view_count", "type": "int64", "sort": true},
    {"name": "like_count", "type": "int64", "sort": true, "optional": true},
    {"name": "language", "type": "string", "facet": true, "optional": true},
    {"name": "transcript_source", "type": "string", "facet": true},
    {"name": "transcript_model", "type": "string", "index": false, "optional": true},
    {"name": "thumbnail_url", "type": "string", "index": false, "optional": true},
    {"name": "webpage_url", "type": "string", "index": false, "optional": true}
  ],
  "default_sorting_field": "view_count"
}
```

Design notes:
- **`content` is the only tokenized/indexed field on segments** (with stemming + `locale: "en"`). `title` is stored-only; title search happens on the `videos` collection. This keeps the segment index minimal and avoids every segment matching title tokens.
- Timestamps are integer **milliseconds** (`start_ms`, `end_ms`) rather than float seconds: smaller, exact, and directly sortable/filterable; `int32` holds up to ~24 days of video. `segment_index` preserves transcript order.
- Result-card fields (`title`, `channel`, `thumbnail_url`, `webpage_url`, `view_count`, `start_ms`, `end_ms`, `chapter_title`) are denormalized onto each segment so search results are complete without a join or second lookup.
- Filter fields (`channel`, `channel_id`, `playlist_ids`, `playlist_titles`, `language`, `transcript_source`, `view_count`, `upload_date_ts`, `duration_seconds`) are indexed on segments too, so a single transcript query can apply metadata filters.
- `chapter_title` is resolved from the video's chapters at index time (segment start inside a chapter); stored-only for display.
- Stored-only URLs use `index: false` to avoid indexing them.

Example document:

```json
{
  "id": "HtSuA80QTyo_12",
  "video_id": "HtSuA80QTyo",
  "segment_index": 12,
  "content": "So we'll start with a one-dimensional version of what we call peak finding.",
  "start_ms": 957480,
  "end_ms": 961000,
  "title": "Lecture 1: Algorithmic Thinking, Peak Finding",
  "channel": "MIT OpenCourseWare",
  "channel_id": "UCEBb1b_L6zDS3xTUrIALZOw",
  "chapter_title": "1D peak finding",
  "upload_date_ts": 1358121600,
  "duration_seconds": 3201,
  "view_count": 6037136,
  "like_count": 76138,
  "language": "en",
  "transcript_source": "openrouter",
  "transcript_model": "openai/whisper-large-v3-turbo",
  "thumbnail_url": "https://i.ytimg.com/...",
  "webpage_url": "https://www.youtube.com/watch?v=HtSuA80QTyo"
}
```

---

## Query recipes

### Full-text transcript search

```
GET /collections/transcript_segments/documents/search
  ?q=peak%20finding
  &query_by=content
  &sort_by=_text_match:desc,view_count:desc
  &highlight_full_fields=content
  &highlight_start_tag=<mark>
  &highlight_end_tag=</mark>
  &per_page=20
```

Python helper (`transcription_pipeline.search_index`):

```python
from transcription_pipeline.search_index import make_client, search_transcripts
client = make_client()  # localhost:8108; api key from TYPESENSE_API_KEY or .typesense/api-key
res = search_transcripts(client, "peak finding", per_page=20)
```

### Filter by channel, playlist, view count (single transcript query)

```python
search_transcripts(
    client,
    "dynamic programming",
    channel="MIT OpenCourseWare",              # channel:=`MIT OpenCourseWare`
    playlist_title="MIT 6.006 Introduction to Algorithms, Fall 2011",
    min_view_count=1_000_000,                  # view_count:>1000000
    per_page=20,
)
```

### Group hits by video (show top matching moments per video)

```python
search_transcripts(client, "netflix", group_by_video=True, group_limit=3)
# response["grouped_hits"] -> each group_key is a video_id, hits are top segments
```

### Search/browse video metadata (titles, filters, facets)

```python
from transcription_pipeline.search_index import search_videos
search_videos(client, "data warehouse")        # title/channel search on videos
search_videos(client, "*", min_view_count=1_000_000)  # browse popular videos
search_videos(client, "*", playlist_title="MIT 6.006 Introduction to Algorithms, Fall 2011")
```

### Distinct channel names (and playlists)

```python
from transcription_pipeline.search_index import list_channels, list_playlists
list_channels(client)   # facet_by=channel on videos, per_page=0
list_playlists(client)  # facet_by=playlist_titles on videos
```

Or directly: `q=*&facet_by=channel&max_facet_values=250&per_page=0` on `videos`.

### Get all segments of one video (e.g. for the video detail page)

```
q=*&query_by=content&filter_by=video_id:=HtSuA80QTyo&sort_by=segment_index:asc&per_page=250
```

---

## Ingestion strategy

`python3 -m transcription_pipeline.search_index <logs_dir>`:

1. Parses every `.log` file (`parse_log_file`) into video metadata + transcript sections (`local` / `gpu` / `openrouter`, status, model, language, timestamps in ms).
2. Chooses **one canonical transcript per video** (`--source auto` prefers `openrouter`, then `gpu`, then `local`; override with `--source local`, `--source gpu`, or `--source openrouter`). Only one transcript is indexed per video so results don't contain duplicate videos from multiple providers. `videos.available_transcript_sources` records which providers exist.
3. For each video: deletes existing segments where `video_id:=<id>` (so a re-transcription with fewer/different segments can't leave stale docs), then upserts the `videos` document and the `transcript_segments` documents in batches (`action=upsert`).
4. `--recreate` drops and recreates both collections; otherwise missing collections are created automatically.

Canonical/source-of-truth data stays in the `.log` files on disk (and could later be JSON sidecars or Postgres if needed); the Typesense collections can always be rebuilt from them with `--recreate`.

### Segment granularity

The current model indexes one document per Whisper/OpenRouter segment. OpenRouter's segmenter produces sentence-ish segments (~3–8 s), which is good for phrase proximity and highlighting; local MLX segments are shorter (2–5 s) and can split a sentence across docs, reducing phrase/proximity quality. If local-only videos become the norm, merge adjacent segments into ~15–30 s passages (with child timestamps) before indexing — a preprocessing change that does not require schema changes.

---

## Validation performed

With the 4 logs currently in `transcription_pipeline/logs` (4 videos, 3,430 indexed segments):

- Indexing took ~0.5 s; collection counts: `videos` = 4, `transcript_segments` = 3,430.
- `search_transcripts("peak finding")` → 21 spoken-text hits with correct `<mark>` highlights; top hit is the "1D peak finding" section of the MIT 6.006 lecture.
- Typo query `"microservcies"` → matches the Netflix microservices talk.
- Channel filter + query `"data warehouse"` with `channel="Jane Street"` → only that channel's video.
- `min_view_count=1_000_000` filter → only videos above 1M views.
- `list_channels` (facet over `videos`) → `["Jane Street", "InfoQ", "MIT OpenCourseWare"]`.
- Playlist filtering verified with a synthetic playlist log in a scratch Typesense instance (`playlist_titles:=...` and `playlist_ids:=...` match expected videos).
