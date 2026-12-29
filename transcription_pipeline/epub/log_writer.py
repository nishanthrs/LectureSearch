"""Rendering and writing one log file per EPUB/PDF book."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Optional

from .extractor import BookBlock, ScrapedBook

RULE = "=" * 80


def log_filename(book_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", str(book_id)).strip("._")
    return f"{safe or 'book'}.log"


def _value(value: Any) -> str:
    if value is None or value == "":
        return "unknown"
    return str(value)


def _value_list(values: Any) -> str:
    if not values:
        return "(none)"
    if isinstance(values, (list, tuple)):
        return json.dumps([str(value) for value in values], ensure_ascii=False)
    return str(values)


def render_block_markdown(block: BookBlock) -> str:
    body: str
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
    return body


def render_book_log(book: ScrapedBook) -> str:
    lines: list[str] = [
        RULE,
        "LectureSearch book log",
        RULE,
        f"generated_at: {book.scraped_at}",
        "",
        "[BOOK METADATA]",
        f"book_id: {_value(book.book_id)}",
        f"source_path: {_value(book.source_path)}",
        f"source_filename: {_value(book.source_filename)}",
        f"file_hash: {_value(book.file_hash)}",
        f"format: {_value(book.format)}",
        f"title: {_value(book.title)}",
        f"author: {_value(book.author)}",
        f"publisher: {_value(book.publisher)}",
        f"published_date: {_value(book.published_date)}",
        f"published_ts: {_value(book.published_ts)}",
        f"language: {_value(book.language)}",
        f"isbn: {_value(book.isbn)}",
        f"description: {_value(book.description)}",
        f"subjects: {_value_list(book.subjects)}",
        f"page_count: {_value(book.page_count)}",
        f"extractor: {_value(book.extractor)}",
        f"word_count: {book.word_count}",
        f"char_count: {book.char_count}",
        f"block_count: {len(book.blocks)}",
        f"content_hash: {_value(book.content_hash)}",
        "",
        "[CONTENT]",
    ]

    last_page: Optional[int] = None
    for index, block in enumerate(book.blocks):
        page_changed = (
            block.page_number is not None and block.page_number != last_page
        )
        if index > 0 and not page_changed:
            lines.append("")
        if page_changed:
            lines.append(f"<!-- page: {int(block.page_number)} -->")
        rendered = render_block_markdown(block)
        lines.extend(rendered.splitlines())
        if block.page_number is not None:
            last_page = block.page_number

    lines.append("")
    lines.append("[TIMINGS]")
    for key, seconds in book.timings.items():
        lines.append(f"{key}_seconds: {float(seconds):.3f}")
    lines.append("")
    return "\n".join(lines)


def write_book_log(output_dir: str | Path, book_id: str, content: str) -> Path:
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / log_filename(book_id)
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)
    return path
