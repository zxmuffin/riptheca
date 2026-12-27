"""yt-dlp based resolver for standard YouTube URLs."""

from __future__ import annotations

import json
import logging
import re
import subprocess
from pathlib import Path
from typing import List, Optional

from core import thumbnails
from core.interfaces import IConfig, IResolver
from core.models import DownloadJob, DownloadMode, ReleaseGroup, ReleaseType
from infra import ytdlp_cli
from infra.binaries import binary_name
from resolvers.base import make_quality

logger = logging.getLogger(__name__)

# Channel tab titles arrive as "<Channel> - Videos"; the folder name
# should keep only the channel name.
_CHANNEL_VIDEO_SUFFIX = re.compile(r"\s+-\s+Videos?$", re.IGNORECASE)


class YTDLPResolver(IResolver):
    """Resolves YouTube URLs (videos, playlists, mixes) via yt-dlp."""

    def __init__(
        self,
        bin_dir: str = "bin",
        config: Optional[IConfig] = None,
    ) -> None:
        self.bin_dir = Path(bin_dir).resolve()
        self.ytdlp_path = str(self.bin_dir / binary_name("yt-dlp"))
        self.config = config

    def resolve(
        self,
        url: str,
        mode: DownloadMode,
        quality: str,
        *,
        video_sort: Optional[str] = None,
        context_artist: Optional[str] = None,
        release_filter: Optional[str] = None,
    ) -> List[ReleaseGroup]:
        """Resolve a URL into release groups using yt-dlp.

        ``context_artist`` and ``release_filter`` are accepted to satisfy
        the IResolver contract but ignored: flat-playlist metadata does
        not carry artist context, and the release filter applies to a YT
        Music artist catalog only (the ytmusic resolver consumes it).
        """
        args: List[str] = [
            self.ytdlp_path,
            "--dump-single-json",
            "--no-warnings",
            "--no-progress",
        ]
        args += ytdlp_cli.retry_args(self.config)
        args += ytdlp_cli.base_args(self.bin_dir)

        if "watch?v=" in url:
            args.append("--no-playlist")
        else:
            args += ["--flat-playlist", "--ignore-errors"]
            limit = self._playlist_limit(url)
            if limit:
                args += ["--playlist-end", str(limit)]

        args += self._client_arg()
        args += self._cookie_args()
        args.append(url)

        timeout = self._resolve_timeout()

        try:
            result = subprocess.run(
                args,
                capture_output=True,
                check=True,
                env=self._get_env(),
                timeout=timeout,
            )
        except subprocess.CalledProcessError as exc:
            stderr = ytdlp_cli.decode_child_output(
                exc.stderr or b""
            ).strip()
            last_line = (
                stderr.splitlines()[-1] if stderr else "unknown error"
            )
            raise RuntimeError(f"yt-dlp failed: {last_line}") from exc
        except FileNotFoundError as exc:
            raise RuntimeError(
                f"yt-dlp executable not found in {self.bin_dir}"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(
                f"yt-dlp timed out after {timeout}s for {url}"
            ) from exc

        try:
            data = json.loads(
                ytdlp_cli.decode_child_output(result.stdout)
            )
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"yt-dlp returned invalid JSON: {exc}"
            ) from exc

        if data.get("_type") == "playlist":
            groups = self._parse_playlist(
                data, mode, quality,
                is_playlist="list=" in url,
                is_channel=self._is_channel_url(url),
            )
        else:
            groups = [self._parse_single_video(data, mode, quality)]

        # Fresh objects from _parse_*; never shared, so in-place mutation is
        # safe (MIGRATION §6 invariant 2 note). Do not add model_copy() here.
        for group in groups:
            for job in group.jobs:
                job.video_sort = video_sort

        return groups

    def _parse_single_video(
        self,
        data: dict,
        mode: DownloadMode,
        quality: str,
    ) -> ReleaseGroup:
        audio_format, video_quality = make_quality(mode, quality)
        artist = (
            data.get("artist")
            or data.get("creator")
            or data.get("uploader")
            or "Unknown Artist"
        )
        year = self._extract_year(data.get("release_year"))
        thumbnail_url = self._pick_thumbnail(data)
        job = DownloadJob(
            url=data.get("webpage_url") or data.get("url", ""),
            mode=mode,
            title=data.get("title") or "Unknown Title",
            artist=artist,
            album=data.get("album"),
            album_artist=data.get("album_artist"),
            year=year,
            upload_date=data.get("upload_date"),
            track_number=data.get("track_number"),
            release_type=None,
            thumbnail_url=thumbnail_url,
            audio_format=audio_format,
            video_quality=video_quality,
        )
        return ReleaseGroup(
            type=ReleaseType.VARIOUS,
            title=(
                data.get("album")
                or data.get("title")
                or "Unknown Album"
            ),
            artist=artist,
            year=year,
            thumbnail_url=thumbnail_url,
            jobs=[job],
        )

    @staticmethod
    def _is_track_url(url: str) -> bool:
        """True unless url is a known non-track channel/playlist/browse."""
        low = url.lower()
        markers = (
            "browse/",
            "/channel/",
            "/playlist?",
            "/user/",
            "/c/",
            "/@",
        )
        return not any(marker in low for marker in markers)

    @staticmethod
    def _is_channel_url(url: str) -> bool:
        """True for a YouTube channel page URL (not a playlist)."""
        low = url.lower()
        return any(
            marker in low
            for marker in ("/@", "/channel/", "/c/", "/user/")
        )

    def _parse_playlist(
        self,
        data: dict,
        mode: DownloadMode,
        quality: str,
        *,
        is_playlist: bool = False,
        is_channel: bool = False,
    ) -> List[ReleaseGroup]:
        audio_format, video_quality = make_quality(mode, quality)
        playlist_title = data.get("title") or "Unknown Album"
        if is_channel:
            stripped = _CHANNEL_VIDEO_SUFFIX.sub(
                "", playlist_title
            ).strip()
            if stripped:
                playlist_title = stripped
        playlist_artist = (
            data.get("uploader")
            or data.get("channel")
            or "Unknown Artist"
        )
        playlist_thumbnail = self._pick_thumbnail(data)

        jobs: List[DownloadJob] = []
        entries = data.get("entries") or []
        for entry in entries:
            if not entry:
                continue
            raw_url = entry.get("url")
            video_id = entry.get("id")
            if raw_url and raw_url.startswith("http"):
                if not self._is_track_url(raw_url):
                    logger.warning(
                        "Skipping non-track URL from playlist: %s",
                        raw_url,
                    )
                    continue
                url = raw_url
            elif raw_url:
                url = f"https://www.youtube.com/watch?v={raw_url}"
            elif video_id:
                url = f"https://www.youtube.com/watch?v={video_id}"
            else:
                continue
            jobs.append(
                DownloadJob(
                    url=url,
                    mode=mode,
                    title=entry.get("title") or "Unknown Title",
                    artist=(
                        entry.get("artist")
                        or entry.get("uploader")
                        or playlist_artist
                    ),
                    album=entry.get("album") or playlist_title,
                    album_artist=(
                        entry.get("album_artist") or playlist_artist
                    ),
                    year=self._extract_year(entry.get("release_year")),
                    upload_date=entry.get("upload_date"),
                    track_number=None,
                    release_type=ReleaseType.VARIOUS,
                    is_playlist=is_playlist,
                    thumbnail_url=(
                        self._pick_thumbnail(entry)
                        or playlist_thumbnail
                    ),
                    audio_format=audio_format,
                    video_quality=video_quality,
                )
            )

        if not jobs:
            return []
        return [
            ReleaseGroup(
                type=ReleaseType.VARIOUS,
                title=playlist_title,
                artist=playlist_artist,
                year=None,
                thumbnail_url=playlist_thumbnail,
                jobs=jobs,
            )
        ]

    def _playlist_limit(self, url: str) -> Optional[int]:
        if self.config is None:
            return None
        m = re.search(r"[?&]list=([A-Za-z0-9_-]+)", url)
        if not m:
            return None
        if not m.group(1).startswith("RD"):
            return None
        raw = self.config.get("playlist_max_tracks", 50)
        try:
            limit = int(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Invalid playlist_max_tracks: {raw!r}"
            ) from exc
        if limit <= 0:
            return None
        logger.warning(
            "Limiting dynamic playlist %s to %s tracks", url, limit
        )
        return limit

    @staticmethod
    def _pick_thumbnail(source: Optional[dict]) -> Optional[str]:
        return thumbnails.pick_thumbnail(source)

    @staticmethod
    def _extract_year(value: object) -> Optional[int]:
        if not value:
            return None
        try:
            return int(str(value)[:4])
        except (TypeError, ValueError):
            return None

    def _get_env(self) -> dict:
        return ytdlp_cli.env(self.bin_dir)

    def _node_available(self) -> bool:
        return ytdlp_cli.node_available(self.bin_dir)

    def _client_arg(self) -> List[str]:
        return ytdlp_cli.client_args(self.config)

    def _cookie_args(self) -> List[str]:
        return ytdlp_cli.cookie_args(self.config)

    def _resolve_timeout(self) -> float:
        raw = (
            self.config.get("resolve_timeout", 120)
            if self.config is not None
            else 120
        )
        try:
            timeout = float(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Invalid resolve_timeout: {raw!r}"
            ) from exc
        if timeout <= 0:
            raise ValueError(
                f"resolve_timeout must be positive: {raw!r}"
            )
        return timeout
