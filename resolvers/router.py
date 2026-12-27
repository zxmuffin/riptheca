"""URL router: classifies URLs and delegates to the right resolver."""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from pathlib import Path
from typing import List, Optional

from core.interfaces import IResolver
from core.models import DownloadMode, ReleaseGroup
from infra.cache import DiskCache

logger = logging.getLogger(__name__)

# Resolved plans are reused briefly so a re-submitted channel,
# playlist or album does not pay the resolve cost again.
RESOLVE_CACHE_TTL_SECONDS = 600

# Upper bound for the in-memory resolve memo; expired/oldest entries
# are trimmed on insert once the cap is exceeded.
_MEMO_MAX_ENTRIES = 512

# YT Music hosts only: www.youtube.com/@ and www.youtube.com/channel/
# are ordinary channel pages and deliberately stay on the flat yt-dlp
# uploads listing (the catalog/channel_ids caches do not apply there).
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
        *,
        cache_dir: Optional[Path | str] = None,
        cache_ttl_seconds: int = RESOLVE_CACHE_TTL_SECONDS,
    ) -> None:
        self.ytmusic = ytmusic_resolver
        self.ytdlp = ytdlp_resolver
        self._cache_ttl = max(0, int(cache_ttl_seconds))
        self._cache_lock = threading.Lock()
        self._memo: dict[str, tuple[float, list[dict]]] = {}
        self._disk = (
            DiskCache(
                Path(cache_dir),
                "resolve",
                ttl_seconds=self._cache_ttl,
            )
            if cache_dir is not None and self._cache_ttl > 0
            else None
        )
        if self._disk is not None:
            try:
                self._disk.cleanup()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "resolve cache cleanup failed: %s", exc
                )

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
        """Resolve a URL via the appropriate resolver (cached)."""
        key = self._cache_key(
            url, mode, quality, video_sort, context_artist, release_filter
        )
        cached = self._cache_get(key)
        if cached is not None:
            try:
                groups = [
                    ReleaseGroup.model_validate(item)
                    for item in cached
                ]
            except ValueError as exc:
                logger.warning(
                    "resolve cache entry ignored: %s", exc
                )
            else:
                logger.info("resolve cache hit: %s", url)
                return groups
        groups = self._resolve_uncached(
            url,
            mode,
            quality,
            video_sort=video_sort,
            context_artist=context_artist,
            release_filter=release_filter,
        )
        if groups and self._disk is not None:
            self._cache_set(
                key,
                [
                    group.model_dump(mode="json")
                    for group in groups
                ],
            )
        return groups

    def _resolve_uncached(
        self,
        url: str,
        mode: DownloadMode,
        quality: str,
        *,
        video_sort: Optional[str] = None,
        context_artist: Optional[str] = None,
        release_filter: Optional[str] = None,
    ) -> List[ReleaseGroup]:
        """Resolve through the selected resolver and apply fallback."""
        if self._is_ytmusic_url(url):
            try:
                return self.ytmusic.resolve(
                    url,
                    mode,
                    quality,
                    video_sort=video_sort,
                    context_artist=context_artist,
                    release_filter=release_filter,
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
    def _cache_key(
        url: str,
        mode: DownloadMode,
        quality: str,
        video_sort: Optional[str],
        context_artist: Optional[str],
        release_filter: Optional[str] = None,
    ) -> str:
        raw = "|".join(
            (
                url,
                mode.value,
                str(quality),
                str(video_sort or ""),
                str(context_artist or ""),
                str(release_filter or ""),
            )
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _cache_get(self, key: str) -> Optional[list[dict]]:
        if self._disk is None:
            return None
        now = time.monotonic()
        with self._cache_lock:
            entry = self._memo.get(key)
            if entry is not None:
                ts, value = entry
                if now - ts < self._cache_ttl:
                    return value
                self._memo.pop(key, None)
        value = self._disk.get(key)
        if value is not None:
            with self._cache_lock:
                self._store_memo(key, value, now)
            return value
        return None

    def _cache_set(self, key: str, value: list[dict]) -> None:
        if self._disk is None:
            return
        with self._cache_lock:
            self._store_memo(key, value, time.monotonic())
        try:
            self._disk.set(key, value)
        except OSError as exc:
            logger.warning(
                "resolve cache write failed: %s", exc
            )

    def _store_memo(
        self, key: str, value: list[dict], now: float
    ) -> None:
        """Insert into the memo and trim expired/oldest entries."""
        self._memo[key] = (now, value)
        if len(self._memo) <= _MEMO_MAX_ENTRIES:
            return
        for stale_key in [
            k
            for k, (ts, _v) in self._memo.items()
            if self._cache_ttl <= 0 or now - ts >= self._cache_ttl
        ]:
            self._memo.pop(stale_key, None)
        while len(self._memo) > _MEMO_MAX_ENTRIES:
            oldest = min(
                self._memo, key=lambda k: self._memo[k][0]
            )
            self._memo.pop(oldest, None)

    @staticmethod
    def _is_ytmusic_url(url: str) -> bool:
        """Return True if the URL belongs to YouTube Music.

        watch?v= (single track) always goes to ytdlp, even if the URL
        contains &list=OLAK5uy_ (album context). Static music
        playlists (``music.youtube.com/playlist?list=``) do go to
        ytmusicapi so names come from music-level titles; a plain
        ``youtube.com/playlist`` stays on the flat yt-dlp listing.
        Regular ``www.youtube.com/@`` and ``www.youtube.com/channel/``
        pages are not YouTube Music: they stay on the flat yt-dlp
        uploads listing, so the ``catalog``/``channel_ids`` caches
        apply only to the music hosts and ``browse/MPADUC``.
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
