"""Transcription backends: local MLX Whisper and OpenRouter's Whisper endpoint.

Both backends expose the same return shape (``TranscriptResult``) containing
timestamped ``TranscriptSegment`` items so the log writer can treat them
identically.
"""

from __future__ import annotations

import os
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .audio_utils import DEFAULT_MAX_CHUNK_SECONDS, split_audio

LOCAL_WHISPER_MODEL = "mlx-community/whisper-large-v3-turbo"
OPENROUTER_WHISPER_MODEL = "openai/whisper-large-v3-turbo"
GPU_WHISPER_MODEL = "turbo"
OPENROUTER_TRANSCRIPTIONS_URL = "https://openrouter.ai/api/v1/audio/transcriptions"

_OPENROUTER_API_KEY_ENV = "OPENROUTER_API_KEY"
_SHELL_RC_FILES = ("~/.zshrc", "~/.bashrc", "~/.zprofile", "~/.profile")
_API_KEY_LINE_RE = re.compile(
    r"^\s*(?:export\s+)?" + _OPENROUTER_API_KEY_ENV + r"\s*=\s*(.+?)\s*$"
)

_RETRYABLE_STATUS_CODES = {408, 409, 425, 429, 500, 502, 503, 504, 524}


class TranscriptionError(RuntimeError):
    """Raised when a transcription backend fails."""


@dataclass
class TranscriptSegment:
    start: float
    end: Optional[float]
    text: str


@dataclass
class TranscriptResult:
    provider: str
    model: str
    segments: list[TranscriptSegment]
    text: str = ""
    language: Optional[str] = None
    duration: Optional[float] = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def full_text(self) -> str:
        if self.text:
            return self.text
        return " ".join(segment.text.strip() for segment in self.segments if segment.text).strip()


# ---------------------------------------------------------------------------
# Local transcription (MLX Whisper on Apple Silicon)
# ---------------------------------------------------------------------------


def _ensure_local_model(model: str) -> tuple[str, float, bool]:
    """Return (local_model_path, seconds_spent, was_downloaded).

    Uses the local Hugging Face cache when the model is already present (no
    network call); otherwise downloads the model snapshot from Hugging Face.
    """
    started = time.perf_counter()
    if os.path.isdir(model):
        return model, time.perf_counter() - started, False

    import huggingface_hub

    try:
        local_path = huggingface_hub.snapshot_download(repo_id=model, local_files_only=True)
        downloaded = False
    except Exception:
        local_path = huggingface_hub.snapshot_download(repo_id=model)
        downloaded = True
    return str(local_path), time.perf_counter() - started, downloaded


def _preload_mlx_model(model_path: str) -> Optional[float]:
    """Load the MLX Whisper model into memory, returning the load time in seconds.

    ``mlx_whisper.transcribe`` would otherwise load the model lazily inside the
    timed inference call. Returns None if the installed mlx-whisper exposes a
    different internal API, in which case the model is loaded during transcribe.
    """
    try:
        import mlx.core as mx
        from mlx_whisper.transcribe import ModelHolder
    except Exception:
        return None
    started = time.perf_counter()
    try:
        ModelHolder.get_model(model_path, mx.float16)
    except Exception:
        return None
    return time.perf_counter() - started


def transcribe_local(
    audio_path: str,
    language: Optional[str] = "en",
    model: str = LOCAL_WHISPER_MODEL,
) -> TranscriptResult:
    """Transcribe an audio file locally with MLX Whisper on Apple Silicon."""
    try:
        import mlx_whisper
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise TranscriptionError(
            "mlx-whisper is not installed. Install dependencies with "
            "`pip3 install -r transcription_pipeline/requirements.txt` inside the virtualenv."
        ) from exc

    timings: dict[str, float] = {}
    try:
        local_model_path, model_download_seconds, model_downloaded = _ensure_local_model(model)
    except Exception as exc:
        raise TranscriptionError(f"could not download local model {model}: {exc}") from exc
    timings["model_download"] = model_download_seconds

    model_load_seconds = _preload_mlx_model(local_model_path)
    if model_load_seconds is not None:
        timings["model_load"] = model_load_seconds

    options: dict[str, Any] = {
        "path_or_hf_repo": local_model_path,
        "verbose": False,
        "word_timestamps": False,
        "task": "transcribe",
    }
    if language:
        options["language"] = language

    inference_started = time.perf_counter()
    try:
        raw = mlx_whisper.transcribe(audio_path, **options)
    except Exception as exc:  # pragma: no cover - depends on model/runtime
        raise TranscriptionError(f"local MLX Whisper transcription failed: {exc}") from exc
    timings["inference"] = time.perf_counter() - inference_started

    segments: list[TranscriptSegment] = []
    for segment in raw.get("segments") or []:
        end = segment.get("end")
        segments.append(
            TranscriptSegment(
                start=float(segment.get("start") or 0.0),
                end=float(end) if end is not None else None,
                text=str(segment.get("text") or "").strip(),
            )
        )

    return TranscriptResult(
        provider="local",
        model=model,
        segments=segments,
        text=str(raw.get("text") or "").strip(),
        language=raw.get("language"),
        extra={"timings": timings, "model_downloaded": model_downloaded},
    )


# ---------------------------------------------------------------------------
# OpenRouter transcription (hosted Whisper)
# ---------------------------------------------------------------------------


def _clean_shell_value(raw: str) -> str:
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        return raw[1:-1].strip()
    # Unquoted value: drop a trailing inline comment.
    for marker in (" #", "\t#"):
        if marker in raw:
            raw = raw.split(marker, 1)[0]
    return raw.strip()


def load_openrouter_api_key() -> str:
    """Return the OpenRouter API key without hardcoding it.

    Lookup order:
      1. ``OPENROUTER_API_KEY`` in the process environment.
      2. Statically parsed ``export OPENROUTER_API_KEY=...`` lines from the
         user's shell startup files (~/.zshrc, ~/.bashrc, ~/.zprofile,
         ~/.profile). The files are parsed as text, never executed.
    """
    env_value = os.environ.get(_OPENROUTER_API_KEY_ENV)
    if env_value and env_value.strip():
        return _clean_shell_value(env_value)

    for rc_path in _SHELL_RC_FILES:
        path = Path(rc_path).expanduser()
        try:
            contents = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        found: Optional[str] = None
        for line in contents.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            match = _API_KEY_LINE_RE.match(line)
            if match:
                value = _clean_shell_value(match.group(1))
                if value:
                    found = value
        if found:
            return found

    raise TranscriptionError(
        "OpenRouter API key not found. Set the OPENROUTER_API_KEY environment "
        "variable or add `export OPENROUTER_API_KEY=\"...\"` to ~/.zshrc or ~/.bashrc."
    )


def _openrouter_error_message(response: Any) -> str:
    try:
        payload = response.json()
    except ValueError:
        return (response.text or "").strip()[:300]
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
        if isinstance(error, str):
            return error
    return str(payload)[:300]


def _openrouter_transcribe_chunk(
    audio_path: str,
    api_key: str,
    language: Optional[str],
    max_attempts: int,
    timeout: tuple[float, float],
    model: str = OPENROUTER_WHISPER_MODEL,
) -> dict[str, Any]:
    """Send one audio chunk to OpenRouter's audio transcription endpoint."""
    import requests

    last_error = "unknown error"
    for attempt in range(1, max_attempts + 1):
        try:
            with open(audio_path, "rb") as audio_file:
                response = requests.post(
                    OPENROUTER_TRANSCRIPTIONS_URL,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "X-Title": "LectureSearch",
                    },
                    data=[
                        ("model", model),
                        ("response_format", "verbose_json"),
                        ("timestamp_granularities[]", "segment"),
                    ]
                    + ([("language", language)] if language else []),
                    files={"file": (os.path.basename(audio_path), audio_file, "audio/mpeg")},
                    timeout=timeout,
                )
        except requests.exceptions.RequestException as exc:
            last_error = f"request failed: {type(exc).__name__}: {exc}"
        else:
            if response.status_code < 400:
                try:
                    payload = response.json()
                except ValueError as exc:
                    raise TranscriptionError(
                        "OpenRouter returned a non-JSON transcription response"
                    ) from exc
                if not isinstance(payload, dict):
                    raise TranscriptionError("OpenRouter returned an unexpected response shape")
                return payload

            message = _openrouter_error_message(response)
            last_error = f"HTTP {response.status_code}: {message}"
            if response.status_code not in _RETRYABLE_STATUS_CODES:
                raise TranscriptionError(f"OpenRouter transcription failed ({last_error})")

        if attempt < max_attempts:
            time.sleep(min(60.0, 2.0**attempt))

    raise TranscriptionError(
        f"OpenRouter transcription failed after {max_attempts} attempts ({last_error})"
    )


def transcribe_openrouter(
    audio_path: str,
    api_key: Optional[str] = None,
    language: Optional[str] = "en",
    model: str = OPENROUTER_WHISPER_MODEL,
    max_chunk_seconds: int = DEFAULT_MAX_CHUNK_SECONDS,
    max_attempts: int = 4,
    timeout: tuple[float, float] = (30.0, 600.0),
    max_workers: int = 4,
) -> TranscriptResult:
    """Transcribe an audio file through OpenRouter's audio transcription endpoint.

    Long audio is split into MP3 chunks under the upload size limit; chunks are
    transcribed in parallel (up to ``max_workers`` concurrent requests), then
    merged in chunk order with timestamps shifted back onto the original audio
    timeline.
    """
    api_key = api_key or load_openrouter_api_key()

    segments: list[TranscriptSegment] = []
    texts: list[str] = []
    usage_totals: dict[str, float] = {}
    detected_language: Optional[str] = None
    total_duration: Optional[float] = None
    chunk_count = 0
    chunking_seconds = 0.0
    request_seconds = 0.0

    with tempfile.TemporaryDirectory(prefix="lecturesearch_chunks_") as chunk_dir:
        chunking_started = time.perf_counter()
        chunks = split_audio(audio_path, chunk_dir, max_chunk_seconds)
        chunking_seconds = time.perf_counter() - chunking_started
        chunk_count = len(chunks)
        workers = max(1, min(max(1, int(max_workers)), chunk_count))

        chunk_results: list[tuple[int, float, dict[str, Any]]] = []
        request_started = time.perf_counter()
        with ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="openrouter-chunk"
        ) as executor:
            futures = {
                executor.submit(
                    _openrouter_transcribe_chunk,
                    chunk_path,
                    api_key,
                    language,
                    max_attempts,
                    timeout,
                    model,
                ): (index, offset)
                for index, (chunk_path, offset) in enumerate(chunks)
            }
            try:
                for future in as_completed(futures):
                    index, offset = futures[future]
                    chunk_results.append((index, offset, future.result()))
            except Exception:
                for future in futures:
                    future.cancel()
                raise
        request_seconds = time.perf_counter() - request_started
        # Merge in original chunk order regardless of completion order.
        chunk_results.sort(key=lambda item: item[0])

        for _index, offset, payload in chunk_results:
            chunk_text = str(payload.get("text") or "").strip()
            if chunk_text:
                texts.append(chunk_text)

            raw_segments = payload.get("segments") or []
            if not raw_segments and chunk_text:
                raw_segments = [
                    {"start": 0.0, "end": payload.get("duration"), "text": chunk_text}
                ]
            for raw_segment in raw_segments:
                start_raw = raw_segment.get("start")
                end_raw = raw_segment.get("end")
                segments.append(
                    TranscriptSegment(
                        start=float(start_raw or 0.0) + offset,
                        end=float(end_raw) + offset if end_raw is not None else None,
                        text=str(raw_segment.get("text") or "").strip(),
                    )
                )

            if payload.get("language") and not detected_language:
                detected_language = str(payload["language"])
            if payload.get("duration") is not None:
                total_duration = (total_duration or 0.0) + float(payload["duration"])

            usage = payload.get("usage")
            if isinstance(usage, dict):
                for key, value in usage.items():
                    if isinstance(value, (int, float)):
                        usage_totals[key] = usage_totals.get(key, 0.0) + float(value)

    extra: dict[str, Any] = {
        "timings": {
            "chunking": chunking_seconds,
            "request": request_seconds,
        }
    }
    if usage_totals:
        extra["usage"] = usage_totals
    if chunk_count > 1:
        extra["chunks"] = chunk_count
        extra["parallel_requests"] = workers

    return TranscriptResult(
        provider="openrouter",
        model=model,
        segments=segments,
        text=" ".join(texts),
        language=detected_language,
        duration=total_duration,
        extra=extra,
    )
