"""Parse book .log files and index them into Typesense.

Collections:

* ``books`` — one metadata document per book (title, author, publisher, ISBN,
  format, page count, word count, ...).
* ``book_passages`` — one passage document per ~1000-char chunk, with page
  number (PDF) or loc (EPUB), heading, offsets, and denormalized book metadata.

Run the batch indexer with::

    python3 -m transcription_pipeline.epub.search_index transcription_pipeline/epub/logs
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from .extractor import BookBlock, sanitize_text

DEFAULT_LOGS_DIR = Path(__file__).resolve().parent / "logs"
DEFAULT_TYPESENSE_HOST = "127.0.0.1"
DEFAULT_TYPESENSE_PORT = 8108
DEFAULT_TYPESENSE_PROTOCOL = "http"
TRANSCRIPTION_DIR = Path(__file__).resolve().parent.parent
LOCAL_TYPESENSE_DIR = TRANSCRIPTION_DIR / ".typesense"
LOCAL_TYPESENSE_API_KEY_FILE = LOCAL_TYPESENSE_DIR / "api-key"

BOOKS_COLLECTION = "books"
BOOK_PASSAGES_COLLECTION = "book_passages"
MAX_PASSAGE_CHARS = 1000

BOOKS_SCHEMA: dict[str, Any] = {
    "name": BOOKS_COLLECTION,
    "fields": [
        {"name": "title", "type": "string", "index": True},
        {"name": "author", "type": "string", "facet": True, "optional": True},
        {"name": "publisher", "type": "string", "facet": True, "optional": True},
        {"name": "published_date", "type": "string", "index": False, "optional": True},
        {"name": "published_ts", "type": "int64", "sort": True, "optional": True},
        {"name": "language", "type": "string", "facet": True, "optional": True},
        {"name": "isbn", "type": "string", "facet": True, "optional": True},
        {"name": "format", "type": "string", "facet": True},
        {"name": "description", "type": "string", "index": False, "optional": True},
        {"name": "subjects", "type": "string[]", "facet": True, "optional": True},
        {"name": "source_filename", "type": "string", "index": False},
        {"name": "source_path", "type": "string", "index": False, "optional": True},
        {"name": "file_hash", "type": "string", "index": False, "optional": True},
        {"name": "extractor", "type": "string", "facet": True, "optional": True},
        {"name": "word_count", "type": "int32", "sort": True},
        {"name": "char_count", "type": "int32", "sort": True},
        {"name": "block_count", "type": "int32", "optional": True},
        {"name": "passage_count", "type": "int32", "optional": True},
        {"name": "page_count", "type": "int32", "optional": True},
        {"name": "content_hash", "type": "string", "index": False, "optional": True},
        {"name": "scraped_at", "type": "string", "index": False, "optional": True},
        {"name": "scraped_at_ts", "type": "int64", "sort": True, "optional": True},
    ],
    "default_sorting_field": "word_count",
}

BOOK_PASSAGES_SCHEMA: dict[str, Any] = {
    "name": BOOK_PASSAGES_COLLECTION,
    "fields": [
        {"name": "book_id", "type": "string", "facet": True},
        {"name": "passage_index", "type": "int32"},
        {"name": "content", "type": "string", "index": True, "stem": True, "locale": "en"},
        {"name": "heading", "type": "string", "index": True, "optional": True},
        {"name": "location_type", "type": "string", "facet": True},
        {"name": "page_number", "type": "int32", "sort": True, "optional": True},
        {"name": "loc", "type": "int32", "sort": True, "optional": True},
        {"name": "char_start", "type": "int32", "optional": True},
        {"name": "char_end", "type": "int32", "optional": True},
        {"name": "title", "type": "string", "index": False, "optional": True},
        {"name": "author", "type": "string", "facet": True, "optional": True},
        {"name": "publisher", "type": "string", "facet": True, "optional": True},
        {"name": "published_date", "type": "string", "index": False, "optional": True},
        {"name": "published_ts", "type": "int64", "sort": True, "optional": True},
        {"name": "language", "type": "string", "facet": True, "optional": True},
        {"name": "isbn", "type": "string", "facet": True, "optional": True},
        {"name": "format", "type": "string", "facet": True},
        {"name": "extractor", "type": "string", "facet": True, "optional": True},
        {"name": "page_count", "type": "int32", "optional": True},
        {"name": "passage_count", "type": "int32", "optional": True},
        {"name": "word_count", "type": "int32", "sort": True},
    ],
    "default_sorting_field": "word_count",
}


@dataclass
class ParsedBookLog:
    path: Optional[Path] = None
    generated_at: Optional[str] = None
    metadata: dict[str, Any] = field(default_factory=dict)
    blocks: list[BookBlock] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)


@dataclass
class Passage:
    index: int
    heading: Optional[str]
    content: str
    location_type: str  # "page" | "loc"
    page_number: Optional[int] = None
    loc: Optional[int] = None
    char_start: int = 0
    char_end: int = 0


_METADATA_FIELD_RE = re.compile(r"^([a-z_]+):(?:\s?(.*))?$")
_TIMING_LINE_RE = re.compile(r"^([a-z0-9_]+)_seconds:\s*([0-9]+(?:\.[0-9]+)?)$")
_PAGE_COMMENT_RE = re.compile(r"^<!--\s*page:\s*(\d+)\s*-->$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_LIST_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+(.*)$")
_QUOTE_RE = re.compile(r"^>\s?(.*)$")
_HR_RE = re.compile(r"^[-*_]{3,}$")
_ANCHOR_COMMENT_RE = re.compile(r"^<!--\s*(?!page:).*?-->$")
_MIN_TEXT_CHARS = 10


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


def _parse_json_list(value: Optional[str]) -> list[str]:
    value = _none_if_unknown(value)
    if value is None:
        return []
    try:
        parsed = json.loads(value)
    except ValueError:
        return [value]
    if isinstance(parsed, list):
        return [str(item) for item in parsed if item is not None and str(item) != ""]
    return [str(parsed)]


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


def _append_block(
    blocks: list[BookBlock],
    kind: str,
    text: str,
    *,
    level: int = 0,
    page_number: Optional[int] = None,
) -> None:
    if kind == "heading":
        cleaned = sanitize_text(text)
        level = max(1, min(6, level))
        min_chars = 2
    elif kind == "code":
        cleaned = sanitize_text(text, preserve_newlines=True)
        min_chars = 1
        level = 0
    else:
        cleaned = sanitize_text(text)
        level = 0
        min_chars = _MIN_TEXT_CHARS
    if not cleaned or len(cleaned) < min_chars:
        return
    blocks.append(
        BookBlock(
            kind=kind,
            text=cleaned,
            level=level,
            page_number=page_number,
        )
    )


def _blocks_from_markdown(content_text: str) -> list[BookBlock]:
    blocks: list[BookBlock] = []
    paragraph_lines: list[str] = []
    code_lines: list[str] = []
    in_code = False
    current_page: Optional[int] = None

    def flush_paragraph() -> None:
        nonlocal paragraph_lines
        if paragraph_lines:
            raw = " ".join(paragraph_lines)
            _append_block(blocks, "paragraph", raw, page_number=current_page)
            paragraph_lines = []
    # Note: current_page captured at flush time; page markers flush paragraphs
    # before changing current_page, so this stays correct.

    for line in content_text.splitlines():
        stripped = line.strip()
        page_match = _PAGE_COMMENT_RE.match(stripped)
        if page_match:
            flush_paragraph()
            current_page = int(page_match.group(1))
            continue
        if _ANCHOR_COMMENT_RE.match(stripped):
            continue
        if stripped.startswith("```"):
            if in_code:
                _append_block(
                    blocks,
                    "code",
                    "\n".join(code_lines),
                    page_number=current_page,
                )
                code_lines = []
                in_code = False
            else:
                flush_paragraph()
                in_code = True
            continue
        if in_code:
            code_lines.append(line.rstrip())
            continue
        if not stripped:
            flush_paragraph()
            continue
        heading_match = _HEADING_RE.match(stripped)
        if heading_match:
            flush_paragraph()
            _append_block(
                blocks,
                "heading",
                heading_match.group(2),
                level=len(heading_match.group(1)),
                page_number=current_page,
            )
            continue
        if _HR_RE.fullmatch(stripped):
            flush_paragraph()
            continue
        list_match = _LIST_RE.match(stripped)
        if list_match:
            flush_paragraph()
            _append_block(
                blocks,
                "list_item",
                list_match.group(1),
                page_number=current_page,
            )
            continue
        quote_match = _QUOTE_RE.match(stripped)
        if quote_match:
            flush_paragraph()
            _append_block(
                blocks,
                "quote",
                quote_match.group(1),
                page_number=current_page,
            )
            continue
        paragraph_lines.append(stripped)

    flush_paragraph()
    if in_code and code_lines:
        _append_block(blocks, "code", "\n".join(code_lines), page_number=current_page)
    return blocks


def parse_book_log_text(text: str, path: Optional[Path] = None) -> ParsedBookLog:
    parsed = ParsedBookLog(path=path)
    lines = text.splitlines()
    section = "header"
    metadata_raw: dict[str, str] = {}
    content_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if stripped == "[BOOK METADATA]":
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
    parsed.blocks = (
        []
        if not content_text or content_text == "(none)"
        else _blocks_from_markdown(content_text)
    )

    scraped_at = _none_if_unknown(metadata_raw.get("scraped_at")) or parsed.generated_at
    parsed.metadata = {
        "book_id": _none_if_unknown(metadata_raw.get("book_id"))
        or (path.stem if path is not None else None),
        "source_path": _none_if_unknown(metadata_raw.get("source_path")),
        "source_filename": _none_if_unknown(metadata_raw.get("source_filename")),
        "file_hash": _none_if_unknown(metadata_raw.get("file_hash")),
        "format": _none_if_unknown(metadata_raw.get("format")),
        "title": _none_if_unknown(metadata_raw.get("title")),
        "author": _none_if_unknown(metadata_raw.get("author")),
        "publisher": _none_if_unknown(metadata_raw.get("publisher")),
        "published_date": _none_if_unknown(metadata_raw.get("published_date")),
        "published_ts": _parse_int(metadata_raw.get("published_ts")),
        "language": _none_if_unknown(metadata_raw.get("language")),
        "isbn": _none_if_unknown(metadata_raw.get("isbn")),
        "description": _none_if_unknown(metadata_raw.get("description")),
        "subjects": _parse_json_list(metadata_raw.get("subjects")),
        "page_count": _parse_int(metadata_raw.get("page_count")),
        "extractor": _none_if_unknown(metadata_raw.get("extractor")),
        "word_count": _parse_int(metadata_raw.get("word_count")),
        "char_count": _parse_int(metadata_raw.get("char_count")),
        "block_count": _parse_int(metadata_raw.get("block_count")),
        "content_hash": _none_if_unknown(metadata_raw.get("content_hash")),
        "scraped_at": scraped_at,
        "scraped_at_ts": _parse_iso_timestamp(scraped_at),
    }
    return parsed


def parse_book_log_file(path: str | Path) -> ParsedBookLog:
    log_path = Path(path)
    return parse_book_log_text(log_path.read_text(encoding="utf-8", errors="replace"), log_path)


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


def build_passages(
    blocks: Sequence[BookBlock],
    book_format: str,
    max_chars: int = MAX_PASSAGE_CHARS,
) -> list[Passage]:
    """Group blocks into ~max_chars passages with page (PDF) or loc (EPUB)."""
    passages: list[Passage] = []
    current_heading: Optional[str] = None
    current_page: Optional[int] = None
    buffer: list[str] = []
    buffer_chars = 0
    buffer_start = 0
    buffer_end = 0
    buffer_page: Optional[int] = None

    block_offsets: list[tuple[int, int]] = []
    cursor = 0
    for block in blocks:
        start = cursor
        end = start + len(block.text)
        block_offsets.append((start, end))
        cursor = end + 1

    is_pdf = book_format == "pdf"

    def make_passage(text: str, start_offset: int, end_offset: int, page: Optional[int]) -> Passage:
        if is_pdf:
            return Passage(
                index=len(passages),
                heading=current_heading,
                content=text,
                location_type="page",
                page_number=page,
                loc=None,
                char_start=start_offset,
                char_end=end_offset,
            )
        return Passage(
            index=len(passages),
            heading=current_heading,
            content=text,
            location_type="loc",
            page_number=None,
            loc=start_offset + 1,  # 1-based character offset location
            char_start=start_offset,
            char_end=end_offset,
        )

    def flush() -> None:
        nonlocal buffer, buffer_chars, buffer_start, buffer_end, buffer_page
        if buffer:
            text = " ".join(part for part in buffer if part).strip()
            if text:
                passages.append(make_passage(text, buffer_start, buffer_end, buffer_page))
        buffer = []
        buffer_chars = 0
        buffer_start = 0
        buffer_end = 0
        buffer_page = None

    for block_index, block in enumerate(blocks):
        block_start, block_end = block_offsets[block_index]
        if is_pdf and block.page_number is not None and block.page_number != current_page:
            flush()
            current_page = block.page_number
        if block.kind == "heading":
            flush()
            heading_text = sanitize_text(block.text)
            if heading_text:
                current_heading = heading_text
            continue
        text = sanitize_text(block.text)
        if not text:
            continue
        page_for_block = block.page_number if is_pdf else None
        if len(text) > max_chars:
            flush()
            search_cursor = 0
            for piece in _split_text(text, max_chars):
                piece_pos = text.find(piece, search_cursor)
                if piece_pos < 0:
                    piece_pos = search_cursor
                search_cursor = piece_pos + len(piece)
                passages.append(
                    make_passage(
                        piece,
                        block_start + piece_pos,
                        block_start + piece_pos + len(piece),
                        page_for_block,
                    )
                )
            continue
        if buffer and (
            buffer_chars + 1 + len(text) > max_chars
            or (is_pdf and page_for_block != buffer_page)
        ):
            flush()
        if not buffer:
            buffer_start = block_start
            buffer_page = page_for_block
        buffer.append(text)
        buffer_end = block_end
        buffer_chars += len(text) + (1 if len(buffer) > 1 else 0)
    flush()
    return passages


def build_book_document(
    parsed: ParsedBookLog, passages: Sequence[Passage]
) -> dict[str, Any]:
    md = parsed.metadata
    book_id = str(md.get("book_id") or (parsed.path.stem if parsed.path else "unknown"))
    doc: dict[str, Any] = {
        "id": book_id,
        "title": md.get("title") or "Untitled book",
        "format": md.get("format") or "unknown",
        "source_filename": md.get("source_filename") or "unknown",
        "word_count": int(md.get("word_count") or 0),
        "char_count": int(md.get("char_count") or 0),
    }
    optional_fields = {
        "author": md.get("author"),
        "publisher": md.get("publisher"),
        "published_date": md.get("published_date"),
        "published_ts": md.get("published_ts"),
        "language": md.get("language"),
        "isbn": md.get("isbn"),
        "description": md.get("description"),
        "subjects": md.get("subjects") or None,
        "source_path": md.get("source_path"),
        "file_hash": md.get("file_hash"),
        "extractor": md.get("extractor"),
        "block_count": md.get("block_count") or len(parsed.blocks),
        "passage_count": len(passages),
        "page_count": md.get("page_count"),
        "content_hash": md.get("content_hash"),
        "scraped_at": md.get("scraped_at"),
        "scraped_at_ts": md.get("scraped_at_ts"),
    }
    for key, value in optional_fields.items():
        if value is not None and value != "":
            doc[key] = value
    return doc


def build_passage_documents(
    parsed: ParsedBookLog, passages: Sequence[Passage]
) -> list[dict[str, Any]]:
    md = parsed.metadata
    book_id = str(md.get("book_id") or (parsed.path.stem if parsed.path else "unknown"))
    word_count = int(md.get("word_count") or 0)
    book_format = md.get("format") or "unknown"
    docs: list[dict[str, Any]] = []
    passage_count = sum(1 for passage in passages if passage.content)
    for passage in passages:
        if not passage.content:
            continue
        doc: dict[str, Any] = {
            "id": f"{book_id}_{passage.index}",
            "book_id": book_id,
            "passage_index": passage.index,
            "content": passage.content,
            "location_type": passage.location_type,
            "format": book_format,
            "word_count": word_count,
        }
        optional_fields = {
            "heading": passage.heading,
            "page_number": passage.page_number,
            "loc": passage.loc,
            "char_start": passage.char_start,
            "char_end": passage.char_end,
            "title": md.get("title"),
            "author": md.get("author"),
            "publisher": md.get("publisher"),
            "published_date": md.get("published_date"),
            "published_ts": md.get("published_ts"),
            "language": md.get("language"),
            "isbn": md.get("isbn"),
            "extractor": md.get("extractor"),
            "page_count": md.get("page_count"),
            "passage_count": passage_count,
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
        for name in (BOOKS_COLLECTION, BOOK_PASSAGES_COLLECTION):
            if name in existing:
                client.collections[name].delete()
                existing.discard(name)
    for schema in (BOOKS_SCHEMA, BOOK_PASSAGES_SCHEMA):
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


def index_parsed_book(
    client: Any,
    parsed: ParsedBookLog,
    replace: bool = True,
    batch_size: int = 200,
) -> dict[str, Any]:
    started = time.perf_counter()

    build_started = time.perf_counter()
    book_format = str(parsed.metadata.get("format") or "epub")
    passages = build_passages(parsed.blocks, book_format)
    book_doc = build_book_document(parsed, passages)
    passage_docs = build_passage_documents(parsed, passages)
    build_seconds = time.perf_counter() - build_started
    book_id = book_doc["id"]

    delete_seconds = 0.0
    if replace:
        delete_started = time.perf_counter()
        client.collections[BOOK_PASSAGES_COLLECTION].documents.delete(
            {"filter_by": f"book_id:={book_id}"}
        )
        delete_seconds = time.perf_counter() - delete_started

    import_book_started = time.perf_counter()
    _import_documents(client, BOOKS_COLLECTION, [book_doc], batch_size=batch_size)
    import_book_seconds = time.perf_counter() - import_book_started

    import_passages_started = time.perf_counter()
    _import_documents(
        client, BOOK_PASSAGES_COLLECTION, passage_docs, batch_size=batch_size
    )
    import_passages_seconds = time.perf_counter() - import_passages_started

    return {
        "book_id": book_id,
        "title": book_doc["title"],
        "format": book_doc["format"],
        "passages": len(passage_docs),
        "timings": {
            "build": build_seconds,
            "delete_passages": delete_seconds,
            "import_book": import_book_seconds,
            "import_passages": import_passages_seconds,
            "total": time.perf_counter() - started,
        },
    }


def index_book_log(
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
    parsed = parse_book_log_text(raw_text, Path(log_path))
    parse_seconds = time.perf_counter() - parse_started
    summary = index_parsed_book(client, parsed, replace=True, batch_size=batch_size)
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
    ensure_collections(client, recreate=recreate)
    files = collect_log_files(log_paths)
    started = time.perf_counter()
    total_passages = 0
    indexed_books = 0
    warning_books: list[str] = []
    timing_totals: dict[str, float] = {
        "read": 0.0,
        "parse": 0.0,
        "build": 0.0,
        "delete_passages": 0.0,
        "import_book": 0.0,
        "import_passages": 0.0,
        "total": 0.0,
    }

    for path in files:
        file_started = time.perf_counter()
        read_started = time.perf_counter()
        raw_text = path.read_text(encoding="utf-8", errors="replace")
        read_seconds = time.perf_counter() - read_started
        parse_started = time.perf_counter()
        parsed = parse_book_log_text(raw_text, path)
        parse_seconds = time.perf_counter() - parse_started
        summary = index_parsed_book(client, parsed, replace=True, batch_size=batch_size)
        file_total = time.perf_counter() - file_started
        timings = summary["timings"]
        timing_totals["read"] += read_seconds
        timing_totals["parse"] += parse_seconds
        timing_totals["build"] += timings["build"]
        timing_totals["delete_passages"] += timings["delete_passages"]
        timing_totals["import_book"] += timings["import_book"]
        timing_totals["import_passages"] += timings["import_passages"]
        timing_totals["total"] += file_total
        indexed_books += 1
        total_passages += summary["passages"]
        if verbose:
            typesense_seconds = (
                timings["delete_passages"]
                + timings["import_book"]
                + timings["import_passages"]
            )
            print(
                f"  indexed {summary['book_id']} ({summary['format']}): "
                f"{summary['passages']} passages — {summary['title']}\n"
                f"    read log: {read_seconds * 1000:.2f}ms | "
                f"parse: {parse_seconds * 1000:.2f}ms | "
                f"build docs: {timings['build'] * 1000:.2f}ms | "
                f"typesense: {typesense_seconds * 1000:.1f}ms | "
                f"total {file_total * 1000:.1f}ms",
                flush=True,
            )
        if summary["passages"] == 0:
            warning_books.append(summary["book_id"])

    elapsed = time.perf_counter() - started
    timing_totals["total"] = elapsed
    if verbose:
        print(
            "Latency: "
            f"read {timing_totals['read'] * 1000:.2f}ms | "
            f"parse {timing_totals['parse'] * 1000:.2f}ms | "
            f"build {timing_totals['build'] * 1000:.2f}ms | "
            f"typesense delete {timing_totals['delete_passages'] * 1000:.1f}ms | "
            f"import books {timing_totals['import_book'] * 1000:.1f}ms | "
            f"import passages {timing_totals['import_passages'] * 1000:.1f}ms | "
            f"total {elapsed * 1000:.1f}ms",
            flush=True,
        )
    if verbose and warning_books:
        print(
            "warning: no text passages found (metadata indexed only) for: "
            + ", ".join(warning_books),
            file=sys.stderr,
        )
    return {
        "files": len(files),
        "books": indexed_books,
        "passages": total_passages,
        "seconds": elapsed,
        "timings": timing_totals,
        "books_without_passages": warning_books,
    }


def _escape_filter_value(value: str) -> str:
    return "`" + str(value).replace("`", "") + "`"


def search_books(
    client: Any,
    query: str,
    *,
    author: Optional[str] = None,
    publisher: Optional[str] = None,
    format: Optional[str] = None,
    language: Optional[str] = None,
    isbn: Optional[str] = None,
    book_id: Optional[str] = None,
    sort_by: str = "relevance",
    per_page: int = 20,
    page: int = 1,
    highlight: bool = True,
) -> dict[str, Any]:
    """Search book passages with optional metadata filters."""
    filters: list[str] = []
    if author:
        filters.append(f"author:={_escape_filter_value(author)}")
    if publisher:
        filters.append(f"publisher:={_escape_filter_value(publisher)}")
    if format:
        filters.append(f"format:={_escape_filter_value(format)}")
    if language:
        filters.append(f"language:={_escape_filter_value(language)}")
    if isbn:
        filters.append(f"isbn:={_escape_filter_value(isbn)}")
    if book_id:
        filters.append(f"book_id:={_escape_filter_value(book_id)}")

    params: dict[str, Any] = {
        "q": query,
        "query_by": "content,heading",
        "query_by_weights": "3,1",
        "per_page": per_page,
        "page": page,
        "sort_by": (
            "passage_index:asc"
            if sort_by == "passage_index"
            else "_text_match:desc,word_count:desc"
        ),
        "prefix": "true",
        "text_match_type": "max_score",
    }
    if highlight:
        params["highlight_full_fields"] = "content"
        params["highlight_start_tag"] = "<mark>"
        params["highlight_end_tag"] = "</mark>"
    if filters:
        params["filter_by"] = " && ".join(filters)
    return client.collections[BOOK_PASSAGES_COLLECTION].documents.search(params)


def list_book_formats(client: Any, max_values: int = 50) -> list[str]:
    response = client.collections[BOOKS_COLLECTION].documents.search(
        {"q": "*", "facet_by": "format", "max_facet_values": max_values, "per_page": 0}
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
        prog="python3 -m transcription_pipeline.epub.search_index",
        description=(
            "Index book .log files into Typesense (books + book_passages "
            "collections). Creates collections if they do not exist."
        ),
    )
    parser.add_argument(
        "paths",
        nargs="*",
        default=[str(DEFAULT_LOGS_DIR)],
        help=f"Log files or directories to index (default: {DEFAULT_LOGS_DIR}).",
    )
    parser.add_argument("--host", default=None, help="Typesense host")
    parser.add_argument("--port", type=int, default=None, help="Typesense port")
    parser.add_argument("--protocol", default=None, help="Typesense protocol")
    parser.add_argument("--api-key", default=None, help="Typesense API key")
    parser.add_argument(
        "--recreate",
        action="store_true",
        help="Drop and recreate both book collections before indexing.",
    )
    parser.add_argument("--batch-size", type=int, default=200, help="Import batch size")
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
        f"Indexing books into Typesense at "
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
        f"Done: indexed {summary['books']} book(s) / {summary['passages']} passage(s) "
        f"from {summary['files']} log file(s) in {summary['seconds']:.2f}s"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
