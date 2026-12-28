"""YouTube URL resolution, audio download, and metadata extraction via yt-dlp."""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence
from urllib.parse import parse_qs, urlparse

import yt_dlp


class _QuietYtDlpLogger:
    """Swallow yt-dlp's console output; errors surface as exceptions instead."""

    def debug(self, message: str) -> None:
        pass

    def warning(self, message: str) -> None:
        pass

    def error(self, message: str) -> None:
        pass


_YTDLP_LOGGER = _QuietYtDlpLogger()

# Matches chapter lines in a YouTube description such as:
#   "0:00 Intro", "0:00 - Intro", "(0:00) Intro", "[00:00] Intro", "1:02:03 Topic"
_CHAPTER_LINE_RE = re.compile(
    r"^\s*[\(\[]?((?:\d{1,2}:)?\d{1,2}:\d{2})[\)\]]?(?:\s*[-–—:|]\s*|\s+)(.*\S)\s*$"
)


@dataclass
class VideoRef:
    """Lightweight reference to a video found in a video/playlist/channel URL."""

    video_id: str
    url: str
    title: str = ""
    playlist_ids: list[str] = field(default_factory=list)
    playlist_titles: list[str] = field(default_factory=list)


def _extract_youtube_list_id(url: str) -> Optional[str]:
    """Return the ``list=`` query parameter of a YouTube URL, if present."""
    try:
        values = parse_qs(urlparse(url).query).get("list")
    except ValueError:
        return None
    if values and values[0]:
        return values[0]
    return None


def resolve_videos(url: str, limit: Optional[int] = None) -> list[VideoRef]:
    """Return the ordered list of videos referenced by a video, playlist, or channel URL.

    Uses yt-dlp's flat playlist extraction so playlists/channels resolve quickly
    without downloading anything. ``limit`` caps how many playlist/channel
    entries yt-dlp fetches. Each video carries the playlist id/title context it
    was resolved from (when the URL was a playlist).
    """
    return _resolve_videos(url, limit=limit)


def _resolve_videos(
    url: str,
    limit: Optional[int] = None,
    playlist_ids: Sequence[str] = (),
    playlist_titles: Sequence[str] = (),
) -> list[VideoRef]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "logger": _YTDLP_LOGGER,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "ignoreerrors": True,
    }
    if limit is not None:
        opts["playlistend"] = max(0, int(limit))
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)

    if not info:
        raise RuntimeError(f"yt-dlp could not resolve URL: {url}")

    current_ids = list(playlist_ids)
    current_titles = list(playlist_titles)

    entries = info.get("entries")
    if entries is None:
        video_id = info.get("id")
        if not video_id:
            raise RuntimeError(f"yt-dlp returned no video id for URL: {url}")
        return [
            VideoRef(
                video_id=str(video_id),
                url=info.get("webpage_url") or url,
                title=info.get("title") or "",
                playlist_ids=current_ids,
                playlist_titles=current_titles,
            )
        ]

    # Top-level playlist URL: record its id + title for every video inside.
    list_id = _extract_youtube_list_id(url)
    is_playlist_path = urlparse(url).path.rstrip("/").startswith("/playlist")
    if list_id or is_playlist_path:
        playlist_id = list_id or str(info.get("id") or "")
        playlist_title = str(info.get("title") or "")
        if playlist_id and playlist_id not in current_ids:
            current_ids.append(playlist_id)
            current_titles.append(playlist_title)

    videos: list[VideoRef] = []
    seen: set[str] = set()

    def add_entry(entry: dict[str, Any]) -> None:
        if not entry:
            return
        # Some channels/playlists nest other playlists; flatten them recursively.
        if entry.get("_type") == "playlist":
            nested_url = entry.get("url") or entry.get("webpage_url")
            if nested_url:
                nested_ids = list(current_ids)
                nested_titles = list(current_titles)
                nested_playlist_id = _extract_youtube_list_id(str(nested_url)) or str(
                    entry.get("id") or ""
                )
                nested_playlist_title = str(entry.get("title") or "")
                if nested_playlist_id and nested_playlist_id not in nested_ids:
                    nested_ids.append(nested_playlist_id)
                    nested_titles.append(nested_playlist_title)
                for nested in _resolve_videos(
                    str(nested_url),
                    limit=limit,
                    playlist_ids=nested_ids,
                    playlist_titles=nested_titles,
                ):
                    if nested.video_id not in seen:
                        seen.add(nested.video_id)
                        videos.append(nested)
            return

        video_id = entry.get("id")
        if not video_id:
            return
        video_id = str(video_id)
        if video_id in seen:
            return
        seen.add(video_id)

        video_url = entry.get("webpage_url") or entry.get("url") or ""
        if not str(video_url).startswith(("http://", "https://")):
            video_url = f"https://www.youtube.com/watch?v={video_id}"
        videos.append(
            VideoRef(
                video_id=video_id,
                url=str(video_url),
                title=entry.get("title") or "",
                playlist_ids=current_ids,
                playlist_titles=current_titles,
            )
        )

    for entry in entries:
        add_entry(entry)

    return videos


def download_video_audio(
    video_url: str, workdir: str, attempts: int = 3
) -> tuple[dict[str, Any], str]:
    """Download the best audio track for one video.

    Retries transient failures (e.g. YouTube occasionally returning HTTP 403 on
    a freshly extracted audio URL). Returns (yt-dlp info dict, path to the
    downloaded audio file).
    """
    os.makedirs(workdir, exist_ok=True)
    opts = {
        "format": "bestaudio/best",
        "outtmpl": os.path.join(workdir, "%(id)s.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "logger": _YTDLP_LOGGER,
        "noprogress": True,
        "noplaylist": True,
        "retries": 3,
        "fragment_retries": 3,
        "socket_timeout": 30,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info: Optional[dict[str, Any]] = None
        for attempt in range(1, attempts + 1):
            try:
                info = ydl.extract_info(video_url, download=True)
                break
            except yt_dlp.utils.DownloadError:
                if attempt == attempts:
                    raise
                time.sleep(2 * attempt)

        if not info:
            raise RuntimeError(f"yt-dlp could not download video: {video_url}")

        audio_path: Optional[str] = None
        requested = info.get("requested_downloads") or []
        if requested and requested[0].get("filepath"):
            audio_path = requested[0]["filepath"]
        if not audio_path or not os.path.exists(audio_path):
            candidate = ydl.prepare_filename(info)
            if os.path.exists(candidate):
                audio_path = candidate
        if not audio_path or not os.path.exists(audio_path):
            raise RuntimeError(f"Downloaded audio file not found for video: {video_url}")

        return info, audio_path


def _timestamp_to_seconds(timestamp: str) -> float:
    seconds = 0
    for part in timestamp.split(":"):
        seconds = seconds * 60 + int(part)
    return float(seconds)


def _parse_chapters_from_description(
    description: str, duration: Optional[float]
) -> list[dict[str, Any]]:
    """Fallback chapter extraction for descriptions that list timestamped chapters."""
    chapters: list[dict[str, Any]] = []
    for line in description.splitlines():
        match = _CHAPTER_LINE_RE.match(line)
        if not match:
            continue
        chapters.append(
            {
                "start": _timestamp_to_seconds(match.group(1)),
                "end": None,
                "title": match.group(2).strip(),
            }
        )
    chapters.sort(key=lambda chapter: chapter["start"])
    for index, chapter in enumerate(chapters):
        if index + 1 < len(chapters):
            chapter["end"] = chapters[index + 1]["start"]
        elif duration is not None:
            chapter["end"] = float(duration)
    return chapters


def extract_chapters(info: dict[str, Any]) -> list[dict[str, Any]]:
    """Return normalized chapters ([{start, end, title}, ...]) for a video.

    Prefers the chapters yt-dlp extracts from YouTube, falling back to
    timestamped lines in the video description.
    """
    chapters: list[dict[str, Any]] = []
    for chapter in info.get("chapters") or []:
        start = chapter.get("start_time", chapter.get("start"))
        if start is None:
            continue
        end = chapter.get("end_time", chapter.get("end"))
        chapters.append(
            {
                "start": float(start),
                "end": float(end) if end is not None else None,
                "title": str(chapter.get("title") or "").strip(),
            }
        )

    if not chapters:
        description = info.get("description") or ""
        chapters = _parse_chapters_from_description(description, info.get("duration"))

    chapters.sort(key=lambda chapter: chapter["start"])
    return chapters


def build_video_metadata(
    info: dict[str, Any],
    source_url: Optional[str] = None,
    playlist_ids: Optional[Sequence[str]] = None,
    playlist_titles: Optional[Sequence[str]] = None,
) -> dict[str, Any]:
    """Build the normalized metadata dictionary written to each video log file."""
    upload_date_raw = info.get("upload_date")
    upload_date = upload_date_raw
    if upload_date_raw and re.fullmatch(r"\d{8}", str(upload_date_raw)):
        upload_date = (
            f"{str(upload_date_raw)[:4]}-{str(upload_date_raw)[4:6]}-"
            f"{str(upload_date_raw)[6:]}"
        )

    pids = [str(pid) for pid in (playlist_ids or []) if pid]
    ptitles = [str(title) for title in (playlist_titles or [])]
    info_playlist_id = info.get("playlist_id")
    if info_playlist_id and str(info_playlist_id) not in pids:
        pids.append(str(info_playlist_id))
        ptitles.append(str(info.get("playlist_title") or ""))
    while len(ptitles) < len(pids):
        ptitles.append("")
    ptitles = ptitles[: len(pids)]

    duration = info.get("duration")
    return {
        "video_id": info.get("id"),
        "title": info.get("title"),
        "channel": info.get("channel") or info.get("uploader"),
        "channel_id": info.get("channel_id") or info.get("uploader_id"),
        "channel_url": info.get("channel_url") or info.get("uploader_url"),
        "upload_date": upload_date,
        "duration_seconds": float(duration) if duration is not None else None,
        "webpage_url": info.get("webpage_url"),
        "thumbnail_url": info.get("thumbnail"),
        "view_count": info.get("view_count"),
        "like_count": info.get("like_count"),
        "comment_count": info.get("comment_count"),
        "description": info.get("description") or "",
        "chapters": extract_chapters(info),
        "source_url": source_url,
        "playlist_ids": pids,
        "playlist_titles": ptitles,
    }
