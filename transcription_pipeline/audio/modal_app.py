"""Modal app for large-scale batch transcription.

Architecture (cost-optimised split):

* ``process_video`` runs on CPU containers: resolve/download YouTube audio,
  convert to 16 kHz mono MP3, hand the audio to the GPU worker through the
  ``lecturesearch-audio`` Modal Volume, write the per-video ``.log`` to the
  ``lecturesearch-logs`` Modal Volume, and index the log into Typesense.
* ``TranscribeGPU`` runs only faster-whisper transcription on an autoscaling
  pool of GPU containers. The model is loaded once per container in
  ``@modal.enter`` and cached in the ``lecturesearch-model-cache`` Volume.

Run a single video / playlist / channel::

    modal run --detach transcription_pipeline/audio/modal_app.py \
        --url "https://www.youtube.com/watch?v=..." --limit 5

For a foreground smoke test (and to print per-video results)::

    modal run transcription_pipeline/audio/modal_app.py \
        --url "https://www.youtube.com/watch?v=..." --limit 1 --no-index --wait
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Optional

import modal

# Inside a Modal container the entrypoint is mounted as /root/modal_app.py
# while the package is mounted at /root/transcription_pipeline, so the repo
# root is not always two parents up. Find whichever ancestor contains the
# package (locally that is the repository root).
for _parent in Path(__file__).resolve().parents:
    if (_parent / "transcription_pipeline").is_dir():
        if str(_parent) not in sys.path:
            sys.path.insert(0, str(_parent))
        break

from transcription_pipeline.audio.transcribers import GPU_WHISPER_MODEL  # noqa: E402

APP_NAME = "lecturesearch-transcription"

# GPU worker configuration (set these locally before running `modal run`).
GPU_TYPE = os.environ.get("LECTURESEARCH_GPU", "L40S")
WHISPER_MODEL = os.environ.get("LECTURESEARCH_WHISPER_MODEL", GPU_WHISPER_MODEL)
WHISPER_COMPUTE_TYPE = os.environ.get(
    "LECTURESEARCH_WHISPER_COMPUTE_TYPE", "float16"
)
WHISPER_BATCH_SIZE = os.environ.get("LECTURESEARCH_WHISPER_BATCH_SIZE", "16")
WHISPER_BEAM_SIZE = os.environ.get("LECTURESEARCH_WHISPER_BEAM_SIZE", "5")
MAX_GPU_CONTAINERS = int(os.environ.get("LECTURESEARCH_MAX_GPU_CONTAINERS", "8"))
MAX_CPU_CONTAINERS = int(os.environ.get("LECTURESEARCH_MAX_CPU_CONTAINERS", "32"))

CPU_TIMEOUT_SECONDS = int(os.environ.get("LECTURESEARCH_CPU_TIMEOUT_SECONDS", "3600"))
GPU_TIMEOUT_SECONDS = int(os.environ.get("LECTURESEARCH_GPU_TIMEOUT_SECONDS", "3600"))

AUDIO_MOUNT = "/audio"
LOGS_MOUNT = "/logs"
MODEL_MOUNT = "/models"
MODEL_DIR = f"{MODEL_MOUNT}/faster-whisper"

TYPESENSE_SECRET_NAME = os.environ.get(
    "LECTURESEARCH_TYPESENSE_SECRET", "lecturesearch-typesense"
)

audio_volume = modal.Volume.from_name(
    "lecturesearch-audio", create_if_missing=True, version=2
)
logs_volume = modal.Volume.from_name(
    "lecturesearch-logs", create_if_missing=True, version=2
)
model_volume = modal.Volume.from_name(
    "lecturesearch-model-cache", create_if_missing=True, version=2
)

# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

cpu_image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg")
    .pip_install(
        "yt-dlp==2026.12.12",
        "requests==2.34.2",
        "typesense==2.2.0",
    )
    .add_local_python_source("transcription_pipeline")
)

# NVIDIA's runtime image includes the CUDA 12 runtime, cuBLAS and cuDNN 9
# needed by CTranslate2 / faster-whisper; PyAV bundles FFmpeg for decoding.
gpu_image = (
    modal.Image.from_registry(
        "nvidia/cuda:12.4.1-cudnn-runtime-ubuntu22.04", add_python="3.11"
    )
    .apt_install("ffmpeg", "libgomp1")
    .pip_install("faster-whisper==1.2.1")
    .env(
        {
            "LECTURESEARCH_WHISPER_MODEL": WHISPER_MODEL,
            "LECTURESEARCH_WHISPER_COMPUTE_TYPE": WHISPER_COMPUTE_TYPE,
            "LECTURESEARCH_WHISPER_BATCH_SIZE": WHISPER_BATCH_SIZE,
            "LECTURESEARCH_WHISPER_BEAM_SIZE": WHISPER_BEAM_SIZE,
            "HF_HUB_DISABLE_TELEMETRY": "1",
        }
    )
    .add_local_python_source("transcription_pipeline")
)

app = modal.App(APP_NAME)


# ---------------------------------------------------------------------------
# Model pre-warm + GPU worker: faster-whisper transcription only
# ---------------------------------------------------------------------------


@app.function(
    image=gpu_image,
    volumes={MODEL_MOUNT: model_volume},
    timeout=1800,
)
def ensure_model() -> dict[str, Any]:
    """Download/cache the faster-whisper model once on CPU before GPU fan-out.

    Uses the same Hugging Face ``cache_dir`` layout as ``WhisperModel(...,
    download_root=MODEL_DIR)``, so GPU containers just hit the cache instead
    of racing to download the same weights concurrently.
    """
    import time

    from faster_whisper.utils import download_model

    started = time.perf_counter()
    os.makedirs(MODEL_DIR, exist_ok=True)
    model_name = os.environ.get("LECTURESEARCH_WHISPER_MODEL", GPU_WHISPER_MODEL)
    path = download_model(model_name, cache_dir=MODEL_DIR)
    model_volume.commit()
    return {
        "model": model_name,
        "path": str(path),
        "seconds": time.perf_counter() - started,
    }


@app.cls(
    image=gpu_image,
    gpu=GPU_TYPE,
    volumes={
        AUDIO_MOUNT: audio_volume,
        MODEL_MOUNT: model_volume,
    },
    max_containers=MAX_GPU_CONTAINERS,
    timeout=GPU_TIMEOUT_SECONDS,
)
class TranscribeGPU:
    """Autoscaling GPU pool that only runs faster-whisper."""

    @modal.enter()
    def load_model(self) -> None:
        import time

        from faster_whisper import BatchedInferencePipeline, WhisperModel

        starts = time.perf_counter()
        os.makedirs(MODEL_DIR, exist_ok=True)
        model_name = os.environ.get("LECTURESEARCH_WHISPER_MODEL", GPU_WHISPER_MODEL)
        compute_type = os.environ.get(
            "LECTURESEARCH_WHISPER_COMPUTE_TYPE", "float16"
        )
        print(
            f"Loading faster-whisper model={model_name} compute_type={compute_type} "
            f"from {MODEL_DIR}...",
            flush=True,
        )
        self.model_name = model_name
        cached = os.path.isdir(MODEL_DIR) and any(Path(MODEL_DIR).glob("models--*"))
        self.model = WhisperModel(
            model_name,
            device="cuda",
            compute_type=compute_type,
            download_root=MODEL_DIR,
            local_files_only=cached,
        )
        self.batched_model = BatchedInferencePipeline(model=self.model)
        self.model_load_seconds = time.perf_counter() - starts
        # Persist downloaded weights in the shared cache Volume for other
        # GPU containers / future runs.
        model_volume.commit()
        print(
            f"Loaded {model_name} in {self.model_load_seconds:.2f}s",
            flush=True,
        )

    @modal.method()
    def transcribe(
        self, audio_path: str, language: Optional[str] = "en"
    ) -> dict[str, Any]:
        import time

        # A CPU container may have committed the audio after this GPU container
        # mounted the Volume, so refresh the view before reading.
        audio_volume.reload()
        if not os.path.exists(audio_path):
            raise FileNotFoundError(f"Audio file not found on Volume: {audio_path}")

        batch_size = max(
            1, int(os.environ.get("LECTURESEARCH_WHISPER_BATCH_SIZE", "16") or 16)
        )
        beam_size = max(
            1, int(os.environ.get("LECTURESEARCH_WHISPER_BEAM_SIZE", "5") or 5)
        )

        started = time.perf_counter()
        segments_iter, info = self.batched_model.transcribe(
            audio_path,
            language=language,
            beam_size=beam_size,
            batch_size=batch_size,
        )
        segments: list[dict[str, Any]] = []
        for segment in segments_iter:
            text = str(segment.text or "").strip()
            if not text:
                continue
            segments.append(
                {
                    "start": float(segment.start or 0.0),
                    "end": float(segment.end) if segment.end is not None else None,
                    "text": text,
                }
            )
        inference_seconds = time.perf_counter() - started
        text = " ".join(segment["text"] for segment in segments).strip()
        duration = getattr(info, "duration", None)
        return {
            "provider": "gpu",
            "model": self.model_name,
            "segments": segments,
            "text": text,
            "language": getattr(info, "language", None),
            "duration": float(duration) if duration is not None else None,
            "timings": {
                "model_load": self.model_load_seconds,
                "inference": inference_seconds,
            },
            "device": "cuda",
        }


# ---------------------------------------------------------------------------
# CPU worker helpers
# ---------------------------------------------------------------------------

_TYPESENSE_CLIENT: Any = None


def _get_typesense_client() -> Any:
    """Create and cache a Typesense client inside a CPU container."""
    global _TYPESENSE_CLIENT
    if _TYPESENSE_CLIENT is None:
        from transcription_pipeline.audio.search_index import (
            ensure_collections,
            make_client,
        )

        client = make_client()
        ensure_collections(client)
        _TYPESENSE_CLIENT = client
    return _TYPESENSE_CLIENT


def _fallback_metadata(task: dict[str, Any]) -> dict[str, Any]:
    return {
        "video_id": task.get("video_id"),
        "title": task.get("title") or None,
        "channel": None,
        "channel_id": None,
        "channel_url": None,
        "upload_date": None,
        "duration_seconds": None,
        "webpage_url": task.get("url"),
        "thumbnail_url": None,
        "view_count": None,
        "like_count": None,
        "comment_count": None,
        "description": "",
        "chapters": [],
        "source_url": task.get("source_url"),
        "playlist_ids": list(task.get("playlist_ids") or []),
        "playlist_titles": list(task.get("playlist_titles") or []),
    }


def _result_from_payload(payload: dict[str, Any]):
    from transcription_pipeline.audio.transcribers import (
        TranscriptResult,
        TranscriptSegment,
    )

    segments: list[TranscriptSegment] = []
    for raw in payload.get("segments") or []:
        end = raw.get("end")
        segments.append(
            TranscriptSegment(
                start=float(raw.get("start") or 0.0),
                end=float(end) if end is not None else None,
                text=str(raw.get("text") or "").strip(),
            )
        )
    duration = payload.get("duration")
    return TranscriptResult(
        provider=str(payload.get("provider") or "gpu"),
        model=str(payload.get("model") or "unknown"),
        segments=segments,
        text=str(payload.get("text") or "").strip(),
        language=payload.get("language"),
        duration=float(duration) if duration is not None else None,
        extra={"timings": payload.get("timings") or {}},
    )


def _log_gpu_timings(result: Any, timings: dict[str, float]) -> None:
    gpu_timings = result.extra.get("timings") or {}
    model_download = gpu_timings.get("model_download")
    if model_download is not None:
        timings["gpu_model_download"] = float(model_download)
        print(f"    gpu model download: {model_download:.2f}s", flush=True)
    model_load = gpu_timings.get("model_load")
    if model_load is not None:
        timings["gpu_model_load"] = float(model_load)
        print(f"    gpu model load: {model_load:.2f}s", flush=True)
    inference = gpu_timings.get("inference")
    if inference is not None:
        timings["gpu_inference"] = float(inference)
        print(
            f"    gpu inference: {inference:.2f}s ({len(result.segments)} segments)",
            flush=True,
        )


def _index_log_file(log_path: Path) -> tuple[bool, dict[str, Any]]:
    """Index one log file; returns (success, summary-or-error)."""
    import time

    from transcription_pipeline.audio.search_index import (
        index_parsed_log,
        parse_video_log_text,
    )

    started = time.perf_counter()
    try:
        read_started = time.perf_counter()
        raw_text = log_path.read_text(encoding="utf-8", errors="replace")
        read_seconds = time.perf_counter() - read_started
        parse_started = time.perf_counter()
        parsed = parse_video_log_text(raw_text, log_path)
        parse_seconds = time.perf_counter() - parse_started
        summary = index_parsed_log(
            _get_typesense_client(), parsed, source="auto", replace=True
        )
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        print(
            f"    ERROR indexing {log_path.name} into Typesense: {message}",
            flush=True,
        )
        return False, {"error": message}

    timings = summary["timings"]
    typesense_seconds = (
        timings["delete_segments"]
        + timings["import_videos"]
        + timings["import_segments"]
    )
    provider = summary["transcript_source"] or "no transcript"
    print(
        f"    indexed {summary['segments']} segment(s) into Typesense ({provider}) "
        f"in {(time.perf_counter() - started) * 1000:.1f}ms "
        f"(read {read_seconds * 1000:.2f}ms, parse {parse_seconds * 1000:.2f}ms, "
        f"build {timings['build'] * 1000:.2f}ms, "
        f"typesense {typesense_seconds * 1000:.1f}ms)",
        flush=True,
    )
    return True, summary


# ---------------------------------------------------------------------------
# CPU worker: download -> convert -> GPU transcribe -> log -> index
# ---------------------------------------------------------------------------


@app.function(
    image=cpu_image,
    volumes={
        AUDIO_MOUNT: audio_volume,
        LOGS_MOUNT: logs_volume,
    },
    max_containers=MAX_CPU_CONTAINERS,
    timeout=CPU_TIMEOUT_SECONDS,
)
def process_video(task: dict[str, Any]) -> dict[str, Any]:
    """Run the non-GPU steps for one video and call the GPU pool only for ASR."""
    import shutil
    import tempfile
    import time

    from transcription_pipeline.audio.audio_utils import convert_to_mp3
    from transcription_pipeline.audio.log_writer import (
        log_filename,
        render_video_log,
        write_video_log,
    )
    from transcription_pipeline.youtube import build_video_metadata, download_video_audio

    video_id = str(task["video_id"])
    model_name = str(task.get("model") or GPU_WHISPER_MODEL)
    language = task.get("language")
    should_index = bool(task.get("index"))
    skip_existing = bool(task.get("skip_existing"))
    models = {"gpu": model_name}
    log_path = Path(LOGS_MOUNT) / log_filename(video_id)

    # Refresh the logs Volume in case another CPU container wrote a new log
    # while this container was warm.
    try:
        logs_volume.reload()
    except Exception:
        pass

    if skip_existing and log_path.exists():
        print(
            f"{video_id}: already transcribed; "
            f"{'indexing existing log' if should_index else 'skipping'}",
            flush=True,
        )
        if not should_index:
            return {
                "video_id": video_id,
                "status": "ok",
                "skipped": True,
                "log_path": str(log_path),
            }
        indexed, index_info = _index_log_file(log_path)
        return {
            "video_id": video_id,
            "status": "ok" if indexed else "error",
            "skipped": True,
            "indexed": indexed,
            "segments": int(index_info.get("segments") or 0),
            "log_path": str(log_path),
            **({} if indexed else {"error": index_info.get("error")}),
        }

    video_started = time.perf_counter()
    timings: dict[str, float] = {}
    errors: dict[str, str] = {}
    results: dict[str, Any] = {}

    def finalize(metadata: dict[str, Any]) -> dict[str, Any]:
        timings["total"] = time.perf_counter() - video_started
        content = render_video_log(
            metadata=metadata,
            results=results,
            errors=errors,
            mode="gpu",
            models=models,
            timings=timings,
        )
        write_started = time.perf_counter()
        written_path = write_video_log(LOGS_MOUNT, video_id, content)
        write_seconds = time.perf_counter() - write_started
        print(f"    wrote {written_path} in {write_seconds * 1000:.2f}ms", flush=True)
        try:
            logs_volume.commit()
        except Exception as exc:
            print(f"    WARNING: could not commit logs Volume: {exc}", flush=True)

        index_ok = True
        indexed = False
        index_segments = 0
        index_error = None
        if should_index:
            if results:
                index_ok, index_info = _index_log_file(written_path)
                indexed = index_ok
                index_segments = int(index_info.get("segments") or 0)
                if not index_ok:
                    index_error = index_info.get("error")
            else:
                print(
                    "    skipping Typesense indexing (no transcript was produced)",
                    flush=True,
                )
        ok = not errors and index_ok
        print(
            f"    total for video: {time.perf_counter() - video_started:.2f}s",
            flush=True,
        )
        return {
            "video_id": video_id,
            "title": metadata.get("title"),
            "status": "ok" if ok else "error",
            "segments": len(results.get("gpu").segments) if results else 0,
            "indexed": indexed,
            "index_segments": index_segments,
            "log_path": str(written_path),
            "timings": timings,
            "errors": dict(errors),
            **({"index_error": index_error} if index_error else {}),
        }

    with tempfile.TemporaryDirectory(prefix="lecturesearch_modal_") as workdir:
        download_started = time.perf_counter()
        try:
            info, downloaded_audio = download_video_audio(
                str(task["url"]), workdir
            )
        except Exception as exc:
            timings["download_audio"] = time.perf_counter() - download_started
            message = f"download failed: {type(exc).__name__}: {exc}"
            errors["gpu"] = message
            print(f"    ERROR: {message}", flush=True)
            return finalize(_fallback_metadata(task))
        timings["download_audio"] = time.perf_counter() - download_started
        print(f"    downloaded audio: {timings['download_audio']:.2f}s", flush=True)

        metadata = build_video_metadata(
            info,
            source_url=task.get("source_url"),
            playlist_ids=task.get("playlist_ids"),
            playlist_titles=task.get("playlist_titles"),
        )
        print(f"    title: {metadata.get('title') or '(untitled)'}", flush=True)

        local_audio = os.path.join(workdir, "audio.mp3")
        convert_started = time.perf_counter()
        try:
            convert_to_mp3(downloaded_audio, local_audio)
        except Exception as exc:
            timings["convert_audio"] = time.perf_counter() - convert_started
            message = f"audio conversion failed: {type(exc).__name__}: {exc}"
            errors["gpu"] = message
            print(f"    ERROR: {message}", flush=True)
            return finalize(metadata)
        timings["convert_audio"] = time.perf_counter() - convert_started
        print(
            f"    converted audio to mp3: {timings['convert_audio']:.2f}s",
            flush=True,
        )

        remote_audio = os.path.join(
            AUDIO_MOUNT, f"{Path(log_filename(video_id)).stem}.mp3"
        )
        upload_started = time.perf_counter()
        shutil.copyfile(local_audio, remote_audio)
        audio_volume.commit()
        timings["audio_upload"] = time.perf_counter() - upload_started
        print(
            f"    handed audio to GPU Volume: {timings['audio_upload']:.2f}s",
            flush=True,
        )

        print(
            f"    transcribing with GPU faster-whisper ({model_name})...",
            flush=True,
        )
        gpu_started = time.perf_counter()
        try:
            payload = TranscribeGPU().transcribe.remote(
                remote_audio, language=language
            )
            result = _result_from_payload(payload)
            results["gpu"] = result
            _log_gpu_timings(result, timings)
            if "gpu_inference" not in timings:
                print(
                    f"    gpu transcription done in "
                    f"{time.perf_counter() - gpu_started:.2f}s "
                    f"({len(result.segments)} segments)",
                    flush=True,
                )
        except Exception as exc:
            elapsed = time.perf_counter() - gpu_started
            message = f"{type(exc).__name__}: {exc}"
            errors["gpu"] = message
            print(
                f"    ERROR (gpu) after {elapsed:.2f}s: {message}", flush=True
            )
        finally:
            try:
                os.remove(remote_audio)
            except FileNotFoundError:
                pass
            except Exception as exc:
                print(
                    f"    WARNING: could not delete {remote_audio}: {exc}",
                    flush=True,
                )
            try:
                audio_volume.commit()
            except Exception as exc:
                print(
                    f"    WARNING: could not commit audio Volume: {exc}",
                    flush=True,
                )

        return finalize(metadata)


# ---------------------------------------------------------------------------
# Local entrypoint
# ---------------------------------------------------------------------------


def _resolve_modal_typesense_secret(secret_name: str) -> modal.Secret:
    """Use a named Modal Secret, or package local TYPESENSE_* env overrides."""
    from transcription_pipeline.audio.search_index import resolve_typesense_config

    env_keys = (
        "TYPESENSE_HOST",
        "TYPESENSE_PORT",
        "TYPESENSE_PROTOCOL",
        "TYPESENSE_API_KEY",
    )
    if any(os.environ.get(key) for key in env_keys):
        port_raw = os.environ.get("TYPESENSE_PORT")
        config = resolve_typesense_config(
            host=os.environ.get("TYPESENSE_HOST"),
            port=int(port_raw) if port_raw else None,
            protocol=os.environ.get("TYPESENSE_PROTOCOL"),
            api_key=os.environ.get("TYPESENSE_API_KEY"),
        )
        return modal.Secret.from_dict(
            {
                "TYPESENSE_HOST": config["host"],
                "TYPESENSE_PORT": str(config["port"]),
                "TYPESENSE_PROTOCOL": config["protocol"],
                "TYPESENSE_API_KEY": config["api_key"],
            }
        )
    return modal.Secret.from_name(secret_name)


@app.local_entrypoint()
def main(
    url: str,
    limit: int = 0,
    language: str = "en",
    skip_existing: bool = False,
    index: bool = True,
    wait: bool = False,
    typesense_secret: str = TYPESENSE_SECRET_NAME,
) -> None:
    from transcription_pipeline.youtube import resolve_videos

    if limit < 0:
        raise SystemExit("--limit must be >= 0 (0 means no limit)")

    normalized_language = language.strip().lower()
    if normalized_language in ("", "auto", "none"):
        language_value: Optional[str] = None
    else:
        language_value = normalized_language

    videos = resolve_videos(url, limit=limit or None)
    if not videos:
        raise SystemExit(f"No videos found at {url}")

    # Pre-download the model once on a CPU container (using the GPU image)
    # so GPU cold starts only load cached weights.
    model_info = ensure_model.remote()
    print(
        f"Model ready: {model_info.get('model')} "
        f"(cache prep {float(model_info.get('seconds') or 0.0):.2f}s)",
        flush=True,
    )

    tasks = [
        {
            "video_id": ref.video_id,
            "url": ref.url,
            "title": ref.title,
            "playlist_ids": list(ref.playlist_ids),
            "playlist_titles": list(ref.playlist_titles),
            "source_url": url,
            "language": language_value,
            "index": index,
            "skip_existing": skip_existing,
            "model": WHISPER_MODEL,
        }
        for ref in videos
    ]

    target = process_video
    if index:
        secret = _resolve_modal_typesense_secret(typesense_secret)
        target = process_video.with_options(
            secrets=[secret],
            volumes={
                AUDIO_MOUNT: audio_volume,
                LOGS_MOUNT: logs_volume,
            },
        )

    print(
        f"Resolved {len(tasks)} video(s) from {url} | "
        f"gpu={GPU_TYPE} model={WHISPER_MODEL} "
        f"max_gpu_containers={MAX_GPU_CONTAINERS} "
        f"max_cpu_containers={MAX_CPU_CONTAINERS} | index={index}",
        flush=True,
    )

    if wait:
        results = list(target.map(tasks))
        failures = 0
        for index_num, result in enumerate(results, 1):
            status = result.get("status", "unknown")
            if status != "ok":
                failures += 1
            detail = ""
            if result.get("skipped"):
                detail = " (skipped; existing log)"
            elif result.get("segments") is not None:
                detail = f" ({result.get('segments', 0)} segments"
                if result.get("indexed"):
                    detail += f", {result.get('index_segments', 0)} indexed"
                detail += ")"
            print(
                f"[{index_num}/{len(results)}] {result.get('video_id')}: "
                f"{status}{detail}",
                flush=True,
            )
            if result.get("errors"):
                for provider, message in result["errors"].items():
                    print(f"    {provider}: {message}", flush=True)
            if result.get("index_error"):
                print(f"    index: {result['index_error']}", flush=True)
        print(
            f"Done: {len(results) - failures} succeeded, {failures} failed",
            flush=True,
        )
        if failures:
            raise SystemExit(1)
        return

    target.spawn_map(tasks)
    print(
        f"Spawned {len(tasks)} video(s). Use `modal run --detach ...` so this "
        "batch keeps running after the local process exits.",
        flush=True,
    )
    print(
        f"Logs are persisted in Modal Volume `{logs_volume.name}` under "
        f"`{LOGS_MOUNT}` (download with: modal volume get lecturesearch-logs "
        "/ ./logs).",
        flush=True,
    )
