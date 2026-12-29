"""ffmpeg/ffprobe helpers for normalizing and chunking downloaded audio."""

from __future__ import annotations

import math
import os
import subprocess

# Whisper operates on 16 kHz mono audio, so converting to a low-bitrate mono MP3
# loses nothing useful for transcription while keeping uploads small
# (~21.6 MB per hour at 48 kbps).
TARGET_SAMPLE_RATE = 16000
TARGET_BITRATE = "48k"
TARGET_BITRATE_KBPS = 48

# Keep each OpenRouter upload comfortably under the 25 MB limit (~21.6 MB
# decimal / 20.6 MiB per hour at 48 kbps), so most lectures fit in one request.
DEFAULT_MAX_CHUNK_SECONDS = 60 * 60


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"Required tool '{cmd[0]}' was not found on PATH. Install ffmpeg first."
        ) from exc
    if result.returncode != 0:
        raise RuntimeError(
            f"Command failed ({' '.join(cmd[:2])} ...): {result.stderr.strip() or result.stdout.strip()}"
        )
    return result


def get_duration(audio_path: str) -> float:
    """Return the duration of an audio file in seconds."""
    result = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            audio_path,
        ]
    )
    try:
        return float(result.stdout.strip())
    except ValueError as exc:
        raise RuntimeError(f"Could not determine audio duration for {audio_path}") from exc


def convert_to_mp3(input_path: str, output_path: str) -> str:
    """Convert any yt-dlp audio download to 16 kHz mono MP3 (48 kbps)."""
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    _run(
        [
            "ffmpeg",
            "-y",
            "-nostdin",
            "-loglevel",
            "error",
            "-i",
            input_path,
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(TARGET_SAMPLE_RATE),
            "-c:a",
            "libmp3lame",
            "-b:a",
            TARGET_BITRATE,
            output_path,
        ]
    )
    if not os.path.exists(output_path):
        raise RuntimeError(f"ffmpeg did not produce {output_path}")
    return output_path


def split_audio(
    audio_path: str, out_dir: str, max_chunk_seconds: int = DEFAULT_MAX_CHUNK_SECONDS
) -> list[tuple[str, float]]:
    """Split audio into MP3 chunks; returns [(chunk_path, start_offset_seconds), ...].

    Files shorter than ``max_chunk_seconds`` are returned as a single chunk with
    offset 0. Each chunk is cut with an explicit ``-ss``/``-t`` so its offset on
    the original audio timeline is exact.
    """
    os.makedirs(out_dir, exist_ok=True)
    duration = get_duration(audio_path)
    if duration <= max_chunk_seconds:
        return [(audio_path, 0.0)]

    chunks: list[tuple[str, float]] = []
    chunk_count = max(1, math.ceil(duration / max_chunk_seconds))
    for index in range(chunk_count):
        start = float(index * max_chunk_seconds)
        chunk_path = os.path.join(out_dir, f"chunk_{index:03d}.mp3")
        _run(
            [
                "ffmpeg",
                "-y",
                "-nostdin",
                "-loglevel",
                "error",
                "-ss",
                f"{start:.3f}",
                "-i",
                audio_path,
                "-t",
                str(int(max_chunk_seconds)),
                "-vn",
                "-ac",
                "1",
                "-ar",
                str(TARGET_SAMPLE_RATE),
                "-c:a",
                "libmp3lame",
                "-b:a",
                TARGET_BITRATE,
                chunk_path,
            ]
        )
        if not os.path.exists(chunk_path) or os.path.getsize(chunk_path) == 0:
            raise RuntimeError(f"ffmpeg did not produce chunk {index} for {audio_path}")
        chunks.append((chunk_path, start))
    return chunks
