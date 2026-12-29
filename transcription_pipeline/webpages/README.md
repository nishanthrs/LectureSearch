# Web Page Scraping Pipeline

Scrapes text from web pages (technical blogs and articles), writes one `.log` file per page, and optionally indexes the pages and their text passages into Typesense.

Based on the generic tech-blog scraper approach (domain-specific extractors for known blogs plus a generic extraction fallback), simplified and hardened:

- **Text only** — images, videos, iframes, scripts, styles, nav/footer/aside/form elements are stripped/ignored.
- **Domain extractors** — `UberBlogExtractor` (`uber.com/blog`) and `JaneStreetBlogExtractor` (`blog.janestreet.com`), with a generic fallback.
- **Generic extraction** — [trafilatura](https://github.com/adbar/trafilatura) (Markdown output with headings/lists/quotes/code/tables) then BeautifulSoup heuristics if trafilatura returns nothing.
- **Removed newspaper3k** (older/heavier, largely redundant with trafilatura + BeautifulSoup).
- **Robust fetching** — browser-like session headers, per-request timeout, streaming response with max size (8 MB), HTML content-type check, retries with backoff/`Retry-After` for transient errors (408/425/429/5xx/network), redirect handling, encoding detection fallback.
- **Clean text/metadata** — NUL/control-char removal, whitespace normalization, title/author/published date/site name/description/language/canonical URL extraction, deterministic 16-char `page_id` from the canonicalized source URL, content hash, word/char counts, timings.

## Setup

Dependencies (`beautifulsoup4`, `trafilatura`) are in `transcription_pipeline/requirements.txt` and installed in the existing virtualenv:

```sh
transcription_pipeline/.venv/bin/pip3 install -r transcription_pipeline/requirements.txt
```

## Usage

Scrape URLs and write logs:

```sh
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.webpages "https://example.com/blog/post"
```

Scrape and index into Typesense in one command (same pattern as the audio transcription CLI):

```sh
./transcription_pipeline/typesense_local.sh start

transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.webpages \
  "https://example.com/blog/post" --index

# index existing logs without re-scraping
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.webpages \
  "https://example.com/blog/post" --skip-existing --index
```

Batch-index already-written webpage logs:

```sh
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline.webpages.search_index \
  transcription_pipeline/webpages/logs --recreate
```

Options for `python3 -m transcription_pipeline.webpages`:

- `--output-dir DIR` — log directory (default `transcription_pipeline/webpages/logs`)
- `--skip-existing` — skip scraping pages whose log exists (still indexes them with `--index`)
- `--timeout SECONDS` — HTTP timeout (default 20)
- `--retries N` — HTTP retry attempts (default 3)
- `--delay SECONDS` — delay between URLs (default 1.0)
- `--index` / `--index-typesense` — index each page into Typesense after writing its log
- `--typesense-host`, `--typesense-port`, `--typesense-protocol`, `--typesense-api-key` — Typesense connection overrides (or `TYPESENSE_*` env vars; API key also read from `transcription_pipeline/.typesense/api-key`)

## Log output

One log per page at `<output-dir>/<page_id>.log`:

```
================================================================================
LectureSearch webpage log
================================================================================
generated_at: 2026-12-29T02:30:00Z

[PAGE METADATA]
page_id: 4f2b...
source_url: https://example.com/blog/post?utm_source=x
url: https://example.com/blog/post
canonical_url: https://example.com/blog/post
title: Example Post
author: Jane Doe
published_date: 2026-01-15T00:00:00Z
published_ts: 1768435200
site_name: Example Blog
domain: example.com
language: en
description: ...
extractor: GenericExtractor
word_count: 1234
char_count: 7890
content_hash: abcd...
block_count: 42

[CONTENT]
<!-- anchor: example-post -->

# Example Post

Intro paragraph text...

<!-- anchor: section-heading -->

## Section heading

More text...

[TIMINGS]
fetch_seconds: 0.412
extract_seconds: 0.083
total_seconds: 0.495
```

## Typesense collections

- `webpages` — one doc per page: `id` = `page_id`; `url`, `canonical_url`, `source_url`, `domain` (facet), `site_name` (facet), `title` (indexed), `author` (facet), `published_date`, `published_ts`, `description`, `language` (facet), `extractor` (facet), `word_count` (default sort), `char_count`, `block_count`, `passage_count`, `content_hash`, `scraped_at`, `scraped_at_ts`.
- `webpage_passages` — one doc per ~1000-char passage grouped by section heading: `page_id` (facet), `passage_index`, `content` (indexed + stemmed), `heading` (indexed), `anchor` (DOM id / nearest section id if present), `text_fragment` (W3C `:~:text=...` target for the passage start), `passage_url` (`url#:~:text=...` so clicking scrolls to and highlights the exact matched text), `char_start`/`char_end` (offsets in the page content), `title`, `url`, `domain` (facet), `site_name`, `author`, `published_ts`, `language`, `extractor`, `word_count` (default sort). Page metadata is denormalized onto each passage so search results can be rendered without a join.

Indexing is idempotent per page: existing passages with the same `page_id` are deleted before upserting the page doc and passages. Block anchors are preserved in the `.log` `[CONTENT]` section as `<!-- anchor: ... -->` comment lines; passages without a DOM anchor still get a text-fragment URL for exact scroll-to-text linking.
