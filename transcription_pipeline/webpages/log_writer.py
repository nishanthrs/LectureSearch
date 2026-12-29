"""Rendering and writing one log file per scraped web page."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Optional

from .scraper import ScrapedPage, TextBlock, sanitize_anchor

RULE = "=" * 80


def log_filename(page_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", str(page_id)).strip("._")
    return f"{safe or 'page'}.log"


def _value(value: Any) -> str:
    if value is None or value == "":
        return "unknown"
    return str(value)


def render_block_markdown(block: TextBlock) -> str:
    anchor = sanitize_anchor(block.anchor)
    if block.kind == "heading":
        level = max(1, min(6, block.level or 2))
        body = f"{'#' * level} {block.text}"
    elif block.kind == "list_item":
        body = f"- {block.text}"
    elif block.kind == "quote":
        body = f"> {block.text}"
    elif block.kind == "code":
        body = f"```\n{block.text}\n```"
    else:
        body = block.text
    if anchor:
        return f"<!-- anchor: {anchor} -->\n{body}"
    return body


def render_page_log(page: ScrapedPage) -> str:
    lines: list[str] = [
        RULE,
        "LectureSearch webpage log",
        RULE,
        f"generated_at: {page.scraped_at}",
        "",
        "[PAGE METADATA]",
        f"page_id: {_value(page.page_id)}",
        f"source_url: {_value(page.source_url)}",
        f"url: {_value(page.url)}",
        f"canonical_url: {_value(page.canonical_url)}",
        f"title: {_value(page.title)}",
        f"author: {_value(page.author)}",
        f"published_date: {_value(page.published_date)}",
        f"published_ts: {_value(page.published_ts)}",
        f"site_name: {_value(page.site_name)}",
        f"domain: {_value(page.domain)}",
        f"language: {_value(page.language)}",
        f"description: {_value(page.description)}",
        f"extractor: {_value(page.extractor)}",
        f"word_count: {page.word_count}",
        f"char_count: {page.char_count}",
        f"content_hash: {_value(page.content_hash)}",
        f"block_count: {len(page.blocks)}",
        "",
        "[CONTENT]",
    ]

    if page.blocks:
        for index, block in enumerate(page.blocks):
            if index > 0:
                lines.append("")
            lines.extend(render_block_markdown(block).splitlines())
    else:
        lines.append("(none)")

    lines.append("")
    lines.append("[TIMINGS]")
    for key, seconds in page.timings.items():
        lines.append(f"{key}_seconds: {float(seconds):.3f}")
    lines.append("")
    return "\n".join(lines)


def write_page_log(
    output_dir: str | Path, page_id: str, content: str
) -> Path:
    """Atomically write a page's log file and return its path."""
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / log_filename(page_id)
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)
    return path
