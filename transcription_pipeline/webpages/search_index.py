"""Parse webpage .log files and index them into Typesense.

Two collections are used:

* ``webpages`` — one document per page (metadata: url, domain, title, author,
  published date, word count, ...), for metadata browse/filter/facets.
* ``webpage_passages`` — one document per passage (~1000 chars), with page
  metadata denormalized onto it; searched by the page text.

Run the batch indexer with::

    python3 -m transcription_pipeline.webpages.search_index transcription_pipeline/webpages/logs
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence
from urllib.parse import quote

from .scraper import TextBlock, blocks_from_markdown, sanitize_text

DEFAULT_LOGS_DIR = Path(__file__).resolve().parent / "logs"
DEFAULT_TYPESENSE_HOST = "127.0.0.1"
DEFAULT_TYPESENSE_PORT = 8108
DEFAULT_TYPESENSE_PROTOCOL = "http"
TRANSCRIPTION_DIR = Path(__file__).resolve().parent.parent
LOCAL_TYPESENSE_DIR = TRANSCRIPTION_DIR / ".typesense"
LOCAL_TYPESENSE_API_KEY_FILE = LOCAL_TYPESENSE_DIR / "api-key"

WEBPAGES_COLLECTION = "webpages"
WEBPAGE_PASSAGES_COLLECTION = "webpage_passages"

MAX_PASSAGE_CHARS = 1000

WEBPAGES_SCHEMA: dict[str, Any] = {
    "name": WEBPAGES_COLLECTION,
    "fields": [
        {"name": "url", "type": "string", "index": False},
        {"name": "canonical_url", "type": "string", "index": False, "optional": True},
        {"name": "source_url", "type": "string", "index": False, "optional": True},
        {"name": "domain", "type": "string", "facet": True},
        {"name": "site_name", "type": "string", "facet": True, "optional": True},
        {"name": "title", "type": "string", "index": True},
        {"name": "author", "type": "string", "facet": True, "optional": True},
        {"name": "published_date", "type": "string", "index": False, "optional": True},
        {"name": "published_ts", "type": "int64", "sort": True, "optional": True},
        {"name": "description", "type": "string", "index": False, "optional": True},
        {"name": "language", "type": "string", "facet": True, "optional": True},
        {"name": "extractor", "type": "string", "facet": True, "optional": True},
        {"name": "word_count", "type": "int32", "sort": True},
        {"name": "char_count", "type": "int32", "sort": True},
        {"name": "block_count", "type": "int32", "optional": True},
        {"name": "passage_count", "type": "int32", "optional": True},
        {"name": "content_hash", "type": "string", "index": False, "optional": True},
        {"name": "scraped_at", "type": "string", "index": False, "optional": True},
        {"name": "scraped_at_ts", "type": "int64", "sort": True, "optional": True},
    ],
    "default_sorting_field": "word_count",
}

WEBPAGE_PASSAGES_SCHEMA: dict[str, Any] = {
    "name": WEBPAGE_PASSAGES_COLLECTION,
    "fields": [
        {"name": "page_id", "type": "string", "facet": True},
        {"name": "passage_index", "type": "int32"},
        {"name": "content", "type": "string", "index": True, "stem": True, "locale": "en"},
        {"name": "heading", "type": "string", "index": True, "optional": True},
        {"name": "anchor", "type": "string", "index": False, "optional": True},
        {"name": "text_fragment", "type": "string", "index": False, "optional": True},
        {"name": "passage_url", "type": "string", "index": False, "optional": True},
        {"name": "char_start", "type": "int32", "optional": True},
        {"name": "char_end", "type": "int32", "optional": True},
        {"name": "title", "type": "string", "index": False, "optional": True},
        {"name": "url", "type": "string", "index": False},
        {"name": "canonical_url", "type": "string", "index": False, "optional": True},
        {"name": "domain", "type": "string", "facet": True},
        {"name": "site_name", "type": "string", "facet": True, "optional": True},
        {"name": "author", "type": "string", "facet": True, "optional": True},
        {"name": "published_ts", "type": "int64", "sort": True, "optional": True},
        {"name": "language", "type": "string", "facet": True, "optional": True},
        {"name": "extractor", "type": "string", "facet": True, "optional": True},
        {"name": "word_count", "type": "int32", "sort": True},
    ],
    "default_sorting_field": "word_count",
}


@dataclass
class ParsedPageLog:
    path: Optional[Path] = None
    generated_at: Optional[str] = None
    metadata: dict[str, Any] = field(default_factory=dict)
    blocks: list[TextBlock] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)


@dataclass
class Passage:
    index: int
    heading: Optional[str]
    content: str
    anchor: Optional[str] = None
    text_fragment: Optional[str] = None
    char_start: int = 0
    char_end: int = 0


_METADATA_FIELD_RE = re.compile(r"^([a-z_]+):(?:\s?(.*))?$")
_TIMING_LINE_RE = re.compile(r"^([a-z0-9_]+)_seconds:\s*([0-9]+(?:\.[0-9]+)?)$")


def _none_if_unknown(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    value = value.strip()
    if value in ("", "unknown", "(none)"):
        return None
    return value


def _parse_int(value: Optional[str]) -> Optional[int]:
    value = _none_if_unknown(value)
    if value is None:
        return None
    try:
        return int(float(value.replace(",", "")))
    except ValueError:
        return None


def _parse_iso_timestamp(value: Optional[str]) -> Optional[int]:
    value = _none_if_unknown(value)
    if value is None:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return None


def parse_page_log_text(text: str, path: Optional[Path] = None) -> ParsedPageLog:
    """Parse the text of one webpage log file."""
    parsed = ParsedPageLog(path=path)
    lines = text.splitlines()
    section = "header"
    metadata_raw: dict[str, str] = {}
    content_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if stripped == "[PAGE METADATA]":
            section = "metadata"
            continue
        if stripped == "[CONTENT]":
            section = "content"
            continue
        if stripped == "[TIMINGS]":
            section = "timings"
            continue
        if stripped.startswith("===="):
            continue

        if section == "header":
            match = _METADATA_FIELD_RE.match(line)
            if match and match.group(1) == "generated_at":
                parsed.generated_at = _none_if_unknown(match.group(2) or "")
            continue

        if section == "metadata":
            match = _METADATA_FIELD_RE.match(line)
            if match:
                metadata_raw[match.group(1)] = (match.group(2) or "").strip()
            continue

        if section == "content":
            content_lines.append(line)
            continue

        if section == "timings":
            match = _TIMING_LINE_RE.match(stripped)
            if match:
                parsed.timings[match.group(1)] = float(match.group(2))
            continue

    content_text = "\n".join(content_lines).strip()
    blocks = (
        []
        if not content_text or content_text == "(none)"
        else blocks_from_markdown(content_text)
    )

    scraped_at = _none_if_unknown(metadata_raw.get("scraped_at")) or parsed.generated_at
    parsed.metadata = {
        "page_id": _none_if_unknown(metadata_raw.get("page_id"))
        or (path.stem if path is not None else None),
        "source_url": _none_if_unknown(metadata_raw.get("source_url")),
        "url": _none_if_unknown(metadata_raw.get("url")),
        "canonical_url": _none_if_unknown(metadata_raw.get("canonical_url")),
        "title": _none_if_unknown(metadata_raw.get("title")),
        "author": _none_if_unknown(metadata_raw.get("author")),
        "published_date": _none_if_unknown(metadata_raw.get("published_date")),
        "published_ts": _parse_int(metadata_raw.get("published_ts")),
        "site_name": _none_if_unknown(metadata_raw.get("site_name")),
        "domain": _none_if_unknown(metadata_raw.get("domain")),
        "language": _none_if_unknown(metadata_raw.get("language")),
        "description": _none_if_unknown(metadata_raw.get("description")),
        "extractor": _none_if_unknown(metadata_raw.get("extractor")),
        "word_count": _parse_int(metadata_raw.get("word_count")),
        "char_count": _parse_int(metadata_raw.get("char_count")),
        "content_hash": _none_if_unknown(metadata_raw.get("content_hash")),
        "block_count": _parse_int(metadata_raw.get("block_count")),
        "scraped_at": scraped_at,
        "scraped_at_ts": _parse_iso_timestamp(scraped_at),
    }
    parsed.blocks = blocks
    return parsed


def parse_page_log_file(path: str | Path) -> ParsedPageLog:
    log_path = Path(path)
    return parse_page_log_text(log_path.read_text(encoding="utf-8", errors="replace"), log_path)


def collect_log_files(paths: Sequence[str | Path]) -> list[Path]:
    files: list[Path] = []
    for raw in paths:
        path = Path(raw).expanduser()
        if path.is_dir():
            files.extend(sorted(p for p in path.iterdir() if p.is_file() and p.suffix == ".log"))
        elif path.is_file():
            files.append(path)
        else:
            raise FileNotFoundError(f"Log path not found: {raw}")
    seen: set[Path] = set()
    unique: list[Path] = []
    for path in files:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            unique.append(path)
    return unique


def _split_text(text: str, max_chars: int) -> list[str]:
    """Split text into chunks <= max_chars, preferring word boundaries."""
    chunks: list[str] = []
    remaining = text.strip()
    while remaining:
        if len(remaining) <= max_chars:
            chunks.append(remaining)
            break
        window = remaining[:max_chars]
        split_at = max(window.rfind(" "), window.rfind("\n"))
        if split_at <= max_chars // 3:
            split_at = max_chars
        chunk = remaining[:split_at].strip()
        if chunk:
            chunks.append(chunk)
        remaining = remaining[split_at:].strip()
    return chunks


def make_text_fragment(
    content: str, max_words: int = 12, max_chars: int = 120
) -> Optional[str]:
    """Build a W3C text-fragment directive (~:text=...) for the passage start."""
    cleaned = sanitize_text(content)
    if not cleaned:
        return None
    words = cleaned.split()
    excerpt = ""
    for word in words[:max_words]:
        candidate = f"{excerpt} {word}".strip()
        if len(candidate) > max_chars:
            break
        excerpt = candidate
    if len(excerpt) < 8:
        excerpt = cleaned[:max_chars].strip()
    if not excerpt:
        return None
    if excerpt not in cleaned:
        excerpt = cleaned[:max_chars].strip()
    if not excerpt:
        return None
    return ":~:text=" + quote(excerpt, safe="")


def build_passages(
    blocks: Sequence[TextBlock], max_chars: int = MAX_PASSAGE_CHARS
) -> list[Passage]:
    """Group content blocks into ~max_chars passages with anchor + offsets."""
    passages: list[Passage] = []
    current_heading: Optional[str] = None
    current_heading_anchor: Optional[str] = None
    buffer: list[str] = []
    buffer_chars = 0
    buffer_anchor: Optional[str] = None
    buffer_start = 0
    buffer_end = 0

    block_offsets: list[tuple[int, int]] = []
    cursor = 0
    for block in blocks:
        start = cursor
        end = start + len(block.text)
        block_offsets.append((start, end))
        cursor = end + 1

    def flush() -> None:
        nonlocal buffer, buffer_chars, buffer_anchor, buffer_start, buffer_end
        if buffer:
            text = " ".join(part for part in buffer if part).strip()
            if text:
                passages.append(
                    Passage(
                        index=len(passages),
                        heading=current_heading,
                        content=text,
                        anchor=buffer_anchor,
                        text_fragment=make_text_fragment(text),
                        char_start=buffer_start,
                        char_end=buffer_end,
                    )
                )
        buffer = []
        buffer_chars = 0
        buffer_anchor = None
        buffer_start = 0
        buffer_end = 0

    for block_index, block in enumerate(blocks):
        block_start, block_end = block_offsets[block_index]
        if block.kind == "heading":
            flush()
            heading_text = sanitize_text(block.text)
            if heading_text:
                current_heading = heading_text
            current_heading_anchor = block.anchor or None
            continue
        text = sanitize_text(block.text)
        if not text:
            continue
        block_anchor = block.anchor or current_heading_anchor
        if len(text) > max_chars:
            flush()
            search_cursor = 0
            for piece in _split_text(text, max_chars):
                piece_pos = text.find(piece, search_cursor)
                if piece_pos < 0:
                    piece_pos = search_cursor
                search_cursor = piece_pos + len(piece)
                passages.append(
                    Passage(
                        index=len(passages),
                        heading=current_heading,
                        content=piece,
                        anchor=block_anchor,
                        text_fragment=make_text_fragment(piece),
                        char_start=block_start + piece_pos,
                        char_end=block_start + piece_pos + len(piece),
                    )
                )
            continue
        if buffer and buffer_chars + 1 + len(text) > max_chars:
            flush()
        if not buffer:
            buffer_anchor = block_anchor
            buffer_start = block_start
        buffer.append(text)
        buffer_end = block_end
        buffer_chars += len(text) + (1 if len(buffer) > 1 else 0)
    flush()
    return passages


def build_page_document(
    parsed: ParsedPageLog, passages: Sequence[Passage]
) -> dict[str, Any]:
    md = parsed.metadata
    page_id = str(md.get("page_id") or (parsed.path.stem if parsed.path else "unknown"))
    url = md.get("url") or md.get("canonical_url") or md.get("source_url") or ""
    doc: dict[str, Any] = {
        "id": page_id,
        "url": url,
        "domain": md.get("domain") or "unknown",
        "title": md.get("title") or "Untitled page",
        "word_count": int(md.get("word_count") or 0),
        "char_count": int(md.get("char_count") or 0),
    }
    optional_fields = {
        "canonical_url": md.get("canonical_url"),
        "source_url": md.get("source_url"),
        "site_name": md.get("site_name"),
        "author": md.get("author"),
        "published_date": md.get("published_date"),
        "published_ts": md.get("published_ts"),
        "description": md.get("description"),
        "language": md.get("language"),
        "extractor": md.get("extractor"),
        "content_hash": md.get("content_hash"),
        "scraped_at": md.get("scraped_at"),
        "scraped_at_ts": md.get("scraped_at_ts"),
        "block_count": md.get("block_count") or len(parsed.blocks),
        "passage_count": len(passages),
    }
    for key, value in optional_fields.items():
        if value is not None and value != "":
            doc[key] = value
    return doc


def build_passage_documents(
    parsed: ParsedPageLog, passages: Sequence[Passage]
) -> list[dict[str, Any]]:
    md = parsed.metadata
    page_id = str(md.get("page_id") or (parsed.path.stem if parsed.path else "unknown"))
    base_url = (
        md.get("url")
        or md.get("canonical_url")
        or md.get("source_url")
        or ""
    )
    word_count = int(md.get("word_count") or 0)
    docs: list[dict[str, Any]] = []
    for passage in passages:
        if not passage.content:
            continue
        passage_url = base_url
        if passage.text_fragment:
            passage_url = f"{base_url}#{passage.text_fragment}"
        elif passage.anchor:
            passage_url = f"{base_url}#{quote(passage.anchor, safe='')}"
        doc: dict[str, Any] = {
            "id": f"{page_id}_{passage.index}",
            "page_id": page_id,
            "passage_index": passage.index,
            "content": passage.content,
            "url": base_url,
            "passage_url": passage_url,
            "domain": md.get("domain") or "unknown",
            "word_count": word_count,
        }
        optional_fields = {
            "heading": passage.heading,
            "anchor": passage.anchor,
            "text_fragment": passage.text_fragment,
            "char_start": passage.char_start,
            "char_end": passage.char_end,
            "title": md.get("title"),
            "canonical_url": md.get("canonical_url"),
            "site_name": md.get("site_name"),
            "author": md.get("author"),
            "published_ts": md.get("published_ts"),
            "language": md.get("language"),
            "extractor": md.get("extractor"),
        }
        for key, value in optional_fields.items():
            if value is not None and value != "":
                doc[key] = value
        docs.append(doc)
    return docs


# ---------------------------------------------------------------------------
# Typesense client + indexing
# ---------------------------------------------------------------------------


def _read_local_api_key() -> Optional[str]:
    try:
        value = LOCAL_TYPESENSE_API_KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def resolve_typesense_config(
    host: Optional[str] = None,
    port: Optional[int] = None,
    protocol: Optional[str] = None,
    api_key: Optional[str] = None,
) -> dict[str, Any]:
    resolved_key = (
        api_key
        or os.environ.get("TYPESENSE_API_KEY")
        or _read_local_api_key()
    )
    if not resolved_key:
        raise RuntimeError(
            "Typesense API key not found. Start the local server with "
            "./transcription_pipeline/typesense_local.sh start (it generates "
            "transcription_pipeline/.typesense/api-key), or set TYPESENSE_API_KEY "
            "or pass --api-key."
        )
    return {
        "host": host or os.environ.get("TYPESENSE_HOST") or DEFAULT_TYPESENSE_HOST,
        "port": int(port or os.environ.get("TYPESENSE_PORT") or DEFAULT_TYPESENSE_PORT),
        "protocol": (
            protocol or os.environ.get("TYPESENSE_PROTOCOL") or DEFAULT_TYPESENSE_PROTOCOL
        ),
        "api_key": resolved_key,
    }


def make_client(
    host: Optional[str] = None,
    port: Optional[int] = None,
    protocol: Optional[str] = None,
    api_key: Optional[str] = None,
    timeout_seconds: float = 5.0,
) -> Any:
    from typesense import Client

    config = resolve_typesense_config(host, port, protocol, api_key)
    return Client(
        {
            "api_key": config["api_key"],
            "nodes": [
                {
                    "host": config["host"],
                    "port": str(config["port"]),
                    "protocol": config["protocol"],
                }
            ],
            "connection_timeout_seconds": timeout_seconds,
        }
    )


def ensure_collections(client: Any, recreate: bool = False) -> None:
    existing = {collection["name"] for collection in client.collections.retrieve()}
    if recreate:
        for name in (WEBPAGES_COLLECTION, WEBPAGE_PASSAGES_COLLECTION):
            if name in existing:
                client.collections[name].delete()
                existing.discard(name)
    for schema in (WEBPAGES_SCHEMA, WEBPAGE_PASSAGES_SCHEMA):
        if schema["name"] not in existing:
            client.collections.create(schema)
            existing.add(schema["name"])


def _import_documents(
    client: Any, collection_name: str, docs: list[dict[str, Any]], batch_size: int = 200
) -> int:
    if not docs:
        return 0
    response = client.collections[collection_name].documents.import_(
        docs, {"action": "upsert"}, batch_size=batch_size
    )
    failures = [item for item in response if not item.get("success", False)]
    if failures:
        raise RuntimeError(
            f"{len(failures)} document(s) failed to import into {collection_name}: "
            f"{failures[:3]}"
        )
    return len(docs)


def index_parsed_page(
    client: Any,
    parsed: ParsedPageLog,
    replace: bool = True,
    batch_size: int = 200,
) -> dict[str, Any]:
    """Index (or re-index) one parsed webpage log."""
    started = time.perf_counter()

    build_started = time.perf_counter()
    passages = build_passages(parsed.blocks)
    page_doc = build_page_document(parsed, passages)
    passage_docs = build_passage_documents(parsed, passages)
    build_seconds = time.perf_counter() - build_started
    page_id = page_doc["id"]

    delete_seconds = 0.0
    if replace:
        delete_started = time.perf_counter()
        client.collections[WEBPAGE_PASSAGES_COLLECTION].documents.delete(
            {"filter_by": f"page_id:={page_id}"}
        )
        delete_seconds = time.perf_counter() - delete_started

    import_page_started = time.perf_counter()
    _import_documents(client, WEBPAGES_COLLECTION, [page_doc], batch_size=batch_size)
    import_page_seconds = time.perf_counter() - import_page_started

    import_passages_started = time.perf_counter()
    _import_documents(
        client, WEBPAGE_PASSAGES_COLLECTION, passage_docs, batch_size=batch_size
    )
    import_passages_seconds = time.perf_counter() - import_passages_started

    total_seconds = time.perf_counter() - started
    return {
        "page_id": page_id,
        "title": page_doc["title"],
        "url": page_doc["url"],
        "passages": len(passage_docs),
        "timings": {
            "build": build_seconds,
            "delete_passages": delete_seconds,
            "import_page": import_page_seconds,
            "import_passages": import_passages_seconds,
            "total": total_seconds,
        },
    }


def index_page_log(
    client: Any,
    log_path: str | Path,
    *,
    batch_size: int = 200,
) -> dict[str, Any]:
    started = time.perf_counter()
    read_started = time.perf_counter()
    raw_text = Path(log_path).read_text(encoding="utf-8", errors="replace")
    read_seconds = time.perf_counter() - read_started
    parse_started = time.perf_counter()
    parsed = parse_page_log_text(raw_text, Path(log_path))
    parse_seconds = time.perf_counter() - parse_started
    summary = index_parsed_page(client, parsed, replace=True, batch_size=batch_size)
    summary["file_timings"] = {
        "read": read_seconds,
        "parse": parse_seconds,
        "total": time.perf_counter() - started,
    }
    return summary


def index_log_files(
    client: Any,
    log_paths: Sequence[str | Path],
    recreate: bool = False,
    batch_size: int = 200,
    verbose: bool = True,
) -> dict[str, Any]:
    """Create collections (if needed) and upload all given webpage log files."""
    ensure_collections(client, recreate=recreate)
    files = collect_log_files(log_paths)
    started = time.perf_counter()
    total_passages = 0
    indexed_pages = 0
    warning_pages: list[str] = []
    timing_totals: dict[str, float] = {
        "read": 0.0,
        "parse": 0.0,
        "build": 0.0,
        "delete_passages": 0.0,
        "import_page": 0.0,
        "import_passages": 0.0,
        "total": 0.0,
    }

    for path in files:
        file_started = time.perf_counter()
        read_started = time.perf_counter()
        raw_text = path.read_text(encoding="utf-8", errors="replace")
        read_seconds = time.perf_counter() - read_started
        parse_started = time.perf_counter()
        parsed = parse_page_log_text(raw_text, path)
        parse_seconds = time.perf_counter() - parse_started

        summary = index_parsed_page(
            client, parsed, replace=True, batch_size=batch_size
        )
        file_total = time.perf_counter() - file_started
        timings = summary["timings"]
        timing_totals["read"] += read_seconds
        timing_totals["parse"] += parse_seconds
        timing_totals["build"] += timings["build"]
        timing_totals["delete_passages"] += timings["delete_passages"]
        timing_totals["import_page"] += timings["import_page"]
        timing_totals["import_passages"] += timings["import_passages"]
        timing_totals["total"] += file_total

        indexed_pages += 1
        total_passages += summary["passages"]
        if verbose:
            typesense_seconds = (
                timings["delete_passages"]
                + timings["import_page"]
                + timings["import_passages"]
            )
            print(
                f"  indexed {summary['page_id']}: {summary['passages']} passages "
                f"— {summary['title']}\n"
                f"    read log: {read_seconds * 1000:.2f}ms | "
                f"parse: {parse_seconds * 1000:.2f}ms | "
                f"build docs: {timings['build'] * 1000:.2f}ms | "
                f"typesense: {typesense_seconds * 1000:.1f}ms | "
                f"total {file_total * 1000:.1f}ms",
                flush=True,
            )
        if summary["passages"] == 0:
            warning_pages.append(summary["page_id"])

    elapsed = time.perf_counter() - started
    timing_totals["total"] = elapsed
    if verbose:
        print(
            "Latency: "
            f"read {timing_totals['read'] * 1000:.2f}ms | "
            f"parse {timing_totals['parse'] * 1000:.2f}ms | "
            f"build {timing_totals['build'] * 1000:.2f}ms | "
            f"typesense delete {timing_totals['delete_passages'] * 1000:.1f}ms | "
            f"import pages {timing_totals['import_page'] * 1000:.1f}ms | "
            f"import passages {timing_totals['import_passages'] * 1000:.1f}ms | "
            f"total {elapsed * 1000:.1f}ms",
            flush=True,
        )
    if verbose and warning_pages:
        print(
            "warning: no text passages found (metadata indexed only) for: "
            + ", ".join(warning_pages),
            file=sys.stderr,
        )
    return {
        "files": len(files),
        "pages": indexed_pages,
        "passages": total_passages,
        "seconds": elapsed,
        "timings": timing_totals,
        "pages_without_passages": warning_pages,
    }


def _escape_filter_value(value: str) -> str:
    return "`" + str(value).replace("`", "") + "`"


def search_webpages(
    client: Any,
    query: str,
    *,
    domain: Optional[str] = None,
    author: Optional[str] = None,
    site_name: Optional[str] = None,
    extractor: Optional[str] = None,
    language: Optional[str] = None,
    per_page: int = 20,
    page: int = 1,
    highlight: bool = True,
) -> dict[str, Any]:
    """Search webpage passages with optional metadata filters."""
    filters: list[str] = []
    if domain:
        filters.append(f"domain:={_escape_filter_value(domain)}")
    if author:
        filters.append(f"author:={_escape_filter_value(author)}")
    if site_name:
        filters.append(f"site_name:={_escape_filter_value(site_name)}")
    if extractor:
        filters.append(f"extractor:={_escape_filter_value(extractor)}")
    if language:
        filters.append(f"language:={_escape_filter_value(language)}")

    params: dict[str, Any] = {
        "q": query,
        "query_by": "content,heading",
        "query_by_weights": "3,1",
        "per_page": per_page,
        "page": page,
        "sort_by": "_text_match:desc,word_count:desc",
        "prefix": "true",
        "text_match_type": "max_score",
    }
    if highlight:
        params["highlight_full_fields"] = "content"
        params["highlight_start_tag"] = "<mark>"
        params["highlight_end_tag"] = "</mark>"
    if filters:
        params["filter_by"] = " && ".join(filters)
    return client.collections[WEBPAGE_PASSAGES_COLLECTION].documents.search(params)


def list_webpage_domains(client: Any, max_values: int = 250) -> list[str]:
    response = client.collections[WEBPAGES_COLLECTION].documents.search(
        {
            "q": "*",
            "facet_by": "domain",
            "max_facet_values": max_values,
            "per_page": 0,
        }
    )
    facet_counts = response.get("facet_counts") or []
    if not facet_counts:
        return []
    return [item["value"] for item in facet_counts[0].get("counts", [])]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python3 -m transcription_pipeline.webpages.search_index",
        description=(
            "Index webpage .log files into Typesense (webpages + webpage_passages "
            "collections). Creates collections if they do not exist."
        ),
    )
    parser.add_argument(
        "paths",
        nargs="*",
        default=[str(DEFAULT_LOGS_DIR)],
        help=f"Log files or directories to index (default: {DEFAULT_LOGS_DIR}).",
    )
    parser.add_argument(
        "--host",
        default=None,
        help=f"Typesense host (default: TYPESENSE_HOST or {DEFAULT_TYPESENSE_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"Typesense port (default: TYPESENSE_PORT or {DEFAULT_TYPESENSE_PORT}).",
    )
    parser.add_argument(
        "--protocol",
        default=None,
        help=f"Typesense protocol (default: TYPESENSE_PROTOCOL or {DEFAULT_TYPESENSE_PROTOCOL}).",
    )
    parser.add_argument(
        "--api-key",
        default=None,
        help=(
            "Typesense API key (default: TYPESENSE_API_KEY, or the key generated "
            f"by typesense_local.sh in {LOCAL_TYPESENSE_API_KEY_FILE})."
        ),
    )
    parser.add_argument(
        "--recreate",
        action="store_true",
        help="Drop and recreate both webpage collections before indexing.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=200,
        help="Documents per Typesense import batch (default: 200).",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    try:
        client = make_client(
            host=args.host,
            port=args.port,
            protocol=args.protocol,
            api_key=args.api_key,
        )
    except Exception as exc:
        print(f"error: could not create Typesense client: {exc}", file=sys.stderr)
        return 1

    config = resolve_typesense_config(args.host, args.port, args.protocol, args.api_key)
    print(
        f"Indexing webpages into Typesense at "
        f"{config['protocol']}://{config['host']}:{config['port']}",
        flush=True,
    )
    try:
        summary = index_log_files(
            client,
            args.paths,
            recreate=args.recreate,
            batch_size=args.batch_size,
        )
    except Exception as exc:
        print(f"error: indexing failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(
        f"Done: indexed {summary['pages']} page(s) / {summary['passages']} passage(s) "
        f"from {summary['files']} log file(s) in {summary['seconds']:.2f}s"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
