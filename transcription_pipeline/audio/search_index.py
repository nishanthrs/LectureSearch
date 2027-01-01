"""Parse transcription .log files and index them into a local Typesense server.

The search index consists of two Typesense collections (see DATA_MODEL.md):

* ``videos`` — one lean document per video for metadata browse/filter/facets.
* ``transcript_segments`` — one denormalized document per transcript segment;
  this is the inverted index searched by spoken text.

Run the indexer with::

    python3 -m transcription_pipeline.search_index transcription_pipeline/logs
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

DEFAULT_LOGS_DIR = Path(__file__).resolve().parent / "logs"
DEFAULT_TYPESENSE_HOST = "127.0.0.1"
DEFAULT_TYPESENSE_PORT = 8108
DEFAULT_TYPESENSE_PROTOCOL = "http"
LOCAL_TYPESENSE_DIR = Path(__file__).resolve().parent.parent / ".typesense"
LOCAL_TYPESENSE_API_KEY_FILE = LOCAL_TYPESENSE_DIR / "api-key"

VIDEOS_COLLECTION = "videos"
SEGMENTS_COLLECTION = "transcript_segments"

VIDEOS_SCHEMA: dict[str, Any] = {
    "name": VIDEOS_COLLECTION,
    "fields": [
        {"name": "title", "type": "string", "index": True},
        {"name": "channel", "type": "string", "facet": True},
        {"name": "channel_id", "type": "string", "facet": True, "optional": True},
        {"name": "channel_url", "type": "string", "index": False, "optional": True},
        {"name": "upload_date", "type": "string", "index": False, "optional": True},
        {"name": "upload_date_ts", "type": "int64", "sort": True, "optional": True},
        {"name": "duration_seconds", "type": "int32", "sort": True, "optional": True},
        {"name": "view_count", "type": "int64", "sort": True},
        {"name": "like_count", "type": "int64", "sort": True, "optional": True},
        {"name": "comment_count", "type": "int64", "optional": True},
        {"name": "thumbnail_url", "type": "string", "index": False, "optional": True},
        {"name": "webpage_url", "type": "string", "index": False, "optional": True},
        {"name": "source_url", "type": "string", "index": False, "optional": True},
        {"name": "description", "type": "string", "index": False, "optional": True},
        {"name": "chapters_json", "type": "string", "index": False, "optional": True},
        {"name": "playlist_ids", "type": "string[]", "facet": True, "optional": True},
        {"name": "playlist_titles", "type": "string[]", "facet": True, "optional": True},
        {"name": "language", "type": "string", "facet": True, "optional": True},
        {"name": "transcript_source", "type": "string", "facet": True, "optional": True},
        {"name": "transcript_model", "type": "string", "index": False, "optional": True},
        {"name": "available_transcript_sources", "type": "string[]", "facet": True, "optional": True},
    ],
    "default_sorting_field": "view_count",
}

SEGMENTS_SCHEMA: dict[str, Any] = {
    "name": SEGMENTS_COLLECTION,
    "fields": [
        {"name": "video_id", "type": "string", "facet": True},
        {"name": "segment_index", "type": "int32"},
        {"name": "content", "type": "string", "index": True, "stem": True, "locale": "en"},
        {"name": "start_ms", "type": "int32", "sort": True},
        {"name": "end_ms", "type": "int32", "optional": True},
        {"name": "title", "type": "string", "index": False, "optional": True},
        {"name": "channel", "type": "string", "facet": True},
        {"name": "channel_id", "type": "string", "facet": True, "optional": True},
        {"name": "playlist_ids", "type": "string[]", "facet": True, "optional": True},
        {"name": "playlist_titles", "type": "string[]", "facet": True, "optional": True},
        {"name": "chapter_title", "type": "string", "index": False, "optional": True},
        {"name": "upload_date_ts", "type": "int64", "sort": True, "optional": True},
        {"name": "duration_seconds", "type": "int32", "sort": True, "optional": True},
        {"name": "view_count", "type": "int64", "sort": True},
        {"name": "like_count", "type": "int64", "sort": True, "optional": True},
        {"name": "language", "type": "string", "facet": True, "optional": True},
        {"name": "transcript_source", "type": "string", "facet": True},
        {"name": "transcript_model", "type": "string", "index": False, "optional": True},
        {"name": "thumbnail_url", "type": "string", "index": False, "optional": True},
        {"name": "webpage_url", "type": "string", "index": False, "optional": True},
    ],
    "default_sorting_field": "view_count",
}


# ---------------------------------------------------------------------------
# Log parsing
# ---------------------------------------------------------------------------


@dataclass
class Segment:
    index: int
    start_ms: int
    end_ms: Optional[int]
    text: str


@dataclass
class TranscriptSection:
    provider: str
    heading: str
    model: Optional[str] = None
    status: str = "unknown"
    language: Optional[str] = None
    audio_duration_ms: Optional[int] = None
    cost_usd: Optional[float] = None
    chunks: Optional[int] = None
    error: Optional[str] = None
    segments: list[Segment] = field(default_factory=list)

    @property
    def is_ok(self) -> bool:
        return self.status == "ok" and bool(self.segments)


@dataclass
class ParsedVideoLog:
    path: Optional[Path] = None
    generated_at: Optional[str] = None
    mode: Optional[str] = None
    metadata: dict[str, Any] = field(default_factory=dict)
    transcripts: dict[str, TranscriptSection] = field(default_factory=dict)
    timings: dict[str, float] = field(default_factory=dict)


_METADATA_FIELD_RE = re.compile(r"^([a-z_]+):(?:\s?(.*))?$")
_TRANSCRIPTION_HEADER_RE = re.compile(r"^\[TRANSCRIPTION: (.+)\]$")
_CHAPTER_LINE_RE = re.compile(
    r"^\s+\[(\d+:\d{2}:\d{2})(?: --> (\d+:\d{2}:\d{2}))?\]\s?(.*)$"
)
_SEGMENT_LINE_RE = re.compile(
    r"^\[(\d+:\d{2}:\d{2}\.\d{3}) --> (\d+:\d{2}:\d{2}\.\d{3}|\?)\]\s?(.*)$"
)
_DURATION_RE = re.compile(r"\(([0-9]+(?:\.[0-9]+)?) seconds\)")
_TIMING_LINE_RE = re.compile(r"^([a-z0-9_]+)_seconds:\s*([0-9]+(?:\.[0-9]+)?)$")


def _timestamp_to_ms(timestamp: str) -> int:
    timestamp = timestamp.strip()
    if "." in timestamp:
        clock, fraction = timestamp.split(".", 1)
        millis = int(fraction.ljust(3, "0")[:3])
    else:
        clock, millis = timestamp, 0
    seconds = 0
    for part in clock.split(":"):
        seconds = seconds * 60 + int(part)
    return seconds * 1000 + millis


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


def _parse_duration_seconds(value: Optional[str]) -> Optional[float]:
    value = _none_if_unknown(value)
    if value is None:
        return None
    match = _DURATION_RE.search(value)
    if match:
        return float(match.group(1))
    try:
        return float(_timestamp_to_ms(value)) / 1000.0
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


def parse_video_log_text(text: str, path: Optional[Path] = None) -> ParsedVideoLog:
    """Parse the text of one transcription log file."""
    parsed = ParsedVideoLog(path=path)
    lines = text.splitlines()

    section = "header"
    metadata_field: Optional[str] = None
    current_transcript: Optional[TranscriptSection] = None
    description_lines: list[str] = []
    chapters: list[dict[str, Any]] = []
    metadata_raw: dict[str, str] = {}

    for line in lines:
        stripped = line.strip()

        transcript_match = _TRANSCRIPTION_HEADER_RE.match(stripped)
        if transcript_match:
            heading = transcript_match.group(1).strip()
            upper = heading.upper()
            if upper.startswith("LOCAL"):
                provider = "local"
            elif upper.startswith("OPENROUTER"):
                provider = "openrouter"
            elif upper.startswith("GPU"):
                provider = "gpu"
            else:
                provider = heading.lower()
            current_transcript = TranscriptSection(provider=provider, heading=heading)
            parsed.transcripts[provider] = current_transcript
            section = "transcription"
            metadata_field = None
            continue

        if stripped == "[VIDEO METADATA]":
            section = "metadata"
            current_transcript = None
            metadata_field = None
            continue
        if stripped == "[TIMINGS]":
            section = "timings"
            current_transcript = None
            metadata_field = None
            continue
        if stripped.startswith("===="):
            continue

        if section == "header":
            match = _METADATA_FIELD_RE.match(line)
            if match:
                key, value = match.group(1), (match.group(2) or "").strip()
                if key == "generated_at":
                    parsed.generated_at = _none_if_unknown(value)
                elif key == "mode":
                    parsed.mode = _none_if_unknown(value)
            continue

        if section == "metadata":
            if metadata_field == "description":
                if line.startswith("  "):
                    description_lines.append(line[2:])
                    continue
                if line == "":
                    description_lines.append("")
                    continue
                metadata_field = None
            if metadata_field == "chapters":
                if line == "":
                    continue
                if line.startswith("  "):
                    chapter_match = _CHAPTER_LINE_RE.match(line)
                    if chapter_match:
                        end_raw = chapter_match.group(2)
                        chapters.append(
                            {
                                "start": _timestamp_to_ms(chapter_match.group(1)) / 1000.0,
                                "end": _timestamp_to_ms(end_raw) / 1000.0 if end_raw else None,
                                "title": (chapter_match.group(3) or "").strip(),
                            }
                        )
                    continue
                metadata_field = None

            match = _METADATA_FIELD_RE.match(line)
            if match:
                key, value = match.group(1), (match.group(2) or "").strip()
                if key == "description":
                    metadata_field = "description"
                    description_lines = []
                    if value and value != "(none)":
                        description_lines.append(value)
                elif key == "chapters":
                    metadata_field = "chapters"
                    chapters = []
                else:
                    metadata_field = None
                    metadata_raw[key] = value
            continue

        if section == "transcription" and current_transcript is not None:
            segment_match = _SEGMENT_LINE_RE.match(line)
            if segment_match:
                end_raw = segment_match.group(2)
                current_transcript.segments.append(
                    Segment(
                        index=len(current_transcript.segments),
                        start_ms=_timestamp_to_ms(segment_match.group(1)),
                        end_ms=(
                            _timestamp_to_ms(end_raw) if end_raw and end_raw != "?" else None
                        ),
                        text=(segment_match.group(3) or "").strip(),
                    )
                )
                continue
            match = _METADATA_FIELD_RE.match(line)
            if match:
                key, value = match.group(1), (match.group(2) or "").strip()
                if key == "model":
                    current_transcript.model = _none_if_unknown(value)
                elif key == "status":
                    current_transcript.status = value
                elif key == "language":
                    current_transcript.language = _none_if_unknown(value)
                elif key == "audio_duration":
                    if _none_if_unknown(value):
                        try:
                            current_transcript.audio_duration_ms = _timestamp_to_ms(value)
                        except ValueError:
                            pass
                elif key == "cost_usd":
                    try:
                        current_transcript.cost_usd = float(value)
                    except ValueError:
                        pass
                elif key == "chunks":
                    try:
                        current_transcript.chunks = int(value)
                    except ValueError:
                        pass
                elif key == "error":
                    current_transcript.error = _none_if_unknown(value)
            continue

        if section == "timings":
            timing_match = _TIMING_LINE_RE.match(stripped)
            if timing_match:
                parsed.timings[timing_match.group(1)] = float(timing_match.group(2))
            continue

    duration_seconds = _parse_duration_seconds(metadata_raw.get("duration"))
    parsed.metadata = {
        "video_id": _none_if_unknown(metadata_raw.get("video_id"))
        or (path.stem if path is not None else None),
        "title": _none_if_unknown(metadata_raw.get("title")),
        "channel": _none_if_unknown(metadata_raw.get("channel")),
        "channel_id": _none_if_unknown(metadata_raw.get("channel_id")),
        "channel_url": _none_if_unknown(metadata_raw.get("channel_url")),
        "upload_date": _none_if_unknown(metadata_raw.get("upload_date")),
        "duration_seconds": duration_seconds,
        "webpage_url": _none_if_unknown(metadata_raw.get("webpage_url")),
        "thumbnail_url": _none_if_unknown(metadata_raw.get("thumbnail_url")),
        "view_count": _parse_int(metadata_raw.get("view_count")),
        "like_count": _parse_int(metadata_raw.get("like_count")),
        "comment_count": _parse_int(metadata_raw.get("comment_count")),
        "source_url": _none_if_unknown(metadata_raw.get("source_url")),
        "description": "\n".join(description_lines).strip("\n"),
        "chapters": chapters,
        "playlist_ids": _parse_json_list(metadata_raw.get("playlist_ids")),
        "playlist_titles": _parse_json_list(metadata_raw.get("playlist_titles")),
    }
    return parsed


def parse_log_file(path: str | Path) -> ParsedVideoLog:
    """Parse one transcription .log file from disk."""
    log_path = Path(path)
    return parse_video_log_text(log_path.read_text(encoding="utf-8", errors="replace"), log_path)


def collect_log_files(paths: Sequence[str | Path]) -> list[Path]:
    """Expand files/directories into a sorted list of .log files."""
    files: list[Path] = []
    for raw in paths:
        path = Path(raw).expanduser()
        if path.is_dir():
            files.extend(sorted(p for p in path.iterdir() if p.is_file() and p.suffix == ".log"))
        elif path.is_file():
            files.append(path)
        else:
            raise FileNotFoundError(f"Log path not found: {raw}")
    # De-duplicate while preserving order.
    seen: set[Path] = set()
    unique: list[Path] = []
    for path in files:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            unique.append(path)
    return unique


# ---------------------------------------------------------------------------
# Document building
# ---------------------------------------------------------------------------


def select_transcript(
    parsed: ParsedVideoLog, source: str = "auto"
) -> Optional[TranscriptSection]:
    """Pick the transcript to index: ``auto`` prefers OpenRouter, then GPU, then local."""
    if source != "auto":
        section = parsed.transcripts.get(source)
        return section if section is not None and section.is_ok else None
    for provider in ("openrouter", "gpu", "local"):
        section = parsed.transcripts.get(provider)
        if section is not None and section.is_ok:
            return section
    return None


def _upload_date_ts(upload_date: Optional[str]) -> Optional[int]:
    if not upload_date:
        return None
    try:
        parsed = datetime.strptime(upload_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return int(parsed.timestamp())


def _chapter_title_for(
    chapters: Sequence[dict[str, Any]], start_ms: int
) -> Optional[str]:
    start_seconds = start_ms / 1000.0
    for chapter in chapters:
        chapter_start = chapter.get("start")
        if chapter_start is None:
            continue
        chapter_end = chapter.get("end")
        if chapter_start <= start_seconds and (
            chapter_end is None or start_seconds < float(chapter_end)
        ):
            title = str(chapter.get("title") or "").strip()
            return title or None
    return None


def build_video_document(
    parsed: ParsedVideoLog, transcript: Optional[TranscriptSection]
) -> dict[str, Any]:
    """Build the ``videos`` collection document for one parsed log."""
    md = parsed.metadata
    video_id = str(md.get("video_id") or (parsed.path.stem if parsed.path else "unknown"))
    doc: dict[str, Any] = {
        "id": video_id,
        "title": md.get("title") or "(untitled)",
        "channel": md.get("channel") or "unknown",
        "view_count": int(md.get("view_count") or 0),
    }

    optional_fields = {
        "channel_id": md.get("channel_id"),
        "channel_url": md.get("channel_url"),
        "upload_date": md.get("upload_date"),
        "upload_date_ts": _upload_date_ts(md.get("upload_date")),
        "like_count": md.get("like_count"),
        "comment_count": md.get("comment_count"),
        "thumbnail_url": md.get("thumbnail_url"),
        "webpage_url": md.get("webpage_url"),
        "source_url": md.get("source_url"),
        "language": (
            transcript.language if transcript and transcript.language else None
        ),
        "transcript_source": transcript.provider if transcript else None,
        "transcript_model": transcript.model if transcript else None,
    }
    duration = md.get("duration_seconds")
    if duration is not None:
        optional_fields["duration_seconds"] = int(round(float(duration)))
    for key, value in optional_fields.items():
        if value is not None and value != "":
            doc[key] = value

    description = md.get("description")
    if description:
        doc["description"] = description
    chapters = md.get("chapters") or []
    if chapters:
        doc["chapters_json"] = json.dumps(chapters, ensure_ascii=False)
    playlist_ids = md.get("playlist_ids") or []
    if playlist_ids:
        doc["playlist_ids"] = list(playlist_ids)
    playlist_titles = md.get("playlist_titles") or []
    if playlist_titles:
        doc["playlist_titles"] = list(playlist_titles)

    ok_sources = [
        provider
        for provider, section in parsed.transcripts.items()
        if section.is_ok
    ]
    if ok_sources:
        doc["available_transcript_sources"] = ok_sources
    return doc


def build_segment_documents(
    parsed: ParsedVideoLog, transcript: Optional[TranscriptSection]
) -> list[dict[str, Any]]:
    """Build ``transcript_segments`` documents for the selected transcript."""
    if transcript is None or not transcript.segments:
        return []
    md = parsed.metadata
    video_id = str(md.get("video_id") or (parsed.path.stem if parsed.path else "unknown"))
    chapters = md.get("chapters") or []
    upload_date_ts = _upload_date_ts(md.get("upload_date"))
    duration = md.get("duration_seconds")
    duration_seconds = int(round(float(duration))) if duration is not None else None

    docs: list[dict[str, Any]] = []
    for segment in transcript.segments:
        content = segment.text.strip()
        if not content:
            continue
        doc: dict[str, Any] = {
            "id": f"{video_id}_{segment.index}",
            "video_id": video_id,
            "segment_index": segment.index,
            "content": content,
            "start_ms": segment.start_ms,
            "title": md.get("title") or "(untitled)",
            "channel": md.get("channel") or "unknown",
            "view_count": int(md.get("view_count") or 0),
            "transcript_source": transcript.provider,
        }
        if segment.end_ms is not None:
            doc["end_ms"] = segment.end_ms
        optional_fields = {
            "channel_id": md.get("channel_id"),
            "upload_date_ts": upload_date_ts,
            "duration_seconds": duration_seconds,
            "like_count": md.get("like_count"),
            "language": transcript.language,
            "transcript_model": transcript.model,
            "thumbnail_url": md.get("thumbnail_url"),
            "webpage_url": md.get("webpage_url"),
            "chapter_title": _chapter_title_for(chapters, segment.start_ms),
        }
        for key, value in optional_fields.items():
            if value is not None and value != "":
                doc[key] = value
        playlist_ids = md.get("playlist_ids") or []
        if playlist_ids:
            doc["playlist_ids"] = list(playlist_ids)
        playlist_titles = md.get("playlist_titles") or []
        if playlist_titles:
            doc["playlist_titles"] = list(playlist_titles)
        docs.append(doc)
    return docs


# ---------------------------------------------------------------------------
# Typesense client + indexing
# ---------------------------------------------------------------------------


def _read_local_api_key() -> Optional[str]:
    """Read the local dev key generated by typesense_local.sh (gitignored)."""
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
    """Create a Typesense client from arguments or TYPESENSE_* env vars."""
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
    """Create the videos/transcript_segments collections if missing."""
    existing = {collection["name"] for collection in client.collections.retrieve()}
    if recreate:
        for name in (VIDEOS_COLLECTION, SEGMENTS_COLLECTION):
            if name in existing:
                client.collections[name].delete()
                existing.discard(name)
    for schema in (VIDEOS_SCHEMA, SEGMENTS_SCHEMA):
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


def index_parsed_log(
    client: Any,
    parsed: ParsedVideoLog,
    source: str = "auto",
    replace: bool = True,
    batch_size: int = 200,
) -> dict[str, Any]:
    """Index (or re-index) one parsed video log."""
    started = time.perf_counter()

    build_started = time.perf_counter()
    transcript = select_transcript(parsed, source)
    video_doc = build_video_document(parsed, transcript)
    segment_docs = build_segment_documents(parsed, transcript)
    build_seconds = time.perf_counter() - build_started
    video_id = video_doc["id"]

    delete_seconds = 0.0
    if replace:
        delete_started = time.perf_counter()
        client.collections[SEGMENTS_COLLECTION].documents.delete(
            {"filter_by": f"video_id:={video_id}"}
        )
        delete_seconds = time.perf_counter() - delete_started

    import_videos_started = time.perf_counter()
    _import_documents(client, VIDEOS_COLLECTION, [video_doc], batch_size=batch_size)
    import_videos_seconds = time.perf_counter() - import_videos_started

    import_segments_started = time.perf_counter()
    _import_documents(client, SEGMENTS_COLLECTION, segment_docs, batch_size=batch_size)
    import_segments_seconds = time.perf_counter() - import_segments_started

    total_seconds = time.perf_counter() - started
    return {
        "video_id": video_id,
        "title": video_doc["title"],
        "transcript_source": transcript.provider if transcript else None,
        "segments": len(segment_docs),
        "timings": {
            "build": build_seconds,
            "delete_segments": delete_seconds,
            "import_videos": import_videos_seconds,
            "import_segments": import_segments_seconds,
            "total": total_seconds,
        },
    }


def index_log_files(
    client: Any,
    log_paths: Sequence[str | Path],
    source: str = "auto",
    recreate: bool = False,
    batch_size: int = 200,
    verbose: bool = True,
) -> dict[str, Any]:
    """Create collections (if needed) and upload all given log files."""
    ensure_collections(client, recreate=recreate)
    files = collect_log_files(log_paths)
    started = time.perf_counter()
    total_segments = 0
    indexed_videos = 0
    warning_videos: list[str] = []
    timing_totals: dict[str, float] = {
        "read": 0.0,
        "parse": 0.0,
        "build": 0.0,
        "delete_segments": 0.0,
        "import_videos": 0.0,
        "import_segments": 0.0,
        "total": 0.0,
    }

    for path in files:
        file_started = time.perf_counter()
        read_started = time.perf_counter()
        raw_text = path.read_text(encoding="utf-8", errors="replace")
        read_seconds = time.perf_counter() - read_started
        parse_started = time.perf_counter()
        parsed = parse_video_log_text(raw_text, path)
        parse_seconds = time.perf_counter() - parse_started

        summary = index_parsed_log(
            client, parsed, source=source, replace=True, batch_size=batch_size
        )
        file_total = time.perf_counter() - file_started
        timings = summary["timings"]
        timing_totals["read"] += read_seconds
        timing_totals["parse"] += parse_seconds
        timing_totals["build"] += timings["build"]
        timing_totals["delete_segments"] += timings["delete_segments"]
        timing_totals["import_videos"] += timings["import_videos"]
        timing_totals["import_segments"] += timings["import_segments"]
        timing_totals["total"] += file_total

        indexed_videos += 1
        total_segments += summary["segments"]
        if verbose:
            provider = summary["transcript_source"] or "no transcript"
            typesense_seconds = (
                timings["delete_segments"]
                + timings["import_videos"]
                + timings["import_segments"]
            )
            print(
                f"  indexed {summary['video_id']}: {summary['segments']} segments "
                f"({provider}) — {summary['title']}\n"
                f"    read log: {read_seconds * 1000:.2f}ms | "
                f"parse: {parse_seconds * 1000:.2f}ms | "
                f"build docs: {timings['build'] * 1000:.2f}ms | "
                f"typesense: {typesense_seconds * 1000:.1f}ms "
                f"(delete {timings['delete_segments'] * 1000:.1f}ms, "
                f"videos {timings['import_videos'] * 1000:.1f}ms, "
                f"segments {timings['import_segments'] * 1000:.1f}ms) | "
                f"total {file_total * 1000:.1f}ms",
                flush=True,
            )
        if summary["segments"] == 0:
            warning_videos.append(summary["video_id"])

    elapsed = time.perf_counter() - started
    timing_totals["total"] = elapsed
    if verbose:
        print(
            "Latency: "
            f"read {timing_totals['read'] * 1000:.2f}ms | "
            f"parse {timing_totals['parse'] * 1000:.2f}ms | "
            f"build {timing_totals['build'] * 1000:.2f}ms | "
            f"typesense delete {timing_totals['delete_segments'] * 1000:.1f}ms | "
            f"import videos {timing_totals['import_videos'] * 1000:.1f}ms | "
            f"import segments {timing_totals['import_segments'] * 1000:.1f}ms | "
            f"total {elapsed * 1000:.1f}ms",
            flush=True,
        )
    if verbose and warning_videos:
        print(
            "warning: no usable transcript found (metadata indexed only) for: "
            + ", ".join(warning_videos),
            file=sys.stderr,
        )
    return {
        "files": len(files),
        "videos": indexed_videos,
        "segments": total_segments,
        "seconds": elapsed,
        "timings": timing_totals,
        "videos_without_transcript": warning_videos,
    }


# ---------------------------------------------------------------------------
# Search helpers
# ---------------------------------------------------------------------------


def _escape_filter_value(value: str) -> str:
    return "`" + str(value).replace("`", "") + "`"


def search_transcripts(
    client: Any,
    query: str,
    *,
    channel: Optional[str] = None,
    channel_id: Optional[str] = None,
    playlist_title: Optional[str] = None,
    playlist_id: Optional[str] = None,
    min_view_count: Optional[int] = None,
    language: Optional[str] = None,
    transcript_source: Optional[str] = None,
    per_page: int = 20,
    page: int = 1,
    group_by_video: bool = False,
    group_limit: int = 3,
    highlight: bool = True,
) -> dict[str, Any]:
    """Search transcript segments with optional metadata filters."""
    filters: list[str] = []
    if channel:
        filters.append(f"channel:={_escape_filter_value(channel)}")
    if channel_id:
        filters.append(f"channel_id:={_escape_filter_value(channel_id)}")
    if playlist_title:
        filters.append(f"playlist_titles:={_escape_filter_value(playlist_title)}")
    if playlist_id:
        filters.append(f"playlist_ids:={_escape_filter_value(playlist_id)}")
    if min_view_count is not None:
        filters.append(f"view_count:>{int(min_view_count)}")
    if language:
        filters.append(f"language:={_escape_filter_value(language)}")
    if transcript_source:
        filters.append(f"transcript_source:={_escape_filter_value(transcript_source)}")

    params: dict[str, Any] = {
        "q": query,
        # Spoken text only: title matches are handled by the videos collection, so
        # every segment of a matching-title video doesn't flood transcript results.
        "query_by": "content",
        "per_page": per_page,
        "page": page,
        "sort_by": "_text_match:desc,view_count:desc",
        "prefix": "true",
        "text_match_type": "max_score",
    }
    if highlight:
        params["highlight_full_fields"] = "content"
        params["highlight_start_tag"] = "<mark>"
        params["highlight_end_tag"] = "</mark>"
    if filters:
        params["filter_by"] = " && ".join(filters)
    if group_by_video:
        params["group_by"] = "video_id"
        params["group_limit"] = group_limit
    return client.collections[SEGMENTS_COLLECTION].documents.search(params)


def search_videos(
    client: Any,
    query: str = "*",
    *,
    channel: Optional[str] = None,
    channel_id: Optional[str] = None,
    playlist_title: Optional[str] = None,
    playlist_id: Optional[str] = None,
    min_view_count: Optional[int] = None,
    language: Optional[str] = None,
    transcript_source: Optional[str] = None,
    facet_by: Optional[str] = None,
    include_long_fields: bool = False,
    per_page: int = 20,
    page: int = 1,
) -> dict[str, Any]:
    """Search/filter video metadata (titles, channels, playlists, view counts).

    Long stored-only fields (description, chapters_json) are excluded from
    search responses by default to keep payloads small; pass
    ``include_long_fields=True`` for a video detail view.
    """
    filters: list[str] = []
    if channel:
        filters.append(f"channel:={_escape_filter_value(channel)}")
    if channel_id:
        filters.append(f"channel_id:={_escape_filter_value(channel_id)}")
    if playlist_title:
        filters.append(f"playlist_titles:={_escape_filter_value(playlist_title)}")
    if playlist_id:
        filters.append(f"playlist_ids:={_escape_filter_value(playlist_id)}")
    if min_view_count is not None:
        filters.append(f"view_count:>{int(min_view_count)}")
    if language:
        filters.append(f"language:={_escape_filter_value(language)}")
    if transcript_source:
        filters.append(f"transcript_source:={_escape_filter_value(transcript_source)}")

    is_browse = not query or query == "*"
    params: dict[str, Any] = {
        "q": "*" if is_browse else query,
        "query_by": "title,channel",
        "query_by_weights": "3,1",
        "per_page": per_page,
        "page": page,
        "sort_by": "view_count:desc" if is_browse else "_text_match:desc,view_count:desc",
    }
    if facet_by:
        params["facet_by"] = facet_by
    if not include_long_fields:
        params["exclude_fields"] = "description,chapters_json"
    if filters:
        params["filter_by"] = " && ".join(filters)
    return client.collections[VIDEOS_COLLECTION].documents.search(params)


def list_channels(client: Any, max_values: int = 250) -> list[str]:
    """Return distinct channel names with counts using a videos facet query."""
    response = client.collections[VIDEOS_COLLECTION].documents.search(
        {
            "q": "*",
            "facet_by": "channel",
            "max_facet_values": max_values,
            "per_page": 0,
        }
    )
    facet_counts = response.get("facet_counts") or []
    if not facet_counts:
        return []
    return [item["value"] for item in facet_counts[0].get("counts", [])]


def list_playlists(client: Any, max_values: int = 250) -> list[str]:
    """Return distinct playlist titles with counts using a videos facet query."""
    response = client.collections[VIDEOS_COLLECTION].documents.search(
        {
            "q": "*",
            "facet_by": "playlist_titles",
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
        prog="python3 -m transcription_pipeline.search_index",
        description=(
            "Index transcription .log files into Typesense (videos + transcript_segments "
            "collections). Creates the collections if they do not exist."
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
        "--source",
        choices=("auto", "local", "gpu", "openrouter"),
        default="auto",
        help=(
            "Which transcript to index (default: auto, prefers openrouter, "
            "then gpu, then local)."
        ),
    )
    parser.add_argument(
        "--recreate",
        action="store_true",
        help="Drop and recreate both collections before indexing.",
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
    except Exception as exc:  # pragma: no cover - configuration error
        print(f"error: could not create Typesense client: {exc}", file=sys.stderr)
        return 1

    config = resolve_typesense_config(args.host, args.port, args.protocol, args.api_key)
    print(
        f"Indexing into Typesense at {config['protocol']}://{config['host']}:{config['port']} "
        f"(source: {args.source})",
        flush=True,
    )
    try:
        summary = index_log_files(
            client,
            args.paths,
            source=args.source,
            recreate=args.recreate,
            batch_size=args.batch_size,
        )
    except Exception as exc:
        print(f"error: indexing failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(
        f"Done: indexed {summary['videos']} video(s) / {summary['segments']} segment(s) "
        f"from {summary['files']} log file(s) in {summary['seconds']:.2f}s"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
