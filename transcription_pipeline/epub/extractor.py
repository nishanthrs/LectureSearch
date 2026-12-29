"""Extract metadata and text blocks from EPUB and PDF books."""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Optional

from bs4 import BeautifulSoup

try:
    from ebooklib import ITEM_DOCUMENT, epub as ebooklib_epub
except ImportError:  # pragma: no cover - dependency in requirements.txt
    ebooklib_epub = None
    ITEM_DOCUMENT = None

try:
    import pymupdf
except ImportError:  # pragma: no cover - dependency in requirements.txt
    pymupdf = None


class BookExtractionError(RuntimeError):
    """Raised when an EPUB/PDF cannot be parsed or has no readable text."""


@dataclass
class BookBlock:
    kind: str  # heading | paragraph | list_item | quote | code
    text: str
    level: int = 0
    page_number: Optional[int] = None


@dataclass
class ScrapedBook:
    book_id: str
    source_path: str
    source_filename: str
    file_hash: str
    format: str  # "epub" | "pdf"
    title: str
    author: Optional[str]
    publisher: Optional[str]
    published_date: Optional[str]
    published_ts: Optional[int]
    language: Optional[str]
    isbn: Optional[str]
    description: Optional[str]
    subjects: list[str]
    page_count: Optional[int]
    extractor: str
    blocks: list[BookBlock]
    word_count: int
    char_count: int
    content_hash: str
    scraped_at: str
    timings: dict[str, float] = field(default_factory=dict)


_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_BLOCK_TAGS = ["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "blockquote", "pre", "table", "figcaption"]
_NESTED_SKIP_PARENTS = {"li", "blockquote", "p", "table"}
_SKIP_TAGS = [
    "script",
    "style",
    "noscript",
    "template",
    "svg",
    "canvas",
    "iframe",
    "video",
    "audio",
    "img",
    "picture",
    "source",
    "track",
    "object",
    "embed",
    "form",
    "button",
    "select",
    "textarea",
    "input",
    "nav",
    "footer",
    "aside",
]
_ISBN_RE = re.compile(r"(97[89][0-9\- ]{10,17}|[0-9][0-9\- ]{8,12}[0-9Xx])")
_MIN_TEXT_CHARS = 10


def sanitize_text(value: Optional[str], *, preserve_newlines: bool = False) -> str:
    if value is None:
        return ""
    text = _ZERO_WIDTH_RE.sub("", str(value)).replace("\x00", "")
    text = _CONTROL_CHARS_RE.sub("", text)
    if preserve_newlines:
        lines = [" ".join(line.split()) for line in text.splitlines()]
        return "\n".join(line for line in lines if line).strip()
    return " ".join(text.split()).strip()


def _clean_title(value: Optional[str]) -> Optional[str]:
    title = sanitize_text(value)
    if not title:
        return None
    title = re.sub(r"\s*\(\s*for\s*\)\s*$", "", title, flags=re.I).strip()
    return title or None


def _clean_isbn(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    raw = sanitize_text(value)
    for match in _ISBN_RE.finditer(raw):
        candidate = re.sub(r"[^0-9Xx]", "", match.group(1)).upper()
        if len(candidate) in (10, 13):
            return candidate
    digits = re.sub(r"[^0-9Xx]", "", raw).upper()
    if len(digits) in (10, 13):
        return digits
    return None


def _parse_date(value: Optional[str]) -> tuple[Optional[str], Optional[int]]:
    if not value:
        return None, None
    text = sanitize_text(value)
    if not text:
        return None, None
    if text.upper().startswith("D:"):
        # PDF date: D:YYYYMMDDHHmmSS...
        date_part = re.sub(r"[^0-9]", "", text[2:])
        if len(date_part) >= 8:
            iso = f"{date_part[:4]}-{date_part[4:6]}-{date_part[6:8]}"
            try:
                dt = datetime.strptime(iso, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                return iso, int(dt.timestamp())
            except ValueError:
                pass
    parsed_dt: Optional[datetime] = None
    try:
        parsed_dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed_dt = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            parsed_dt = None
    if parsed_dt is None:
        return text, None
    if parsed_dt.tzinfo is None:
        parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
    return text, int(parsed_dt.timestamp())


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def book_identity(path: str | Path) -> tuple[Path, str, str]:
    """Return (path, file_hash, book_id) for a book file."""
    book_path = Path(path).expanduser()
    if not book_path.is_file():
        raise BookExtractionError(f"Book file not found: {path}")
    file_hash = _file_sha256(book_path)
    return book_path, file_hash, file_hash[:16]


def _append_block(
    blocks: list[BookBlock],
    kind: str,
    text: str,
    *,
    level: int = 0,
    page_number: Optional[int] = None,
    min_chars: int = _MIN_TEXT_CHARS,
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
    if not cleaned or len(cleaned) < min_chars:
        return
    if (
        blocks
        and blocks[-1].kind == kind
        and blocks[-1].text == cleaned
        and blocks[-1].page_number == page_number
    ):
        return
    blocks.append(
        BookBlock(
            kind=kind,
            text=cleaned,
            level=level,
            page_number=page_number,
        )
    )


def _table_text(table: Any) -> str:
    rows: list[str] = []
    for row in table.find_all("tr"):
        cells = [
            sanitize_text(cell.get_text(" ", strip=True))
            for cell in row.find_all(["th", "td"])
        ]
        cells = [cell for cell in cells if cell]
        if cells:
            rows.append(" | ".join(cells))
    return " | ".join(rows)


def _blocks_from_html(container: Any) -> list[BookBlock]:
    for tag in container.find_all(_SKIP_TAGS):
        tag.decompose()
    blocks: list[BookBlock] = []
    for element in container.find_all(_BLOCK_TAGS):
        if element.name is None:
            continue
        if element.name == "table" and element.find_parent("table") is not None:
            continue
        if element.name != "table" and element.find_parent(_BLOCK_TAGS) is not None:
            parent = element.find_parent(_BLOCK_TAGS)
            if parent is not None and parent.name in _NESTED_SKIP_PARENTS:
                continue
        if element.name in _HEADING_TAGS:
            _append_block(
                blocks,
                "heading",
                element.get_text(" ", strip=True),
                level=int(element.name[1]),
            )
        elif element.name in ("p", "figcaption"):
            _append_block(blocks, "paragraph", element.get_text(" ", strip=True))
        elif element.name == "li":
            _append_block(blocks, "list_item", element.get_text(" ", strip=True))
        elif element.name == "blockquote":
            _append_block(blocks, "quote", element.get_text(" ", strip=True))
        elif element.name == "pre":
            _append_block(blocks, "code", element.get_text("", strip=False))
        elif element.name == "table":
            _append_block(blocks, "paragraph", _table_text(element), min_chars=5)
    if not blocks:
        raw_text = sanitize_text(container.get_text("\n", strip=True), preserve_newlines=True)
        for line in raw_text.splitlines():
            _append_block(blocks, "paragraph", line)
    return blocks


def _finalize_book(
    *,
    path: Path,
    file_hash: str,
    book_id: str,
    book_format: str,
    title: str,
    author: Optional[str],
    publisher: Optional[str],
    published_date: Optional[str],
    published_ts: Optional[int],
    language: Optional[str],
    isbn: Optional[str],
    description: Optional[str],
    subjects: list[str],
    page_count: Optional[int],
    extractor: str,
    blocks: list[BookBlock],
    timings: dict[str, float],
    total_started: float,
) -> ScrapedBook:
    if not blocks:
        raise BookExtractionError(f"No readable text extracted from {path}")
    combined_text = "\n".join(block.text for block in blocks)
    word_count = len(re.findall(r"\b[\w'-]+\b", combined_text))
    char_count = len(combined_text)
    content_hash = hashlib.sha256(combined_text.encode("utf-8")).hexdigest()[:16]
    scraped_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    timings = dict(timings)
    timings["total"] = time.perf_counter() - total_started
    return ScrapedBook(
        book_id=book_id,
        source_path=str(path.resolve()),
        source_filename=path.name,
        file_hash=file_hash,
        format=book_format,
        title=title,
        author=author,
        publisher=publisher,
        published_date=published_date,
        published_ts=published_ts,
        language=language,
        isbn=isbn,
        description=description,
        subjects=subjects,
        page_count=page_count,
        extractor=extractor,
        blocks=blocks,
        word_count=word_count,
        char_count=char_count,
        content_hash=content_hash,
        scraped_at=scraped_at,
        timings=timings,
    )


def _epub_metadata_values(book: Any, field: str) -> list[tuple[str, dict[str, Any]]]:
    try:
        values = book.get_metadata("DC", field) or []
    except Exception:
        return []
    result: list[tuple[str, dict[str, Any]]] = []
    for entry in values:
        if not isinstance(entry, (tuple, list)) or not entry:
            continue
        value = entry[0]
        attrs = entry[1] if len(entry) > 1 and isinstance(entry[1], dict) else {}
        cleaned = sanitize_text(str(value)) if value is not None else ""
        if cleaned:
            result.append((cleaned, attrs))
    return result


def _extract_epub(path: Path, file_hash: str, book_id: str, total_started: float) -> ScrapedBook:
    if ebooklib_epub is None:
        raise BookExtractionError("ebooklib is not installed")
    extract_started = time.perf_counter()
    try:
        book = ebooklib_epub.read_epub(str(path))
    except Exception as exc:
        raise BookExtractionError(f"Could not read EPUB {path}: {exc}") from exc
    timings: dict[str, float] = {}

    title_values = _epub_metadata_values(book, "title")
    title = _clean_title(title_values[0][0] if title_values else None) or _clean_title(path.stem) or "Untitled book"

    creators = []
    for value, _attrs in _epub_metadata_values(book, "creator"):
        if value not in creators:
            creators.append(value)
    author = ", ".join(creators) if creators else None
    if author:
        author = re.sub(r"^(?:by\s*[:\-]?\s+)", "", author, flags=re.I).strip() or None

    publisher_values = _epub_metadata_values(book, "publisher")
    publisher = publisher_values[0][0] if publisher_values else None
    if publisher:
        publisher = re.sub(r"\s*,?\s*LLC\.?$", "", publisher).strip() or publisher

    language_values = _epub_metadata_values(book, "language")
    language = None
    if language_values:
        language = sanitize_text(language_values[0][0]).split("-")[0].lower() or None

    identifier_values = _epub_metadata_values(book, "identifier")
    isbn = None
    for value, _attrs in identifier_values:
        isbn = _clean_isbn(value)
        if isbn:
            break
    if not isbn:
        isbn = _clean_isbn(path.name)

    description_values = _epub_metadata_values(book, "description")
    description = None
    if description_values:
        description = sanitize_text(
            BeautifulSoup(description_values[0][0], "html.parser").get_text(" ", strip=True)
        ) or None

    subjects: list[str] = []
    for value, _attrs in _epub_metadata_values(book, "subject"):
        if value not in subjects:
            subjects.append(value)

    published_date = None
    published_ts = None
    date_values = _epub_metadata_values(book, "date")
    ordered_dates = sorted(
        date_values,
        key=lambda item: 0
        if "publication" in " ".join(str(v) for v in item[1].values()).lower()
        else 1,
    )
    for value, _attrs in ordered_dates:
        parsed_date, parsed_ts = _parse_date(value)
        if parsed_ts is not None or parsed_date:
            published_date, published_ts = parsed_date, parsed_ts
            if parsed_ts is not None:
                break

    items_by_id = {item.get_id(): item for item in book.get_items()}
    ordered_items: list[Any] = []
    seen_ids: set[str] = set()
    for entry in book.spine or []:
        idref = entry[0] if isinstance(entry, (tuple, list)) else entry
        item = items_by_id.get(idref)
        if item is None or item.get_id() in seen_ids:
            continue
        if ITEM_DOCUMENT is not None and item.get_type() != ITEM_DOCUMENT:
            continue
        seen_ids.add(item.get_id())
        ordered_items.append(item)
    if not ordered_items:
        ordered_items = [
            item
            for item in book.get_items_of_type(ITEM_DOCUMENT)
            if item.get_id() not in seen_ids
        ]

    blocks: list[BookBlock] = []
    skip_ids = {"nav", "toc", "contents"}
    for item in ordered_items:
        item_id = str(item.get_id() or "").lower()
        item_name = Path(str(item.get_name() or "")).stem.lower()
        if item_id in skip_ids or item_name in skip_ids or "nav" == item_name:
            continue
        try:
            content = item.get_content()
        except Exception:
            continue
        if not content:
            continue
        try:
            soup = BeautifulSoup(content, "html.parser")
        except Exception:
            continue
        # Drop TOC <nav> blocks but keep article text.
        for tag in soup.find_all("nav"):
            tag.decompose()
        blocks.extend(_blocks_from_html(soup))

    timings["extract"] = time.perf_counter() - extract_started
    page_count = None
    return _finalize_book(
        path=path,
        file_hash=file_hash,
        book_id=book_id,
        book_format="epub",
        title=title,
        author=author,
        publisher=publisher,
        published_date=published_date,
        published_ts=published_ts,
        language=language,
        isbn=isbn,
        description=description,
        subjects=subjects,
        page_count=page_count,
        extractor="EpubExtractor",
        blocks=blocks,
        timings=timings,
        total_started=total_started,
    )


def _extract_pdf(path: Path, file_hash: str, book_id: str, total_started: float) -> ScrapedBook:
    if pymupdf is None:
        raise BookExtractionError("pymupdf is not installed")
    extract_started = time.perf_counter()
    try:
        doc = pymupdf.open(str(path))
    except Exception as exc:
        raise BookExtractionError(f"Could not open PDF {path}: {exc}") from exc
    try:
        if getattr(doc, "needs_pass", False):
            raise BookExtractionError(f"PDF is encrypted/password-protected: {path}")
        page_count = int(doc.page_count)
        metadata = doc.metadata or {}
        blocks: list[BookBlock] = []
        for page_index in range(page_count):
            try:
                page = doc.load_page(page_index)
                try:
                    raw_blocks = page.get_text("blocks", sort=True)
                except TypeError:
                    raw_blocks = page.get_text("blocks")
            except Exception:
                continue
            for block in raw_blocks:
                if len(block) < 7 or block[6] != 0:
                    continue
                text = sanitize_text(str(block[4]))
                if text:
                    _append_block(blocks, "paragraph", text, page_number=page_index + 1)
    finally:
        doc.close()

    title = _clean_title(str(metadata.get("title") or "")) or _clean_title(path.stem) or "Untitled book"
    author = sanitize_text(str(metadata.get("author") or "")) or None
    if author:
        author = re.sub(r"^(?:by\s*[:\-]?\s+)", "", author, flags=re.I).strip() or None
    publisher = None
    description_raw = metadata.get("subject") or metadata.get("keywords")
    description = sanitize_text(str(description_raw)) if description_raw else None
    subjects: list[str] = []
    keywords = metadata.get("keywords")
    if keywords:
        for part in re.split(r"[;,]", str(keywords)):
            cleaned = sanitize_text(part)
            if cleaned and cleaned not in subjects:
                subjects.append(cleaned)
    isbn = _clean_isbn(path.name) or _clean_isbn(str(description_raw or ""))
    if not isbn:
        for key in ("title", "author", "subject", "keywords"):
            isbn = _clean_isbn(str(metadata.get(key) or ""))
            if isbn:
                break
    published_date = None
    published_ts = None
    for date_key in ("creationDate", "modDate"):
        if metadata.get(date_key):
            parsed_date, parsed_ts = _parse_date(str(metadata[date_key]))
            if parsed_date:
                published_date, published_ts = parsed_date, parsed_ts
                break
    language = None
    raw_language = metadata.get("language") or metadata.get("Language")
    if raw_language:
        language = sanitize_text(str(raw_language)).split("-")[0].lower() or None

    timings = {"extract": time.perf_counter() - extract_started}
    return _finalize_book(
        path=path,
        file_hash=file_hash,
        book_id=book_id,
        book_format="pdf",
        title=title,
        author=author,
        publisher=publisher,
        published_date=published_date,
        published_ts=published_ts,
        language=language,
        isbn=isbn,
        description=description,
        subjects=subjects,
        page_count=page_count,
        extractor="PdfExtractor",
        blocks=blocks,
        timings=timings,
        total_started=total_started,
    )


def extract_book(path: str | Path) -> ScrapedBook:
    """Extract metadata + text blocks from an EPUB or PDF file."""
    total_started = time.perf_counter()
    book_path, file_hash, book_id = book_identity(path)
    suffix = book_path.suffix.lower()
    if suffix == ".epub":
        return _extract_epub(book_path, file_hash, book_id, total_started)
    if suffix == ".pdf":
        return _extract_pdf(book_path, file_hash, book_id, total_started)
    raise BookExtractionError(
        f"Unsupported book format '{suffix or '(none)'}' for {book_path} (expected .epub or .pdf)"
    )
