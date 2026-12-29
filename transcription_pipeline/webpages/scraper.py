"""Web page text scraping, extraction, and metadata helpers.

Derived from the generic tech blog scraper concept (domain-specific extractors
for known blogs + generic trafilatura/BeautifulSoup fallback), simplified to
scrape text only (no images/videos), with robust HTTP fetching, retries,
sanitization, and stable page ids.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Optional, Sequence
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

try:
    import trafilatura
except ImportError:  # pragma: no cover - dependency listed in requirements.txt
    trafilatura = None

DEFAULT_TIMEOUT = 20.0
MAX_DOWNLOAD_BYTES = 8 * 1024 * 1024
DEFAULT_RETRIES = 3

_HTML_CONTENT_TYPES = {"text/html", "application/xhtml+xml"}
_TRACKING_QUERY_KEYS = {"fbclid", "gclid", "ref", "ref_src", "mc_cid", "mc_eid"}
_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_LIST_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+(.*)$")
_QUOTE_RE = re.compile(r"^>\s?(.*)$")
_HR_RE = re.compile(r"^[-*_]{3,}$")
_ANCHOR_COMMENT_RE = re.compile(r"^<!--\s*anchor:\s*(.*?)\s*-->$")
_ANCHOR_SANITIZE_RE = re.compile(r"[^A-Za-z0-9_.:-]+")
_MIN_TEXT_CHARS = 10
_NOISE_CLASS_RE = re.compile(
    r"(?:^|[-_\s])(share|sharing|social|newsletter|subscribe|related|comments?)(?:$|[-_\s])",
    re.I,
)
_AUTHOR_PREFIX_RE = re.compile(r"^(?:by\s*[:\-]?\s+)", re.I)

_SKIP_TAGS = {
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
}
_BLOCK_TAGS = ["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "blockquote", "pre", "table", "figcaption"]
_NESTED_SKIP_PARENTS = {"li", "blockquote", "p", "table"}


class ScrapeError(RuntimeError):
    """Base error for scraping failures."""


class FetchError(ScrapeError):
    """Raised when fetching a URL fails."""


@dataclass
class TextBlock:
    kind: str  # heading | paragraph | list_item | quote | code
    text: str
    level: int = 0
    anchor: Optional[str] = None


@dataclass
class ScrapedPage:
    page_id: str
    url: str
    canonical_url: str
    source_url: str
    domain: str
    title: str
    author: Optional[str]
    published_date: Optional[str]
    published_ts: Optional[int]
    site_name: Optional[str]
    description: Optional[str]
    language: Optional[str]
    extractor: str
    blocks: list[TextBlock]
    word_count: int
    char_count: int
    content_hash: str
    scraped_at: str
    timings: dict[str, float] = field(default_factory=dict)


@dataclass
class ExtractionResult:
    title: str = ""
    author: Optional[str] = None
    published_date: Optional[str] = None
    site_name: Optional[str] = None
    description: Optional[str] = None
    language: Optional[str] = None
    canonical_url: Optional[str] = None
    extractor: str = "GenericExtractor"
    blocks: list[TextBlock] = field(default_factory=list)


def canonicalize_url(raw_url: str) -> str:
    """Return a normalized http(s) URL (lowercase host, no fragment/tracking params)."""
    parsed = urlparse(raw_url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ScrapeError(f"Unsupported URL scheme (expected http/https): {raw_url}")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ScrapeError(f"Invalid URL (missing host): {raw_url}")
    netloc = host
    if parsed.port is not None and not (
        (scheme == "http" and parsed.port == 80)
        or (scheme == "https" and parsed.port == 443)
    ):
        netloc = f"{host}:{parsed.port}"
    path = parsed.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    query_pairs = parse_qsl(parsed.query, keep_blank_values=False)
    filtered_pairs = [
        (key, value)
        for key, value in query_pairs
        if not key.lower().startswith("utm_") and key.lower() not in _TRACKING_QUERY_KEYS
    ]
    query = urlencode(filtered_pairs, doseq=True)
    return urlunparse((scheme, netloc, path, "", query, ""))


def page_id_for_url(canonical_url: str) -> str:
    """Stable 16-char page id derived from the canonical URL."""
    return hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()[:16]


def domain_from_url(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def sanitize_text(value: Optional[str], *, preserve_newlines: bool = False) -> str:
    """Remove control chars/NULs and normalize whitespace."""
    if value is None:
        return ""
    text = str(value).replace("\x00", "")
    text = _CONTROL_CHARS_RE.sub("", text)
    if preserve_newlines:
        lines = [" ".join(line.split()) for line in text.splitlines()]
        return "\n".join(line for line in lines if line).strip()
    return " ".join(text.split()).strip()


def sanitize_anchor(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    cleaned = _ANCHOR_SANITIZE_RE.sub("", str(value).strip())
    return cleaned or None


def parse_published_timestamp(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    text = sanitize_text(value)
    if not text:
        return None
    parsed_dt: Optional[datetime] = None
    try:
        parsed_dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed_dt = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            parsed_dt = None
    if parsed_dt is None:
        return None
    if parsed_dt.tzinfo is None:
        parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
    return int(parsed_dt.timestamp())


def _clean_inline_markdown(text: str) -> str:
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"\1", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"__([^_]+)__", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    return text


def _append_block(
    blocks: list[TextBlock],
    kind: str,
    text: str,
    *,
    level: int = 0,
    anchor: Optional[str] = None,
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
    clean_anchor = sanitize_anchor(anchor)
    if blocks and blocks[-1].kind == kind and blocks[-1].text == cleaned:
        if clean_anchor and not blocks[-1].anchor:
            blocks[-1].anchor = clean_anchor
        return
    blocks.append(TextBlock(kind=kind, text=cleaned, level=level, anchor=clean_anchor))


def blocks_from_markdown(markdown_text: str) -> list[TextBlock]:
    blocks: list[TextBlock] = []
    paragraph_lines: list[str] = []
    paragraph_anchor: Optional[str] = None
    pending_anchor: Optional[str] = None
    code_lines: list[str] = []
    code_anchor: Optional[str] = None
    in_code = False

    def flush_paragraph() -> None:
        nonlocal paragraph_lines, paragraph_anchor
        if paragraph_lines:
            raw = _clean_inline_markdown(" ".join(paragraph_lines))
            _append_block(blocks, "paragraph", raw, anchor=paragraph_anchor)
            paragraph_lines = []
            paragraph_anchor = None

    for line in markdown_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            if in_code:
                _append_block(blocks, "code", "\n".join(code_lines), anchor=code_anchor)
                code_lines = []
                code_anchor = None
                in_code = False
            else:
                flush_paragraph()
                in_code = True
                code_anchor = pending_anchor
                pending_anchor = None
            continue
        if in_code:
            code_lines.append(line.rstrip())
            continue
        anchor_match = _ANCHOR_COMMENT_RE.match(stripped)
        if anchor_match:
            flush_paragraph()
            pending_anchor = sanitize_anchor(anchor_match.group(1))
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
                _clean_inline_markdown(heading_match.group(2)),
                level=len(heading_match.group(1)),
                anchor=pending_anchor,
            )
            pending_anchor = None
            continue
        if _HR_RE.fullmatch(stripped) or stripped.startswith("!["):
            flush_paragraph()
            continue
        list_match = _LIST_RE.match(stripped)
        if list_match:
            flush_paragraph()
            _append_block(
                blocks,
                "list_item",
                _clean_inline_markdown(list_match.group(1)),
                anchor=pending_anchor,
            )
            pending_anchor = None
            continue
        quote_match = _QUOTE_RE.match(stripped)
        if quote_match:
            flush_paragraph()
            _append_block(
                blocks,
                "quote",
                _clean_inline_markdown(quote_match.group(1)),
                anchor=pending_anchor,
            )
            pending_anchor = None
            continue
        if not paragraph_lines and pending_anchor:
            paragraph_anchor = pending_anchor
            pending_anchor = None
        paragraph_lines.append(stripped)

    flush_paragraph()
    if in_code and code_lines:
        _append_block(blocks, "code", "\n".join(code_lines), anchor=code_anchor)
    return blocks


def _meta_content(
    soup: BeautifulSoup,
    *,
    name: Optional[str] = None,
    property_name: Optional[str] = None,
) -> Optional[str]:
    attrs: dict[str, str] = {}
    if property_name:
        attrs["property"] = property_name
    if name:
        attrs["name"] = name
    if not attrs:
        return None
    tag = soup.find("meta", attrs=attrs)
    if tag is None or not tag.get("content"):
        return None
    value = sanitize_text(tag.get("content"))
    return value or None


def _extract_common_metadata(soup: BeautifulSoup, url: str) -> ExtractionResult:
    title = (
        _meta_content(soup, property_name="og:title")
        or _meta_content(soup, name="twitter:title")
    )
    if not title:
        h1 = soup.find("h1")
        if h1:
            title = sanitize_text(h1.get_text(" ", strip=True))
    if not title:
        title_tag = soup.find("title")
        if title_tag:
            title = sanitize_text(title_tag.get_text(" ", strip=True))

    canonical_url = None
    canonical_tag = soup.find("link", rel="canonical")
    if canonical_tag and canonical_tag.get("href"):
        candidate = urljoin(url, str(canonical_tag.get("href")))
        try:
            canonical_url = canonicalize_url(candidate)
        except ScrapeError:
            canonical_url = None

    author = (
        _meta_content(soup, name="author")
        or _meta_content(soup, property_name="article:author")
        or _meta_content(soup, name="twitter:creator")
    )
    if not author:
        author_tag = soup.find("a", rel="author") or soup.find(class_=re.compile(r"\bauthor\b", re.I))
        if author_tag:
            author = sanitize_text(author_tag.get_text(" ", strip=True)) or None
    if author:
        author = _AUTHOR_PREFIX_RE.sub("", author).strip() or None

    language = None
    html_tag = soup.find("html")
    if html_tag:
        language = sanitize_text(
            str(html_tag.get("lang") or html_tag.get("xml:lang") or "")
        ).split("-")[0].lower() or None
    if not language:
        lang_meta = soup.find(
            "meta", attrs={"http-equiv": re.compile(r"content-language", re.I)}
        ) or soup.find("meta", attrs={"property": "og:locale"})
        if lang_meta and lang_meta.get("content"):
            language = sanitize_text(str(lang_meta.get("content"))).split("-")[0].lower() or None

    published_date = (
        _meta_content(soup, property_name="article:published_time")
        or _meta_content(soup, property_name="og:published_time")
        or _meta_content(soup, name="date")
        or _meta_content(soup, name="pubdate")
    )
    if not published_date:
        time_tag = soup.find("time")
        if time_tag:
            published_date = sanitize_text(
                str(time_tag.get("datetime") or time_tag.get_text(" ", strip=True))
            ) or None

    site_name = _meta_content(soup, property_name="og:site_name") or _meta_content(
        soup, name="application-name"
    )
    description = _meta_content(soup, property_name="og:description") or _meta_content(
        soup, name="description"
    )

    return ExtractionResult(
        title=title or "",
        author=author,
        published_date=published_date,
        site_name=site_name or domain_from_url(url),
        description=description,
        language=language,
        canonical_url=canonical_url,
    )


def _strip_noise_tags(container: BeautifulSoup) -> None:
    for tag in container.find_all(list(_SKIP_TAGS)):
        tag.decompose()
    for tag in list(container.find_all(True)):
        if getattr(tag, "decomposed", False) or not getattr(tag, "attrs", None):
            continue
        classes = tag.get("class") or []
        if isinstance(classes, str):
            classes = [classes]
        marker = " ".join([*classes, str(tag.get("id") or "")])
        if marker and _NOISE_CLASS_RE.search(marker):
            tag.decompose()


def _table_text(table: BeautifulSoup) -> str:
    row_texts: list[str] = []
    for row in table.find_all("tr"):
        cells = [
            sanitize_text(cell.get_text(" ", strip=True))
            for cell in row.find_all(["th", "td"])
        ]
        cells = [cell for cell in cells if cell]
        if cells:
            row_texts.append(" | ".join(cells))
    return " | ".join(row_texts)


def _blocks_from_container(container: BeautifulSoup) -> list[TextBlock]:
    blocks: list[TextBlock] = []
    current_heading_anchor: Optional[str] = None
    for element in container.find_all(_BLOCK_TAGS):
        if element.name is None:
            continue
        if element.name == "table" and element.find_parent("table") is not None:
            continue
        if element.name != "table" and element.find_parent(_BLOCK_TAGS) is not None:
            parent = element.find_parent(_BLOCK_TAGS)
            if parent is not None and parent.name in _NESTED_SKIP_PARENTS:
                continue
        own_anchor = sanitize_anchor(element.get("id"))
        if element.name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            current_heading_anchor = own_anchor
            _append_block(
                blocks,
                "heading",
                element.get_text(" ", strip=True),
                level=int(element.name[1]),
                anchor=own_anchor,
            )
        elif element.name == "p" or element.name == "figcaption":
            _append_block(
                blocks,
                "paragraph",
                element.get_text(" ", strip=True),
                anchor=own_anchor or current_heading_anchor,
            )
        elif element.name == "li":
            _append_block(
                blocks,
                "list_item",
                element.get_text(" ", strip=True),
                anchor=own_anchor or current_heading_anchor,
            )
        elif element.name == "blockquote":
            _append_block(
                blocks,
                "quote",
                element.get_text(" ", strip=True),
                anchor=own_anchor or current_heading_anchor,
            )
        elif element.name == "pre":
            _append_block(
                blocks,
                "code",
                element.get_text("", strip=False),
                anchor=own_anchor or current_heading_anchor,
            )
        elif element.name == "table":
            _append_block(
                blocks,
                "paragraph",
                _table_text(element),
                anchor=own_anchor or current_heading_anchor,
                min_chars=5,
            )
    if not blocks:
        raw_text = sanitize_text(container.get_text("\n", strip=True), preserve_newlines=True)
        for line in raw_text.splitlines():
            _append_block(blocks, "paragraph", line)
    return blocks


def _normalize_match_text(text: str) -> str:
    return re.sub(r"\W+", " ", text.lower()).strip()


def _build_anchor_entries(html: str) -> list[tuple[str, str]]:
    """Collect (normalized_text, anchor_id) pairs from the page's DOM."""
    soup = BeautifulSoup(html, "html.parser")
    container = _pick_content_container(soup)
    _strip_noise_tags(container)
    entries: list[tuple[str, str]] = []
    current_heading_anchor: Optional[str] = None
    for element in container.find_all(_BLOCK_TAGS):
        if element.name is None:
            continue
        if element.name == "table" and element.find_parent("table") is not None:
            continue
        if element.name != "table" and element.find_parent(_BLOCK_TAGS) is not None:
            parent = element.find_parent(_BLOCK_TAGS)
            if parent is not None and parent.name in _NESTED_SKIP_PARENTS:
                continue
        own_anchor = sanitize_anchor(element.get("id"))
        is_heading = element.name in ("h1", "h2", "h3", "h4", "h5", "h6")
        if is_heading:
            current_heading_anchor = own_anchor
            anchor = own_anchor
            text = sanitize_text(element.get_text(" ", strip=True))
        else:
            anchor = own_anchor or current_heading_anchor
            if element.name == "pre":
                text = sanitize_text(element.get_text("", strip=False), preserve_newlines=True)
            elif element.name == "table":
                text = _table_text(element)
            else:
                text = sanitize_text(element.get_text(" ", strip=True))
        if not anchor or not text:
            continue
        normalized = _normalize_match_text(text)
        if normalized:
            entries.append((normalized, anchor))
    return entries


def _attach_anchors_from_html(blocks: list[TextBlock], html: str) -> list[TextBlock]:
    entries = _build_anchor_entries(html)
    if not entries:
        return blocks
    heading_map = {norm: anchor for norm, anchor in entries}
    for block in blocks:
        if block.anchor:
            continue
        normalized = _normalize_match_text(block.text)
        if not normalized:
            continue
        if block.kind == "heading" and normalized in heading_map:
            block.anchor = heading_map[normalized]
            continue
        for entry_norm, anchor in entries:
            if entry_norm == normalized:
                block.anchor = anchor
                break
            overlap = min(len(entry_norm), len(normalized))
            if overlap >= 40 and (
                entry_norm.startswith(normalized[:80])
                or normalized.startswith(entry_norm[:80])
            ):
                block.anchor = anchor
                break
    return blocks


def _pick_content_container(soup: BeautifulSoup) -> BeautifulSoup:
    candidates: list[BeautifulSoup] = []
    article = soup.find("article")
    if article is not None:
        candidates.append(article)
    main = soup.find("main")
    if main is not None:
        candidates.append(main)
    class_re = re.compile(r"\b(article|post|entry|content|blog)\b", re.I)
    candidates.extend(soup.find_all("div", class_=class_re))
    candidates.extend(soup.find_all("div", id=class_re))
    if candidates:
        return max(candidates, key=lambda tag: len(tag.get_text(" ", strip=True)))
    return soup.body or soup


class BaseExtractor:
    name = "BaseExtractor"

    def can_handle(self, url: str) -> bool:
        return False

    def extract(self, url: str, html: str, soup: BeautifulSoup) -> ExtractionResult:
        raise NotImplementedError


class UberBlogExtractor(BaseExtractor):
    name = "UberBlogExtractor"

    def can_handle(self, url: str) -> bool:
        return "uber.com/blog" in url.lower()

    def extract(self, url: str, html: str, soup: BeautifulSoup) -> ExtractionResult:
        result = _extract_common_metadata(soup, url)
        result.extractor = self.name
        title_tag = soup.find("h1")
        if title_tag:
            result.title = sanitize_text(title_tag.get_text(" ", strip=True)) or result.title
        article = (
            soup.find("article")
            or soup.find("main")
            or soup.find("div", class_=re.compile(r"article|content|post", re.I))
        )
        if article is not None:
            _strip_noise_tags(article)
            result.blocks = _blocks_from_container(article)
        return result


class JaneStreetBlogExtractor(BaseExtractor):
    name = "JaneStreetBlogExtractor"

    def can_handle(self, url: str) -> bool:
        return "blog.janestreet.com" in url.lower()

    def extract(self, url: str, html: str, soup: BeautifulSoup) -> ExtractionResult:
        result = _extract_common_metadata(soup, url)
        result.extractor = self.name
        title_tag = soup.find("h1", class_=re.compile(r"post-title|entry-title", re.I))
        if title_tag is None:
            title_tag = soup.find("h1")
        if title_tag:
            result.title = sanitize_text(title_tag.get_text(" ", strip=True)) or result.title
        time_tag = soup.find("time")
        if time_tag:
            result.published_date = sanitize_text(
                str(time_tag.get("datetime") or time_tag.get_text(" ", strip=True))
            ) or result.published_date
        if result.author:
            result.author = _AUTHOR_PREFIX_RE.sub("", result.author).strip() or result.author
        article = None
        for article_tag in soup.find_all("article"):
            if article_tag.find("div", class_=re.compile(r"post-header", re.I)):
                article = article_tag
                break
        if article is None:
            articles = soup.find_all("article")
            article = articles[0] if articles else None
        if article is not None:
            _strip_noise_tags(article)
            result.blocks = _blocks_from_container(article)
        return result


class GenericExtractor(BaseExtractor):
    name = "GenericExtractor"

    def can_handle(self, url: str) -> bool:
        return True

    def extract(self, url: str, html: str, soup: BeautifulSoup) -> ExtractionResult:
        result = _extract_common_metadata(soup, url)
        result.extractor = self.name

        if trafilatura is not None:
            try:
                metadata = trafilatura.extract_metadata(html, default_url=url)
                if metadata is not None:
                    result.title = sanitize_text(getattr(metadata, "title", None)) or result.title
                    result.author = (
                        sanitize_text(getattr(metadata, "author", None)) or result.author
                    )
                    result.published_date = (
                        sanitize_text(getattr(metadata, "date", None)) or result.published_date
                    )
                    result.site_name = (
                        sanitize_text(getattr(metadata, "sitename", None)) or result.site_name
                    )
                    result.description = (
                        sanitize_text(getattr(metadata, "description", None))
                        or result.description
                    )
                    result.language = (
                        sanitize_text(getattr(metadata, "language", None))
                        or result.language
                    )
                markdown = trafilatura.extract(
                    html,
                    url=url,
                    output_format="markdown",
                    include_comments=False,
                    include_tables=True,
                    include_images=False,
                    include_formatting=True,
                    include_links=False,
                    deduplicate=True,
                    favor_precision=True,
                )
                if markdown:
                    result.blocks = blocks_from_markdown(markdown)
                    if result.blocks:
                        result.blocks = _attach_anchors_from_html(result.blocks, html)
            except Exception:
                result.blocks = []

        if not result.blocks:
            container = _pick_content_container(soup)
            _strip_noise_tags(container)
            result.blocks = _blocks_from_container(container)
        return result


_EXTRACTORS: Sequence[BaseExtractor] = (
    UberBlogExtractor(),
    JaneStreetBlogExtractor(),
    GenericExtractor(),
)


def make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(_DEFAULT_HEADERS)
    return session


def _retry_delay(response: Optional[requests.Response], attempt: int) -> float:
    if response is not None:
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            try:
                return min(15.0, max(0.0, float(retry_after)))
            except ValueError:
                pass
    return min(10.0, 1.5 * attempt)


def fetch_html(
    url: str,
    *,
    session: Optional[requests.Session] = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    retries: int = DEFAULT_RETRIES,
) -> tuple[str, str]:
    """Fetch an HTML page with size/content-type checks and retries.

    Returns (html_text, final_url_after_redirects).
    """
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise FetchError(f"Invalid URL (expected http/https): {url}")

    active_session = session or make_session()
    last_error: Optional[str] = None
    attempts = max(1, retries)

    for attempt in range(1, attempts + 1):
        response: Optional[requests.Response] = None
        try:
            response = active_session.get(
                url,
                timeout=timeout,
                stream=True,
                allow_redirects=True,
            )
            status = response.status_code
            if status in (408, 425, 429) or 500 <= status < 600:
                last_error = f"HTTP {status} for {url}"
                if attempt < attempts:
                    time.sleep(_retry_delay(response, attempt))
                    continue
                raise FetchError(last_error)
            if status >= 400:
                raise FetchError(f"HTTP {status} for {url}")

            content_type = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if content_type and content_type not in _HTML_CONTENT_TYPES:
                raise FetchError(
                    f"Unsupported content type '{content_type}' for {url} (expected HTML)"
                )

            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise FetchError(f"Page exceeds max download size ({max_bytes} bytes): {url}")
                chunks.append(chunk)
            raw = b"".join(chunks)
            if not raw:
                raise FetchError(f"Empty response body for {url}")
            encoding = response.encoding
            if not encoding or encoding.lower() == "iso-8859-1":
                try:
                    from charset_normalizer import from_bytes

                    best_match = from_bytes(raw).best()
                    if best_match is not None and best_match.encoding:
                        encoding = best_match.encoding
                except Exception:
                    encoding = None
            html = raw.decode(encoding or "utf-8", errors="replace")
            final_url = response.url or url
            return html, final_url
        except FetchError:
            raise
        except requests.RequestException as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < attempts:
                time.sleep(min(10.0, 1.5 * attempt))
                continue
            raise FetchError(f"Failed to fetch {url}: {last_error}") from exc
        finally:
            if response is not None:
                response.close()

    raise FetchError(last_error or f"Failed to fetch {url}")


def scrape_url(
    url: str,
    *,
    session: Optional[requests.Session] = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    retries: int = DEFAULT_RETRIES,
) -> ScrapedPage:
    """Fetch a web page and extract its main text content and metadata."""
    total_started = time.perf_counter()
    requested_canonical = canonicalize_url(url)

    fetch_started = time.perf_counter()
    html, final_url = fetch_html(
        url,
        session=session,
        timeout=timeout,
        max_bytes=max_bytes,
        retries=retries,
    )
    fetch_seconds = time.perf_counter() - fetch_started

    extract_started = time.perf_counter()
    soup = BeautifulSoup(html, "html.parser")
    extractor = next((item for item in _EXTRACTORS if item.can_handle(final_url)), _EXTRACTORS[-1])
    result: Optional[ExtractionResult] = None
    last_error: Optional[Exception] = None
    try:
        result = extractor.extract(final_url, html, soup)
    except Exception as exc:  # fall back to generic extractor on domain extractor bugs
        last_error = exc
        result = None
    if (result is None or not result.blocks) and extractor.name != GenericExtractor.name:
        try:
            result = GenericExtractor().extract(final_url, html, BeautifulSoup(html, "html.parser"))
        except Exception as exc:
            last_error = exc
            result = None
    if result is None or not result.blocks:
        detail = f": {last_error}" if last_error else ""
        raise ScrapeError(f"Could not extract readable text from {url}{detail}")

    canonical_candidates = [result.canonical_url, final_url, requested_canonical]
    canonical_url = requested_canonical
    for candidate in canonical_candidates:
        if not candidate:
            continue
        try:
            canonical_url = canonicalize_url(candidate)
            break
        except ScrapeError:
            continue

    blocks = result.blocks
    extract_seconds = time.perf_counter() - extract_started

    combined_text = "\n".join(block.text for block in blocks)
    word_count = len(re.findall(r"\b[\w'-]+\b", combined_text))
    char_count = len(combined_text)
    content_hash = hashlib.sha256(combined_text.encode("utf-8")).hexdigest()[:16]
    scraped_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    total_seconds = time.perf_counter() - total_started
    return ScrapedPage(
        page_id=page_id_for_url(requested_canonical),
        url=final_url,
        canonical_url=canonical_url,
        source_url=url,
        domain=domain_from_url(canonical_url),
        title=sanitize_text(result.title) or "Untitled page",
        author=sanitize_text(result.author) or None,
        published_date=sanitize_text(result.published_date) or None,
        published_ts=parse_published_timestamp(result.published_date),
        site_name=sanitize_text(result.site_name) or None,
        description=sanitize_text(result.description) or None,
        language=result.language,
        extractor=result.extractor,
        blocks=blocks,
        word_count=word_count,
        char_count=char_count,
        content_hash=content_hash,
        scraped_at=scraped_at,
        timings={
            "fetch": fetch_seconds,
            "extract": extract_seconds,
            "total": total_seconds,
        },
    )
