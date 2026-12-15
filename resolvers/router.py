"""URL router: classifies URLs and delegates to the right resolver."""

from __future__ import annotations

import logging
import re
from typing import List, Optional

from core.interfaces import IResolver
from core.models import DownloadMode, ReleaseGroup

logger = logging.getLogger(__name__)

_YT_MUSIC_PATTERNS = (
    r"MPREb_",
    r"OLAK5uy_",
    r"browse/MPADUC",
    r"music\.youtube\.com/playlist\?",
    r"music\.youtube\.com/@",
    r"music\.youtube\.com/channel/",
)


class Router(IResolver):
    """Classifies a URL and delegates to the matching resolver."""

    def __init__(
        self,
        ytmusic_resolver: IResolver,
        ytdlp_resolver: IResolver,
    ) -> None:
        self.ytmusic = ytmusic_resolver
        self.ytdlp = ytdlp_resolver

    def resolve(
        self,
        url: str,
        mode: DownloadMode,
        quality: str,
        *,
        video_sort: Optional[str] = None,
        context_artist: Optional[str] = None,
    ) -> List[ReleaseGroup]:
        """Resolve a URL via the appropriate resolver."""
        if self._is_ytmusic_url(url):
            try:
                return self.ytmusic.resolve(
                    url,
                    mode,
                    quality,
                    video_sort=video_sort,
                    context_artist=context_artist,
                )
            except (RuntimeError, ValueError) as exc:
                if self._is_artist_page(url):
                    logger.error(
                        "ytmusic artist resolve failed for %s: %s",
                        url,
                        exc,
                    )
                    raise
                logger.warning(
                    "ytmusic failed for %s: %s, falling back to ytdlp",
                    url,
                    exc,
                )
                return self._resolve_via_ytdlp(
                    url, mode, quality, video_sort=video_sort
                )
        return self._resolve_via_ytdlp(
            url, mode, quality, video_sort=video_sort
        )

    @staticmethod
    def _is_ytmusic_url(url: str) -> bool:
        """Return True if the URL belongs to YouTube Music.

        watch?v= (single track) always goes to ytdlp, even if the URL
        contains &list=OLAK5uy_ (album context). Static music
        playlists (``music.youtube.com/playlist?list=``) do go to
        ytmusicapi so names come from music-level titles; a plain
        ``youtube.com/playlist`` stays on the flat yt-dlp listing.
        """
        if "watch?v=" in url:
            return False
        return any(re.search(pattern, url) for pattern in _YT_MUSIC_PATTERNS)

    @staticmethod
    def _is_artist_page(url: str) -> bool:
        """Return True for YT Music artist pages.

        yt-dlp cannot expand YT Music discographies: it drags the whole
        channel uploads playlist, so the fallback would hang the task.
        """
        patterns = (
            r"music\.youtube\.com/@",
            r"music\.youtube\.com/channel/",
            r"browse/MPADUC",
        )
        return any(re.search(p, url) for p in patterns)

    def _resolve_via_ytdlp(
        self,
        url: str,
        mode: DownloadMode,
        quality: str,
        *,
        video_sort: Optional[str] = None,
    ) -> List[ReleaseGroup]:
        """Resolve via yt-dlp and enrich single videos with album/year."""
        groups = self.ytdlp.resolve(
            url, mode, quality, video_sort=video_sort
        )
        return self._enrich_single_video(url, groups)

    def _enrich_single_video(
        self,
        url: str,
        groups: List[ReleaseGroup],
    ) -> List[ReleaseGroup]:
        """Enrich a single watch?v= resolution with album/year metadata."""
        if "watch?v=" not in url or not groups:
            return groups
        try:
            extra = self.ytmusic.enrich_video(url)
        except Exception as exc:  # noqa: BLE001 - degrade gracefully
            logger.warning("enrich failed for %s: %s", url, exc)
            return groups
        if not extra:
            return groups
        return [
            group.model_copy(
                update={
                    "jobs": [
                        job.model_copy(
                            update={
                                "year": extra.get("year", job.year),
                                "album": extra.get("album", job.album),
                            }
                        )
                        for job in group.jobs
                    ]
                }
            )
            for group in groups
        ]
