"""Rendering and writing one transcription log file per video."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .transcribers import TranscriptResult

RULE = "=" * 80

PROVIDER_SECTIONS = (
    ("local", "TRANSCRIPTION: LOCAL (MLX Whisper)"),
    ("gpu", "TRANSCRIPTION: GPU (faster-whisper)"),
    ("openrouter", "TRANSCRIPTION: OPENROUTER"),
)


def format_timestamp(seconds: Optional[float], millis: bool = False) -> str:
    """Format seconds as HH:MM:SS or HH:MM:SS.mmm."""
    if seconds is None:
        return "unknown"
    seconds = max(0.0, float(seconds))
    if millis:
        total_ms = int(round(seconds * 1000))
        hours, remainder = divmod(total_ms, 3_600_000)
        minutes, remainder = divmod(remainder, 60_000)
        secs, ms = divmod(remainder, 1000)
        return f"{hours:02d}:{minutes:02d}:{secs:02d}.{ms:03d}"
    total_s = int(round(seconds))
    hours, remainder = divmod(total_s, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def log_filename(video_id: str) -> str:
    """Return a filesystem-safe log file name for a video id."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", str(video_id)).strip("._")
    return f"{safe or 'video'}.log"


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


def _render_metadata(metadata: dict[str, Any]) -> list[str]:
    lines = ["[VIDEO METADATA]"]
    lines.append(f"video_id: {_value(metadata.get('video_id'))}")
    lines.append(f"title: {_value(metadata.get('title'))}")
    lines.append(f"channel: {_value(metadata.get('channel'))}")
    lines.append(f"channel_id: {_value(metadata.get('channel_id'))}")
    lines.append(f"channel_url: {_value(metadata.get('channel_url'))}")
    lines.append(f"upload_date: {_value(metadata.get('upload_date'))}")

    duration = metadata.get("duration_seconds")
    if duration is not None:
        lines.append(f"duration: {format_timestamp(duration)} ({float(duration):.0f} seconds)")
    else:
        lines.append("duration: unknown")

    lines.append(f"webpage_url: {_value(metadata.get('webpage_url'))}")
    lines.append(f"thumbnail_url: {_value(metadata.get('thumbnail_url'))}")
    lines.append(f"view_count: {_value(metadata.get('view_count'))}")
    lines.append(f"like_count: {_value(metadata.get('like_count'))}")
    lines.append(f"comment_count: {_value(metadata.get('comment_count'))}")
    lines.append(f"source_url: {_value(metadata.get('source_url'))}")
    lines.append(f"playlist_ids: {_value_list(metadata.get('playlist_ids'))}")
    lines.append(f"playlist_titles: {_value_list(metadata.get('playlist_titles'))}")

    description = (metadata.get("description") or "").strip()
    if description:
        lines.append("description:")
        for desc_line in description.splitlines():
            lines.append(f"  {desc_line}".rstrip())
    else:
        lines.append("description: (none)")

    chapters = metadata.get("chapters") or []
    if chapters:
        lines.append("chapters:")
        for chapter in chapters:
            start = format_timestamp(chapter.get("start"))
            end = chapter.get("end")
            title = chapter.get("title") or ""
            if end is not None:
                lines.append(f"  [{start} --> {format_timestamp(end)}] {title}".rstrip())
            else:
                lines.append(f"  [{start}] {title}".rstrip())
    else:
        lines.append("chapters: (none)")

    return lines


def _render_transcription(
    heading: str,
    model: str,
    result: Optional[TranscriptResult],
    error: Optional[str],
) -> list[str]:
    lines = [f"[{heading}]"]
    lines.append(f"model: {result.model if result else model}")
    if result is not None and error is None:
        lines.append("status: ok")
        if result.language:
            lines.append(f"language: {result.language}")
        if result.duration is not None:
            lines.append(f"audio_duration: {format_timestamp(result.duration, millis=True)}")
        lines.append(f"segments: {len(result.segments)}")

        usage = result.extra.get("usage") if result.extra else None
        if isinstance(usage, dict):
            if usage.get("cost") is not None:
                lines.append(f"cost_usd: {float(usage['cost']):.8f}")
            if usage.get("seconds") is not None:
                lines.append(f"billed_audio_seconds: {float(usage['seconds']):.2f}")
        if result.extra and result.extra.get("chunks"):
            lines.append(f"chunks: {result.extra['chunks']}")
        if result.extra and result.extra.get("parallel_requests"):
            lines.append(f"parallel_requests: {result.extra['parallel_requests']}")

        for segment in result.segments:
            text = " ".join(str(segment.text).split())
            end = format_timestamp(segment.end, millis=True) if segment.end is not None else "?"
            lines.append(
                f"[{format_timestamp(segment.start, millis=True)} --> {end}] {text}".rstrip()
            )
    else:
        lines.append("status: error")
        lines.append(f"error: {_value(error)}")
    return lines


def render_video_log(
    metadata: dict[str, Any],
    results: dict[str, TranscriptResult],
    errors: dict[str, str],
    mode: str,
    models: dict[str, str],
    generated_at: Optional[datetime] = None,
    timings: Optional[dict[str, float]] = None,
) -> str:
    """Render the full text of a per-video transcription log file."""
    generated_at = generated_at or datetime.now(timezone.utc)
    lines: list[str] = [
        RULE,
        "LectureSearch transcription log",
        RULE,
        f"generated_at: {generated_at.strftime('%Y-%m-%dT%H:%M:%SZ')}",
        f"mode: {mode}",
        "",
    ]

    lines.extend(_render_metadata(metadata))

    for key, heading in PROVIDER_SECTIONS:
        if key not in results and key not in errors:
            continue
        lines.append("")
        lines.extend(
            _render_transcription(
                heading=heading,
                model=models.get(key, "unknown"),
                result=results.get(key),
                error=errors.get(key),
            )
        )

    if timings:
        lines.append("")
        lines.append("[TIMINGS]")
        for key, seconds in timings.items():
            lines.append(f"{key}_seconds: {float(seconds):.3f}")

    lines.append("")
    return "\n".join(lines)


def write_video_log(output_dir: str | Path, video_id: str, content: str) -> Path:
    """Atomically write a video's log file and return its path."""
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / log_filename(video_id)
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)
    return path
