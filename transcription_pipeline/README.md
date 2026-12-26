# Video Transcription Pipeline

## CLI: Transcribe a YouTube video, playlist, or channel

`transcription_pipeline` is a CLI tool that takes a YouTube video, playlist, or channel URL and writes one `.log` file per video. Each log file contains the video metadata (video id, title, channel name/id, video length, upload date, description, chapter timestamps, etc.) followed by the timestamped transcript segments.

Two transcription modes are supported:

* `local` — MLX Whisper running locally on Apple Silicon with [`mlx-community/whisper-large-v3-turbo`](https://huggingface.co/mlx-community/whisper-large-v3-turbo)
* `openrouter` — OpenRouter's audio transcription endpoint (`POST https://openrouter.ai/api/v1/audio/transcriptions`) with [`openai/whisper-large-v3-turbo`](https://openrouter.ai/openai/whisper-large-v3-turbo)
* `both` (default) — run both and include both transcripts in the video's log file

### Setup

Requires macOS on Apple Silicon and `ffmpeg`/`ffprobe` on PATH (e.g. `brew install ffmpeg`). From the repository root:

```sh
python3 -m venv transcription_pipeline/.venv
transcription_pipeline/.venv/bin/pip3 install -r transcription_pipeline/requirements.txt
```

OpenRouter mode needs an API key. It is read at runtime from the `OPENROUTER_API_KEY` environment variable, or (if not set) from an `export OPENROUTER_API_KEY="..."` line in `~/.zshrc`, `~/.bashrc`, `~/.zprofile`, or `~/.profile`. The key is never hardcoded or written to logs.

### Usage

```sh
# Single video (both modes)
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline "https://www.youtube.com/watch?v=HtSuA80QTyo"

# Playlist, first 5 videos only, OpenRouter only
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline "https://www.youtube.com/playlist?list=..." --mode openrouter --limit 5

# Channel, local MLX only
transcription_pipeline/.venv/bin/python3 -m transcription_pipeline "https://www.youtube.com/@mitocw/videos" --mode local --limit 2
```

Options:

* `--mode {local,openrouter,both}` — transcription mode(s) to run (default: `both`)
* `--output-dir DIR` — directory for per-video log files (default: `transcription_pipeline/logs`)
* `--language CODE` — ISO-639-1 language code passed to Whisper (default: `en`; use `auto` to let Whisper detect)
* `--limit N` — only process the first N videos of a playlist/channel
* `--skip-existing` — skip videos whose log file already exists in the output directory

### Output

One log file per video is written to `<output-dir>/<video_id>.log`:

```
================================================================================
LectureSearch transcription log
================================================================================
generated_at: 2026-12-26T07:44:18Z
mode: both

[VIDEO METADATA]
video_id: jNQXAC9IVRw
title: Me at the zoo
channel: jawed
channel_id: UC4QobU6STFB0P71PMvOGN5A
channel_url: https://www.youtube.com/channel/UC4QobU6STFB0P71PMvOGN5A
upload_date: 2005-04-24
duration: 00:00:19 (19 seconds)
webpage_url: https://www.youtube.com/watch?v=jNQXAC9IVRw
thumbnail_url: ...
view_count: ...
like_count: ...
comment_count: ...
source_url: https://www.youtube.com/watch?v=jNQXAC9IVRw
description:
  ...
chapters:
  [00:00:00 --> 00:00:05] Intro
  [00:00:05 --> 00:00:17] The cool thing
  [00:00:17 --> 00:00:19] End

[TRANSCRIPTION: LOCAL (MLX Whisper)]
model: mlx-community/whisper-large-v3-turbo
status: ok
language: en
segments: 4
[00:00:00.000 --> 00:00:04.000] Alright, so here we are, one of the elephants.
...

[TRANSCRIPTION: OPENROUTER]
model: openai/whisper-large-v3-turbo
status: ok
language: en
audio_duration: 00:00:19.005
segments: 1
cost_usd: 0.00006329
billed_audio_seconds: 19.00
[00:00:01.360 --> 00:00:19.000] Alright, so here we are, one of the elephants. ...

[TIMINGS]
download_audio_seconds: 0.482
convert_audio_seconds: 0.061
local_model_download_seconds: 0.030
local_model_load_seconds: 0.180
local_inference_seconds: 1.204
openrouter_chunking_seconds: 0.004
openrouter_request_seconds: 0.812
total_seconds: 2.783
```

The CLI also prints a timing line for each high-level step to stdout as it runs (URL resolution, audio download, audio conversion, local model download/cache check, local model load, local inference, OpenRouter audio chunking, OpenRouter request, log write, and total time per video).

Notes:

* Audio is downloaded with yt-dlp, converted to 16 kHz mono MP3 (48 kbps) with ffmpeg, and deleted after transcription.
* OpenRouter limits uploads to 25 MB, so audio longer than 60 minutes is split into chunks. Chunks are transcribed in parallel with a `ThreadPoolExecutor` (up to 4 concurrent requests) and merged in order, with timestamps shifted back onto the full video timeline.
* The first local run downloads the MLX Whisper model (~1.6 GB) from Hugging Face (cached in `~/.cache/huggingface`).
* If a stage fails, the error is recorded in that video's log file and the CLI continues with the remaining videos (exit code is non-zero if any video failed).

## Overview
* Will be implemented as an Airflow DAG pipeline deployed as a Docker container:
  * Transcribes via [fasterwhisper](https://github.com/SYSTRAN/faster-whisper)
  * Generates embeddings via encoder model (e.g. sentence-transformers (SBERT), ModernBert, local LLM that can fit on GPU worker (e.g. Qwen3), or embeddings APIs from Gemini, Cohere, etc.)
    * [MTEB Leaderboard](https://huggingface.co/spaces/mteb/leaderboard)
  * Writes to [local Parquet files / Polars dataframes](https://minimaxir.com/2025/02/embeddings-parquet/) or local/remote vector database (Postgres: pgvector)
  * Get working locally on PC with local Polars dataframes, sentence-transformers models or Qwen3 embeddings models, and faster-whisper model -> use remote Postgres database -> deploy to GPU worker
 
## Video Transcription
* We could use Google Cloud's or AWS's managed STT services, but that is much more expensive.
  * Google Cloud: $.009 per 15 secs; .009 * (3600*24/15) = $51.84 per hour of video
  * Fly GPU A100 (40GB) pricing: $2.50 per hour
  * ~20.74x cheaper to run on GPU cloud!
  * Based on the benchmarks for [`insanely-fast-whisper`](https://github.com/Vaibhavs10/insanely-fast-whisper?tab=readme-ov-file), via batching and fp16 and bettertransformer framework, we can transcribe at 30x realtime.
  * That means we can transcribe 30(60) = 1800 mins of audio in an hour or for $2.50. That means ~30 videos of 1 hr lectures transcribed at $2.50. Even if this is an optimistic estimate, that's significantly cheaper than any managed service. 
* whisper-large-v3 is the go-to model right now, but we should also look into the [new nvidia parakeet model](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3)
  
## Installing Nvidia Drivers and CUDA on Ubuntu PC

Was a huge pain in the ass to download Nvidia drivers on my Ubuntu PC; I've lost count on how many times I've had to restart and reboot in recovery mode:

* Had to download nvidia-driver-525
  * By default, Ubuntu will download the one with -server. This is not correct, there is no GUI support for this! The same goes for the -open driver as well.
  * Initially tried downloading nvidia-driver-535; that didn't work
  * Also had to [disable nouveau drivers](https://askubuntu.com/questions/841876/how-to-disable-nouveau-kernel-driver) before installing and rebooting
  * Very useful [reference](https://gist.github.com/MihailCosmin/affa6b1b71b43787e9228c25fe15aeba) for all the installation and cleanup commands
  * Maybe I'll try upgrading drivers to nvidia-driver-545 somewhere down the line
* Installing CUDA was quite simple
  * Followed [instructions on Nvidia site](https://developer.nvidia.com/cuda-downloads?target_os=Linux&target_arch=x86_64&Distribution=Ubuntu&target_version=20.04&target_type=deb_local)
  * Had to be careful to download right CUDA version (12.0.1) for nvidia-driver-525

Even installing these packages for the Dockerfile from a base Ubuntu image on Fly.io GPU servers was a bit of a pain (not as much as installing them locally though).

## Ideas

* If we decide to use GPUs for the Kubernetes workers, we can run [this Whisper model code](https://github.com/Vaibhavs10/insanely-fast-whisper) on a GPU worker
* [Kubernetes Parallel Processing Via Work Queue](https://kubernetes.io/docs/tasks/job/fine-parallel-processing-work-queue/)
* [Fly.io Async Workers](https://fly.io/blog/python-async-workers-on-fly-machines/)
* [Pinterest Async Computing Platform](https://medium.com/pinterest-engineering/pacer-pinterests-new-generation-of-asynchronous-computing-platform-5c338a15d2a0)
* [Example System Design of Audio Transcription](https://blog.salad.com/whisper-large-v2-benchmark/)
* [Song Lyric Extraction via Whisper and Spleeter](https://www.digitalocean.com/community/tutorials/how-to-make-karaoke-videos-using-whisper-and-spleeter-ai-tools)
* [Paperspace Notebooks](https://www.paperspace.com/notebooks) to try out GPU code for free
