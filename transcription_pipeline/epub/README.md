# Book Extraction Pipeline (EPUB + PDF)

Extracts metadata and text from EPUB and PDF books, writes one `.log` file per book, and optionally indexes book metadata + text passages into Typesense.

- **Formats** — `.epub` via [ebooklib](https://github.com/aerkalov/ebooklib) + BeautifulSoup, `.pdf` via [PyMuPDF](https://pymupdf.readthedocs.io/). Extension matching is case-insensitive.
- **Metadata** — title, author(s), publisher, published date/timestamp, language, ISBN, description, subjects, page count (PDF), format, extractor, word/char counts, deterministic 16-char `book_id` from the file SHA-256, content hash, timings.
- **Robust EPUB handling** — follows the spine order, skips navigation/TOC documents and `<nav>` blocks, strips scripts/styles/images/forms, removes zero-width/control characters, extracts headings, paragraphs, list items, quotes, code blocks and tables, and falls back to the filename for missing title/ISBN. Metadata values are normalized (e.g. `urn:isbn:...` → `9781633437166`, `en-us` → `en`).
- **Robust PDF handling** — extracts text blocks per page with page numbers (1-based), handles encrypted/unreadable PDFs with clear errors, sanitizes metadata, and falls back safely when optional metadata fields are missing.
- **Locations** — PDF passages carry `page_number` (`location_type=page`); EPUB passages carry a 1-based character location `loc` (`location_type=loc`) in reading order. Passages are grouped into ~1000-char chunks; headings flush a passage and are stored as `heading`.

## Setup

Dependencies (`ebooklib`, `pymupdf`, plus `beautifulsoup4`/`lxml`) are in `transcription_pipeline/requirements.txt` and installed in the existing virtualenv:

```sh
transcription_pipeline/.venv/bin/pip3 install -r transcription_pipeline/requirements.txt
```

## Usage

Extract a book and write its log:

```sh
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.epub book.epub
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.epub paper.pdf
```

Extract and index into Typesense in one command:

```sh
./transcription_pipeline/typesense_local.sh start

transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.epub book.epub --index

# skip books whose logs already exist and (re)index the existing logs
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.epub book.epub --skip-existing --index
```

Batch-index already-written book logs:

```sh
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.epub.search_index \
  transcription_pipeline/epub/logs --recreate
```

Options for `python3 -m transcription_pipeline.epub`:

- `--output-dir DIR` — log directory (default `transcription_pipeline/epub/logs`)
- `--skip-existing` — skip extracting books whose log exists (still indexes them with `--index`)
- `--index` / `--index-typesense` — index each book into Typesense after writing its log
- `--recreate` — with `--index`, drop and recreate the book collections before indexing
- `--typesense-host`, `--typesense-port`, `--typesense-protocol`, `--typesense-api-key` — Typesense connection overrides (or `TYPESENSE_*` env vars; API key also read from `transcription_pipeline/.typesense/api-key`)

## Log output

One log per book at `<output-dir>/<book_id>.log`:

```
================================================================================
LectureSearch book log
================================================================================
generated_at: 2026-12-29T02:30:00Z

[BOOK METADATA]
book_id: 559069fe5bcd4958
source_path: /path/to/book.epub
source_filename: book.epub
file_hash: 559069fe...
format: epub
title: Example Book
author: Jane Doe
publisher: Example Press
published_date: 2024-09-12
published_ts: 1726099200
language: en
isbn: 9781633437166
description: ...
subjects: ["Computers"]
page_count: unknown
extractor: EpubExtractor
word_count: 87754
char_count: 564140
block_count: 3035
content_hash: 3b918d4a9301b0d6

[CONTENT]
# Example Book

<!-- page: 1 -->
Intro paragraph text...

## Chapter 1

More text...

[TIMINGS]
extract_seconds: 0.313
total_seconds: 0.339
```

For EPUB logs, `[CONTENT]` has no page markers (locations are computed as character offsets in reading order). For PDF logs, `<!-- page: N -->` markers precede blocks from page N.

## Typesense collections

- `books` — one doc per book: `id` = `book_id`; `title` (indexed), `author` (facet), `publisher` (facet), `published_date`, `published_ts`, `language` (facet), `isbn` (facet), `format` (facet, `epub`/`pdf`), `description`, `subjects` (facet), `source_filename`, `source_path`, `file_hash`, `extractor` (facet), `word_count` (default sort), `char_count`, `block_count`, `passage_count`, `page_count`, `content_hash`, `scraped_at`, `scraped_at_ts`.
- `book_passages` — one doc per ~1000-char passage grouped by heading/page: `id` = `<book_id>_<passage_index>`; `book_id` (facet), `passage_index`, `content` (indexed + stemmed), `heading` (indexed), `location_type` (facet, `page`/`loc`), `page_number` (PDF, sortable), `loc` (EPUB, sortable), `char_start`/`char_end`, plus denormalized book metadata (`title`, `author`, `publisher`, `published_date`, `published_ts`, `language`, `isbn`, `format`, `extractor`, `page_count`, `passage_count`, `word_count`). Book metadata is denormalized onto each passage so search results and the passage side panel can be rendered without a join.

Indexing is idempotent per book: existing passages with the same `book_id` are deleted before upserting the book doc and passages.

## Search helper

```python
from transcription_pipeline.epub.search_index import make_client, search_books

client = make_client()
response = search_books(client, "attention mechanism", author="Sebastian Raschka")
```
