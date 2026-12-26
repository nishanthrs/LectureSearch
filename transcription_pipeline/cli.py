"""Command line entry point for the LectureSearch transcription pipeline.

Usage:
    python3 -m transcription_pipeline <youtube video/playlist/channel url> [options]
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional, Sequence

from .audio_utils import convert_to_mp3
from .log_writer import log_filename, render_video_log, write_video_log
from .transcribers import (
    LOCAL_WHISPER_MODEL,
    OPENROUTER_WHISPER_MODEL,
    TranscriptResult,
    TranscriptionError,
    load_openrouter_api_key,
    transcribe_local,
    transcribe_openrouter,
)
from .youtube import VideoRef, build_video_metadata, download_video_audio, resolve_videos

DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent / "logs"

MODE_PROVIDERS: dict[str, tuple[str, ...]] = {
    "local": ("local",),
    "openrouter": ("openrouter",),
    "both": ("local", "openrouter"),
}

MODELS = {
    "local": LOCAL_WHISPER_MODEL,
    "openrouter": OPENROUTER_WHISPER_MODEL,
}


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python3 -m transcription_pipeline",
        description=(
            "Transcribe a YouTube video, playlist, or channel with local MLX Whisper "
            "and/or OpenRouter's Whisper endpoint. Writes one .log file per video "
            "containing video metadata, chapters, and timestamped transcript segments."
        ),
    )
    parser.add_argument(
        "url",
        help="YouTube video URL, playlist URL, or channel URL.",
    )
    parser.add_argument(
        "--mode",
        choices=("local", "openrouter", "both"),
        default="both",
        help="Transcription mode (default: both).",
    )
    parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help=f"Directory for per-video .log files (default: {DEFAULT_OUTPUT_DIR}).",
    )
    parser.add_argument(
        "--language",
        default="en",
        help='ISO-639-1 language code passed to Whisper, or "auto" for detection (default: en).',
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Only process the first N videos of a playlist/channel.",
    )
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="Skip videos whose .log file already exists in the output directory.",
    )
    return parser.parse_args(argv)


def _fallback_metadata(ref: VideoRef, source_url: str) -> dict[str, Any]:
    return {
        "video_id": ref.video_id,
        "title": ref.title or None,
        "channel": None,
        "channel_id": None,
        "channel_url": None,
        "upload_date": None,
        "duration_seconds": None,
        "webpage_url": ref.url,
        "thumbnail_url": None,
        "view_count": None,
        "like_count": None,
        "comment_count": None,
        "description": "",
        "chapters": [],
        "source_url": source_url,
    }


def _write_log(
    output_dir: Path,
    video_id: str,
    metadata: dict[str, Any],
    results: dict[str, TranscriptResult],
    errors: dict[str, str],
    mode: str,
    timings: Optional[dict[str, float]] = None,
) -> Path:
    content = render_video_log(
        metadata=metadata,
        results=results,
        errors=errors,
        mode=mode,
        models=MODELS,
        timings=timings,
    )
    return write_video_log(output_dir, video_id, content)


def _log_local_timings(
    result: TranscriptResult, timings: dict[str, float]
) -> None:
    local_timings = result.extra.get("timings") or {}

    model_download = local_timings.get("model_download")
    if model_download is not None:
        timings["local_model_download"] = float(model_download)
        if result.extra.get("model_downloaded"):
            print(f"    local model download: {model_download:.2f}s", flush=True)
        else:
            print(f"    local model check (cached): {model_download:.2f}s", flush=True)

    model_load = local_timings.get("model_load")
    if model_load is not None:
        timings["local_model_load"] = float(model_load)
        print(f"    local model load: {model_load:.2f}s", flush=True)

    inference = local_timings.get("inference")
    if inference is not None:
        timings["local_inference"] = float(inference)
        print(
            f"    local inference: {inference:.2f}s ({len(result.segments)} segments)",
            flush=True,
        )


def _log_openrouter_timings(
    result: TranscriptResult, timings: dict[str, float]
) -> None:
    or_timings = result.extra.get("timings") or {}
    chunks = int(result.extra.get("chunks") or 1)

    chunking = or_timings.get("chunking")
    if chunking is not None:
        timings["openrouter_chunking"] = float(chunking)

    request = or_timings.get("request")
    if request is not None:
        timings["openrouter_request"] = float(request)
        if chunks > 1:
            parallel = int(result.extra.get("parallel_requests") or 1)
            detail = (
                f"{len(result.segments)} segments, {chunks} chunks, "
                f"{parallel} in parallel"
            )
        else:
            detail = f"{len(result.segments)} segments, 1 chunk"
        print(
            f"    openrouter request: {request:.2f}s ({detail})",
            flush=True,
        )
    if chunking is not None and chunks > 1:
        print(f"    openrouter audio chunking: {chunking:.2f}s", flush=True)


def process_video(
    ref: VideoRef,
    *,
    mode: str,
    language: Optional[str],
    api_key: Optional[str],
    source_url: str,
    output_dir: Path,
) -> tuple[bool, Path]:
    """Download, transcribe, and write the log file for a single video.

    Returns (success, log_path). A log file is written even if a stage fails so
    that the error is recorded alongside whatever metadata/transcripts exist.
    """
    providers = MODE_PROVIDERS[mode]
    results: dict[str, TranscriptResult] = {}
    errors: dict[str, str] = {}
    timings: dict[str, float] = {}
    video_started = time.perf_counter()

    with tempfile.TemporaryDirectory(prefix="lecturesearch_") as workdir:
        download_started = time.perf_counter()
        try:
            info, downloaded_audio = download_video_audio(ref.url, workdir)
        except Exception as exc:
            timings["download_audio"] = time.perf_counter() - download_started
            timings["total"] = time.perf_counter() - video_started
            message = f"download failed: {type(exc).__name__}: {exc}"
            print(
                f"    ERROR: {message} (after {timings['download_audio']:.2f}s)",
                file=sys.stderr,
                flush=True,
            )
            metadata = _fallback_metadata(ref, source_url)
            video_id = ref.video_id
            log_path = _write_log(
                output_dir,
                video_id,
                metadata,
                {},
                {provider: message for provider in providers},
                mode,
                timings=timings,
            )
            print(f"    wrote {log_path}", flush=True)
            return False, log_path
        timings["download_audio"] = time.perf_counter() - download_started
        print(f"    downloaded audio: {timings['download_audio']:.2f}s", flush=True)

        metadata = build_video_metadata(info, source_url=source_url)
        video_id = str(metadata.get("video_id") or ref.video_id)
        title = metadata.get("title") or "(untitled)"
        print(f"    title: {title}", flush=True)

        audio_path = str(Path(workdir) / "audio.mp3")
        convert_started = time.perf_counter()
        try:
            convert_to_mp3(downloaded_audio, audio_path)
        except Exception as exc:
            timings["convert_audio"] = time.perf_counter() - convert_started
            timings["total"] = time.perf_counter() - video_started
            message = f"audio conversion failed: {type(exc).__name__}: {exc}"
            print(
                f"    ERROR: {message} (after {timings['convert_audio']:.2f}s)",
                file=sys.stderr,
                flush=True,
            )
            log_path = _write_log(
                output_dir,
                video_id,
                metadata,
                {},
                {provider: message for provider in providers},
                mode,
                timings=timings,
            )
            print(f"    wrote {log_path}", flush=True)
            return False, log_path
        timings["convert_audio"] = time.perf_counter() - convert_started
        print(f"    converted audio to mp3: {timings['convert_audio']:.2f}s", flush=True)

        if "local" in providers:
            print("    transcribing with local MLX Whisper...", flush=True)
            started = time.perf_counter()
            try:
                result = transcribe_local(audio_path, language=language)
            except Exception as exc:
                elapsed = time.perf_counter() - started
                errors["local"] = f"{type(exc).__name__}: {exc}"
                print(
                    f"    ERROR (local) after {elapsed:.2f}s: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
            else:
                results["local"] = result
                _log_local_timings(result, timings)
                if "local_inference" not in timings:
                    print(
                        f"    local transcription done in {time.perf_counter() - started:.2f}s "
                        f"({len(result.segments)} segments)",
                        flush=True,
                    )

        if "openrouter" in providers:
            print(
                f"    transcribing via OpenRouter ({OPENROUTER_WHISPER_MODEL})...",
                flush=True,
            )
            started = time.perf_counter()
            try:
                result = transcribe_openrouter(
                    audio_path, api_key=api_key, language=language
                )
            except Exception as exc:
                elapsed = time.perf_counter() - started
                errors["openrouter"] = f"{type(exc).__name__}: {exc}"
                print(
                    f"    ERROR (openrouter) after {elapsed:.2f}s: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
            else:
                results["openrouter"] = result
                _log_openrouter_timings(result, timings)
                if "openrouter_request" not in timings:
                    print(
                        f"    openrouter transcription done in {time.perf_counter() - started:.2f}s "
                        f"({len(result.segments)} segments)",
                        flush=True,
                    )

        timings["total"] = time.perf_counter() - video_started
        log_write_started = time.perf_counter()
        log_path = _write_log(
            output_dir, video_id, metadata, results, errors, mode, timings=timings
        )
        write_seconds = time.perf_counter() - log_write_started
        print(f"    wrote {log_path} in {write_seconds:.2f}s", flush=True)
        print(
            f"    total for video: {time.perf_counter() - video_started:.2f}s",
            flush=True,
        )
        return not errors, log_path


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    language: Optional[str] = args.language.strip().lower()
    if language in ("", "auto", "none"):
        language = None

    output_dir = Path(args.output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    # Fail fast on a missing API key before downloading anything.
    api_key: Optional[str] = None
    if args.mode in ("openrouter", "both"):
        try:
            api_key = load_openrouter_api_key()
        except TranscriptionError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    resolve_started = time.perf_counter()
    try:
        videos = resolve_videos(args.url, limit=args.limit)
    except Exception as exc:
        print(f"error: could not resolve {args.url}: {exc}", file=sys.stderr)
        return 1
    resolve_seconds = time.perf_counter() - resolve_started

    if args.limit is not None:
        videos = videos[: max(0, args.limit)]
    if not videos:
        print(f"error: no videos found at {args.url}", file=sys.stderr)
        return 1

    print(f"Found {len(videos)} video(s) at {args.url} in {resolve_seconds:.2f}s")
    print(f"Mode: {args.mode} | output dir: {output_dir}")

    failures = 0
    processed = 0
    for index, ref in enumerate(videos, 1):
        log_path = output_dir / log_filename(ref.video_id)
        if args.skip_existing and log_path.exists():
            print(f"[{index}/{len(videos)}] {ref.video_id}: skipping (exists: {log_path})", flush=True)
            continue
        print(f"[{index}/{len(videos)}] {ref.video_id}: {ref.title or ref.url}", flush=True)
        processed += 1
        try:
            ok, _ = process_video(
                ref,
                mode=args.mode,
                language=language,
                api_key=api_key,
                source_url=args.url,
                output_dir=output_dir,
            )
        except KeyboardInterrupt:
            print("\nInterrupted by user.", file=sys.stderr)
            return 130
        except Exception as exc:  # pragma: no cover - defensive
            print(f"    ERROR: unexpected failure: {exc}", file=sys.stderr, flush=True)
            ok = False
        if not ok:
            failures += 1

    successes = processed - failures
    print(
        f"Done: {successes} succeeded, {failures} failed "
        f"({len(videos) - processed} skipped). Logs in {output_dir}"
    )
    return 1 if failures else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
