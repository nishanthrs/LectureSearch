"""LectureSearch transcription pipeline.

CLI tool that downloads YouTube videos (single video, playlist, or channel),
transcribes their audio with local MLX Whisper and/or OpenRouter's Whisper
endpoint, and writes one transcription log file per video.
"""
