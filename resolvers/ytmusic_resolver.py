"""YT Music resolver based on ytmusicapi."""

from __future__ import annotations

import json
import logging
import re
import requests
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, List, Optional

from core import thumbnails
from core.interfaces import IConfig, IResolver
from core.models import (
    DownloadJob,
    DownloadMode,
    ReleaseGroup,
    ReleaseType,
)
from infra import ytdlp_cli
from infra.binaries import binary_name
from infra.cache import CacheStats, DiskCache
from infra.config import DEFAULTS, read_float, read_int
from infra.retry import retry_call
from resolvers.base import clean_music_title, make_quality
from resolvers.ytmusic_client import (
    get_artist_catalog,
    get_playlist_tracks,
)

try:
    from ytmusicapi import YTMusic
except ImportError:  # pragma: no cover - optional dependency
    YTMusic = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

# L1 (in-memory) entries per cache dict; expired/oldest entries
# are trimmed on insert once the cap is exceeded.
_L1_MAX_ENTRIES = 512

# Catalog album lookup parallelism (ADR 0013): internal constant.
_RESOLVE_CONCURRENCY = 4

# artist page: release type -> batch_get_* flag that enables it.
_BATCH_GET_FLAGS = {
    ReleaseType.ALBUM: "batch_get_albums",
    ReleaseType.EP: "batch_get_eps",
    ReleaseType.SINGLE: "batch_get_singles",
}


_HTML_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Cookie": "CONSENT=PENDING+987; SOCS=CAI",
}

_CHANNEL_ID_PATTERNS = (
    (
        r'<link\s+rel="canonical"\s+href="'
        r'https://www\.youtube\.com/channel/'
        r'(UC[A-Za-z0-9_-]{22})"'
    ),
    (
        r'<meta\s+property="og:url"\s+content="'
        r'https://www\.youtube\.com/channel/'
        r'(UC[A-Za-z0-9_-]{22})"'
    ),
    r'"channelId":"(UC[A-Za-z0-9_-]{22})"',
)


def _resolve_channel_id_via_html(
    artist_ref: str,
) -> Optional[str]:
    """Resolve @handle -> UC... by fetching the youtube.com page HTML.

    Fast path replacement for the yt-dlp subprocess. Returns None
    on any failure; the caller falls back to yt-dlp.
    """
    if not artist_ref.startswith("@"):
        return None
    url = f"https://www.youtube.com/{artist_ref}?hl=en"
    try:
        response = requests.get(
            url, headers=_HTML_HEADERS, timeout=10,
        )
        response.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "HTML channelId resolve failed for %s: %s",
            artist_ref,
            exc,
        )
        return None
    html = response.text
    if "ytInitialData" not in html:
        logger.warning(
            "HTML channelId: consent shell returned for %s "
            "(len=%d, url=%s); no ytInitialData marker",
            artist_ref,
            len(html),
            url,
        )
        return None
    for pattern in _CHANNEL_ID_PATTERNS:
        match = re.search(pattern, html)
        if match:
            channel_id = match.group(1)
            logger.info(
                "channelId via HTML: %s -> %s (page length %d)",
                artist_ref,
                channel_id,
                len(html),
            )
            return channel_id
    logger.warning(
        "HTML channelId not found in page for %s "
        "(page length %d)",
        artist_ref,
        len(html),
    )
    return None


def _catalog_has_items(catalog: Any) -> bool:
    """Return True when a catalog holds at least one release id."""
    if not isinstance(catalog, dict):
        return False
    for cat_key in ("albums", "singles"):
        category = catalog.get(cat_key) or {}
        if isinstance(category, dict) and category.get("items"):
            return True
    return False


def _is_cacheable(value: Any, predicate) -> bool:
    """Return True when ``value`` may be stored and served from cache."""
    if predicate is None:
        return True
    return bool(predicate(value))


class YTMusicResolver(IResolver):
    """Resolves YouTube Music URLs (albums, singles, artists)."""

    def __init__(
        self,
        client: Any,
        config: Optional[IConfig] = None,
        bin_dir: str = "bin",
        cache_base_dir: Optional[Path] = None,
    ) -> None:
        self.client = client
        self.bin_dir = Path(bin_dir).resolve()
        self.ytdlp_path = str(self.bin_dir / binary_name("yt-dlp"))
        self.config = config
        self._cache_base_dir = (
            Path(cache_base_dir)
            if cache_base_dir is not None
            else Path(".cache")
        )
        self._catalog_disk = DiskCache(
            self._cache_base_dir,
            "catalog",
            ttl_seconds=self._catalog_ttl_seconds(),
        )
        album_metadata_ttl = self._album_metadata_ttl_seconds()
        self._albums_disk = DiskCache(
            self._cache_base_dir,
            "albums",
            ttl_seconds=album_metadata_ttl,
        )
        self._playlists_disk = DiskCache(
            self._cache_base_dir,
            "playlists",
            ttl_seconds=self._playlists_ttl_seconds(),
        )
        self._album_ids_disk = DiskCache(
            self._cache_base_dir,
            "album_ids",
            ttl_seconds=album_metadata_ttl,
        )
        self._songs_disk = DiskCache(
            self._cache_base_dir,
            "songs",
            ttl_seconds=self._songs_ttl_seconds(),
        )
        # Config is not hot-swapped; computing once avoids repeated dict lookups.
        self._cache_ttl = self._compute_cache_ttl()
        self._channel_ids_disk = DiskCache(
            self._cache_base_dir,
            "channel_ids",
            ttl_seconds=None,
        )
        self._catalog_cache: dict[str, tuple[float, dict]] = {}
        self._album_cache: dict[str, tuple[float, Any]] = {}
        self._playlist_cache: dict[str, tuple[float, Any]] = {}
        self._album_id_cache: dict[str, tuple[float, Any]] = {}
        self._song_cache: dict[str, tuple[float, Any]] = {}
        self._cache_lock = threading.Lock()
        self._cache_stats = CacheStats()
        loaded = self._channel_ids_disk.get("state")
        self._channel_id_cache: dict[str, str] = (
            dict(loaded) if isinstance(loaded, dict) else {}
        )
        self._cleanup_disk_caches()

    def resolve(
        self,
        url: str,
        mode: DownloadMode,
        quality: str,
        *,
        video_sort: Optional[str] = None,
        context_artist: Optional[str] = None,
    ) -> List[ReleaseGroup]:
        """Resolve a YT Music URL into release groups."""
        album_context: dict = {}
        if context_artist is not None:
            album_context["context_artist"] = context_artist

        mpreb_id = self._extract_mpreb(url)
        if mpreb_id:
            return [
                self._resolve_album(
                    mpreb_id, mode, quality, video_sort,
                    **album_context,
                )
            ]

        olak_id = self._extract_olak(url)
        if olak_id:
            def _load_browse_id() -> str:
                resolved = self._call(
                    self.client.get_album_browse_id, olak_id
                )
                if not resolved:
                    raise ValueError(
                        f"Album not found by ID: {olak_id}"
                    )
                return resolved

            browse_id = self._cached(
                self._album_id_cache,
                self._album_ids_disk,
                olak_id,
                _load_browse_id,
            )
            return [
                self._resolve_album(
                    browse_id, mode, quality, video_sort,
                    **album_context,
                )
            ]

        playlist_id = self._extract_playlist(url)
        if playlist_id:
            return [self._resolve_playlist(
                playlist_id, mode, quality, video_sort,
                **album_context,
            )]

        artist_ref = self._extract_artist(url)
        if artist_ref:
            return self._resolve_artist(
                artist_ref, url, mode, quality, video_sort,
                **album_context,
            )

        raise ValueError(f"Unknown YT Music URL: {url}")

    def enrich_video(self, url: str) -> dict:
        """Enrich a single watch?v= URL with album/year metadata."""
        m = re.search(r"watch\?v=([A-Za-z0-9_-]{11})", url)
        if not m:
            return {}
        video_id = m.group(1)
        song = self._cached(
            self._song_cache,
            self._songs_disk,
            video_id,
            lambda: self._call(self.client.get_song, video_id),
        )
        if not isinstance(song, dict):
            return {}
        album_info = song.get("album")
        if not isinstance(album_info, dict):
            album_info = {}
        enrichment: dict = {}
        year = album_info.get("year")
        if year:
            try:
                enrichment["year"] = int(year)
            except (TypeError, ValueError):
                pass
        name = album_info.get("name")
        if name:
            enrichment["album"] = name
        return enrichment

    @staticmethod
    def _call(func, *args, **kwargs):
        """Invoke a ytmusicapi method through retry_call."""
        return retry_call(lambda: func(*args, **kwargs))

    def _compute_cache_ttl(self) -> float:
        """Compute in-memory cache TTL from config (default 3600s)."""
        minutes = read_float(
            self.config, "cache_memory_ttl_minutes", 60.0, minimum=0.0
        )
        return minutes * 60.0

    def _cache_ttl_seconds(self) -> float:
        """Return the cached in-memory cache TTL."""
        return self._cache_ttl

    def _catalog_ttl_seconds(self) -> int:
        """Return the disk catalog TTL in seconds (default 86400)."""
        hours = read_int(
            self.config, "cache_catalog_ttl_hours", 24, minimum=0
        )
        return hours * 3600

    def _album_metadata_ttl_seconds(self) -> int:
        """Return the albums/album_ids disk TTL in seconds (default 30 d)."""
        days = read_int(
            self.config, "cache_album_metadata_ttl_days", 30, minimum=0
        )
        return days * 86400

    def _playlists_ttl_seconds(self) -> int:
        """Return the playlists disk TTL in seconds (default 1 d)."""
        days = read_int(
            self.config, "cache_playlists_ttl_days", 1, minimum=0
        )
        return days * 86400

    def _songs_ttl_seconds(self) -> int:
        """Return the songs disk TTL in seconds (default 30 d)."""
        days = read_int(
            self.config, "cache_songs_ttl_days", 30, minimum=0
        )
        return days * 86400

    def _persist_channel_ids(self) -> None:
        """Write the channelId map to disk; non-fatal on failure."""
        try:
            self._channel_ids_disk.set(
                "state", self._channel_id_cache
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "channelId cache persist failed: %s", exc
            )

    def _cleanup_disk_caches(self) -> None:
        """Purge stale disk entries; never fatal at startup."""
        try:
            self._catalog_disk.cleanup()
            self._albums_disk.cleanup()
            self._playlists_disk.cleanup()
            self._album_ids_disk.cleanup()
            self._songs_disk.cleanup()
        except Exception as exc:  # noqa: BLE001
            logger.warning("disk cache cleanup failed: %s", exc)

    def _resolve_concurrency(self) -> int:
        """Album resolve concurrency (ADR 0013: internal constant)."""
        return _RESOLVE_CONCURRENCY

    def _cached(
        self, l1_cache, disk_cache, key, loader, is_cacheable=None
    ):
        """Return a cached value, computing it via loader on a miss.

        Lookup order: L1 (in-memory, ``cache_memory_ttl_minutes``,
        clamped to the namespace disk TTL) -> L2 (``DiskCache``) ->
        loader (network). An L2 hit repopulates L1 so the rest of the
        session stays in memory. A disabled disk cache disables the
        whole namespace (L1 and L2).

        ``is_cacheable`` optionally vetoes a value that must not be
        stored (an empty artist catalog): it is still returned to the
        caller, but never written to L1/L2, and an already stored
        entry of that shape is dropped on read so a single empty
        fetch cannot poison the namespace for the whole disk TTL.
        """
        disk_ttl = disk_cache.ttl_seconds
        if disk_ttl is not None and disk_ttl <= 0:
            self._cache_stats.record(disk_cache.namespace, "miss")
            logger.debug(
                "cache miss (disabled): %s/%s",
                disk_cache.namespace,
                key,
            )
            return loader()
        ttl = self._cache_ttl_seconds()
        if ttl > 0 and disk_ttl is not None:
            ttl = min(ttl, float(disk_ttl))
        if ttl > 0:
            with self._cache_lock:
                entry = l1_cache.get(key)
                if entry is not None:
                    ts, value = entry
                    if time.monotonic() - ts < ttl and _is_cacheable(
                        value, is_cacheable
                    ):
                        self._cache_stats.record(
                            disk_cache.namespace, "l1"
                        )
                        logger.debug(
                            "memory cache hit: %s/%s",
                            disk_cache.namespace,
                            key,
                        )
                        return value
                    l1_cache.pop(key, None)
        disk_value = disk_cache.get(key)
        if disk_value is not None and not _is_cacheable(
            disk_value, is_cacheable
        ):
            logger.warning(
                "dropping unusable cache entry: %s/%s",
                disk_cache.namespace,
                key,
            )
            disk_cache.invalidate(key)
            disk_value = None
        if disk_value is not None:
            self._cache_stats.record(disk_cache.namespace, "l2")
            logger.info(
                "disk cache hit: %s/%s",
                disk_cache.namespace,
                key,
            )
            if ttl > 0:
                with self._cache_lock:
                    self._store_l1(
                        l1_cache, key, disk_value, ttl
                    )
            return disk_value
        self._cache_stats.record(disk_cache.namespace, "miss")
        logger.debug(
            "cache miss: %s/%s", disk_cache.namespace, key
        )
        value = loader()
        if not _is_cacheable(value, is_cacheable):
            logger.warning(
                "not caching empty result: %s/%s",
                disk_cache.namespace,
                key,
            )
            return value
        if ttl > 0:
            with self._cache_lock:
                self._store_l1(l1_cache, key, value, ttl)
        try:
            disk_cache.set(key, value)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "disk cache write failed for %s: %s", key, exc
            )
        return value

    @staticmethod
    def _store_l1(l1_cache, key, value, ttl: float) -> None:
        """Insert into the L1 dict; trim expired and oldest entries."""
        now = time.monotonic()
        l1_cache[key] = (now, value)
        if len(l1_cache) <= _L1_MAX_ENTRIES:
            return
        for stale_key in [
            k
            for k, (ts, _v) in l1_cache.items()
            if now - ts >= ttl
        ]:
            l1_cache.pop(stale_key, None)
        while len(l1_cache) > _L1_MAX_ENTRIES:
            oldest = min(
                l1_cache, key=lambda k: l1_cache[k][0]
            )
            l1_cache.pop(oldest, None)

    def cache_stats(self) -> dict:
        """Return per-namespace L1/L2/miss counters for audits."""
        return self._cache_stats.snapshot()

    def _resolve_album(
        self,
        browse_id: str,
        mode: DownloadMode,
        quality: str,
        video_sort: Optional[str] = None,
        context_artist: Optional[str] = None,
    ) -> ReleaseGroup:
        album = self._cached(
            self._album_cache,
            self._albums_disk,
            browse_id,
            lambda: self._call(self.client.get_album, browse_id),
        )
        if not album or not album.get("tracks"):
            raise ValueError(
                f"Album not found or empty: {browse_id}"
            )
        audio_format, video_quality = make_quality(mode, quality)
        title = album.get("title") or "Unknown Album"
        artists = album.get("artists") or []
        artist = artists[0]["name"] if artists else "Unknown Artist"
        album_artist_names = [
            item.get("name")
            for item in artists
            if isinstance(item, dict) and item.get("name")
        ]
        # 1. Primary artist for the albumartist tag (context wins)
        resolved_album_artist = (
            context_artist
            or (
                album_artist_names[0]
                if album_artist_names
                else "Unknown Artist"
            )
        )
        album_thumbnail = self._pick_thumbnail(album)
        year_str = album.get("year")
        year = (
            int(year_str)
            if year_str and str(year_str).isdigit()
            else None
        )
        raw_type = str(album.get("type") or "").lower()
        release_type = ReleaseType.ALBUM
        single_ru = "\u0441\u0438\u043d\u0433\u043b"
        ep_ru = "\u043c\u0438\u043d\u0438-\u0430\u043b\u044c\u0431\u043e\u043c"
        if "single" in raw_type or single_ru in raw_type:
            release_type = ReleaseType.SINGLE
        elif "ep" in raw_type or ep_ru in raw_type:
            release_type = ReleaseType.EP

        jobs: List[DownloadJob] = []
        for track in album["tracks"]:
            video_id = track.get("videoId")
            if not video_id:
                continue
            track_title = track.get("title") or "Unknown Title"
            clean_titles = (
                self.config.get("music_clean_titles", True)
                if self.config is not None
                else True
            )
            if clean_titles and track.get("videoType") in (
                "MUSIC_VIDEO_TYPE_OMV",
                "MUSIC_VIDEO_TYPE_UGC",
            ):
                track_title = clean_music_title(track_title)
            track_thumbnail = (
                self._pick_thumbnail(track) or album_thumbnail
            )
            track_artists = track.get("artists") or []
            track_artist = (
                track_artists[0]["name"]
                if track_artists
                else artist
            )
            track_artist_names = [
                item.get("name")
                for item in track_artists
                if isinstance(item, dict) and item.get("name")
            ]
            # 2. Credited artists for tags; "/" joins them for display.
            artist_names = list(dict.fromkeys(
                track_artist_names or album_artist_names
            ))
            full_artists = (
                "/".join(artist_names)
                if artist_names
                else "Unknown Artist"
            )
            track_number = track.get("trackNumber") or len(jobs) + 1
            jobs.append(
                DownloadJob(
                    url=(
                        "https://music.youtube.com/watch?v="
                        f"{video_id}"
                    ),
                    mode=mode,
                    title=track_title,
                    artist=full_artists,              # "Dozy Doe/Scriptz"
                    artists=artist_names,
                    album=title,
                    album_artist=resolved_album_artist,  # "Scriptz"
                    context_artist=context_artist,    # "Scriptz"
                    year=year,
                    track_number=track_number,
                    release_type=release_type,
                    thumbnail_url=track_thumbnail,
                    audio_format=audio_format,
                    video_quality=video_quality,
                    video_sort=video_sort,
                )
            )

        return ReleaseGroup(
            type=release_type,
            title=title,
            artist=artist,
            year=year,
            thumbnail_url=album_thumbnail,
            jobs=jobs,
        )

    def _resolve_playlist(
        self,
        playlist_id: str,
        mode: DownloadMode,
        quality: str,
        video_sort: Optional[str] = None,
        context_artist: Optional[str] = None,
    ) -> ReleaseGroup:
        """Resolve a YT Music playlist from music-level metadata.

        Mirrors ``_resolve_album`` so the Sorter takes the same
        ``ReleaseType.VARIOUS`` path it already took for flat
        yt-dlp playlists: folder is the playlist title, prefix is
        the track number. Only the title provenance changes.
        """
        limit = self._dynamic_track_limit(playlist_id)
        cache_key = f"{playlist_id}:{limit if limit else 0}"
        data = self._cached(
            self._playlist_cache,
            self._playlists_disk,
            cache_key,
            lambda: get_playlist_tracks(
                self.client, playlist_id, limit
            ),
        )
        audio_format, video_quality = make_quality(mode, quality)
        title = data.get("title") or "Unknown Playlist"
        author = data.get("author")
        if isinstance(author, dict):
            author = author.get("name")
        playlist_artist = str(author or "Unknown Artist")
        playlist_thumbnail = self._pick_thumbnail(data)
        clean_titles = (
            self.config.get("music_clean_titles", True)
            if self.config is not None
            else True
        )
        tracks = data["tracks"]
        if limit:
            tracks = tracks[:limit]
        jobs: List[DownloadJob] = []
        for index, track in enumerate(tracks, start=1):
            if not isinstance(track, dict):
                continue
            video_id = track.get("videoId")
            if not video_id:
                continue
            track_title = track.get("title") or "Unknown Title"
            if clean_titles and track.get("videoType") in (
                "MUSIC_VIDEO_TYPE_OMV",
                "MUSIC_VIDEO_TYPE_UGC",
            ):
                track_title = clean_music_title(track_title)
            track_artists = track.get("artists") or []
            artist_names = list(dict.fromkeys(
                item.get("name")
                for item in track_artists
                if isinstance(item, dict) and item.get("name")
            ))
            jobs.append(
                DownloadJob(
                    url=(
                        "https://music.youtube.com/watch?v="
                        f"{video_id}"
                    ),
                    mode=mode,
                    title=track_title,
                    artist=(
                        "/".join(artist_names) or playlist_artist
                    ),
                    artists=artist_names,
                    album=title,
                    album_artist=playlist_artist,
                    context_artist=context_artist,
                    year=None,
                    track_number=(
                        track.get("trackNumber") or index
                    ),
                    release_type=ReleaseType.VARIOUS,
                    thumbnail_url=(
                        self._pick_thumbnail(track)
                        or playlist_thumbnail
                    ),
                    audio_format=audio_format,
                    video_quality=video_quality,
                    video_sort=video_sort,
                )
            )
        if not jobs:
            raise ValueError(
                f"Playlist has no usable items: {playlist_id}"
            )
        return ReleaseGroup(
            type=ReleaseType.VARIOUS,
            title=title,
            artist=playlist_artist,
            year=None,
            thumbnail_url=playlist_thumbnail,
            jobs=jobs,
        )

    def _dynamic_track_limit(self, playlist_id: str) -> Optional[int]:
        """Return the track cap for a ``list=RD...`` mix, else None.

        Mirrors ``YTDLPResolver._playlist_limit``: static playlists
        and albums are never limited, ``0`` or a negative value
        disables the cap, and a garbage value raises instead of
        silently downloading the whole mix.
        """
        if self.config is None or not playlist_id.startswith("RD"):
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
            "Limiting dynamic playlist %s to %s tracks",
            playlist_id,
            limit,
        )
        return limit

    @staticmethod
    def _extract_playlist(url: str) -> Optional[str]:
        """Return the ``list=`` id of a YT Music playlist or radio id.

        Radio ids (``list=RD...``) are accepted: ytmusicapi resolves them
        to music-level records, and an id it rejects raises ``ValueError``,
        which ``Router`` already turns into a flat yt-dlp fallback. The
        earlier exclusion of every ``RD`` id sent playlist-anchored radios
        (``RDCLAK5uy_...``) to yt-dlp, which produced YouTube video titles
        instead of the titles the Music UI shows.
        """
        if "music.youtube.com/playlist" not in url:
            return None
        match = re.search(r"[?&]list=([A-Za-z0-9_-]+)", url)
        return match.group(1) if match else None

    def _resolve_artist(
        self,
        artist_ref: str,
        url: str,
        mode: DownloadMode,
        quality: str,
        video_sort: Optional[str] = None,
        context_artist: Optional[str] = None,
    ) -> List[ReleaseGroup]:
        channel_id = self._resolve_channel_id(artist_ref, url)
        logger.info("artist stage: channelId=%s", channel_id)
        catalog = self._cached(
            self._catalog_cache,
            self._catalog_disk,
            channel_id,
            lambda: get_artist_catalog(
                self.client, channel_id, config=self.config
            ),
            is_cacheable=_catalog_has_items,
        )

        all_ids: List[str] = []
        browse_ids: List[str] = []
        for cat_key in ("albums", "singles"):
            category = catalog.get(cat_key) or {}
            for browse_id in category.get("items") or []:
                if not browse_id:
                    continue
                if browse_id not in all_ids:
                    all_ids.append(browse_id)
                if browse_id in browse_ids:
                    continue
                if self._section_enabled(cat_key):
                    browse_ids.append(browse_id)

        logger.info(
            "artist stage: catalog fetched, releases=%d, enabled=%d",
            len(all_ids),
            len(browse_ids),
        )
        if not all_ids:
            raise ValueError(
                "Artist catalog is empty: "
                f"{channel_id}"
            )
        if not browse_ids:
            logger.info(
                "artist stage: every release type is disabled; "
                "nothing to fetch"
            )
            return []

        workers = self._resolve_concurrency()
        if workers <= 1 or len(browse_ids) <= 1:
            groups: List[ReleaseGroup] = []
            for browse_id in browse_ids:
                group = self._resolve_one(
                    browse_id, mode, quality, video_sort, context_artist
                )
                if group is not None and self._keep_release(group):
                    groups.append(group)
            return groups

        with ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="riptheca-resolve"
        ) as executor:
            futures = [
                executor.submit(
                    self._resolve_one,
                    browse_id,
                    mode,
                    quality,
                    video_sort,
                    context_artist,
                )
                for browse_id in browse_ids
            ]
        groups = []
        for future in futures:
            result = future.result()
            if result is not None and self._keep_release(result):
                groups.append(result)
        return groups

    def _resolve_one(
        self,
        browse_id: str,
        mode: DownloadMode,
        quality: str,
        video_sort: Optional[str],
        context_artist: Optional[str] = None,
    ) -> Optional[ReleaseGroup]:
        """Resolve one album, returning None on a skipped album."""
        logger.info("artist stage: resolving album %s", browse_id)
        try:
            return self._resolve_album(
                browse_id, mode, quality, video_sort, context_artist
            )
        except ValueError as exc:
            logger.warning("skip album %s: %s", browse_id, exc)
            return None

    def _batch_get(self, key: str) -> bool:
        """Read a batch_get_* release filter; default from DEFAULTS."""
        default = bool(DEFAULTS[key])
        if self.config is None:
            return default
        return bool(self.config.get(key, default))

    def _section_enabled(self, cat_key: str) -> bool:
        """True when a catalog shelf has at least one enabled type."""
        if cat_key == "albums":
            return self._batch_get("batch_get_albums")
        return self._batch_get("batch_get_singles") or self._batch_get(
            "batch_get_eps"
        )

    def _keep_release(self, group: Any) -> bool:
        """Drop a resolved artist release whose type is switched off."""
        flag = _BATCH_GET_FLAGS.get(getattr(group, "type", None))
        if flag is None:
            return True
        if self._batch_get(flag):
            return True
        logger.info(
            "artist stage: skip release %s (type %s disabled)",
            getattr(group, "title", "?"),
            getattr(group, "type", "?"),
        )
        return False

    def _resolve_channel_id(self, artist_ref: str, url: str) -> str:
        """Resolve an artist channelId via MPAD token, HTML, then yt-dlp.

        ``UC...`` refs are returned as-is. ``MPADUC...`` release-catalog
        refs (artist "Releases" tab) embed the artist browseId after the
        ``MPAD`` prefix, so they are mapped by stripping ``MPAD``; this id
        is browsed directly by ``get_artist_catalog``. For ``@handle`` the
        youtube.com page HTML is parsed for the canonical channelId. The
        yt-dlp subprocess is the last fallback. The cache is keyed by the
        original url.
        """
        if artist_ref.startswith("UC"):
            logger.info("channelId direct: %s", artist_ref)
            return artist_ref

        mpad = re.match(
            r"^MPAD(UC[A-Za-z0-9_-]{22})", artist_ref
        )
        if mpad:
            channel_id = mpad.group(1)
            logger.info(
                "channelId via MPAD token: %s -> %s",
                artist_ref,
                channel_id,
            )
            self._channel_id_cache[url] = channel_id
            self._persist_channel_ids()
            return channel_id

        cached = self._channel_id_cache.get(url)
        if cached:
            logger.info("channelId via cache: %s -> %s", url, cached)
            return cached

        if artist_ref.startswith("@"):
            html_id = _resolve_channel_id_via_html(artist_ref)
            if html_id:
                self._channel_id_cache[url] = html_id
                self._persist_channel_ids()
                return html_id

        target_url = url
        if artist_ref.startswith("@"):
            target_url = f"https://www.youtube.com/{artist_ref}"

        args: List[str] = [
            self.ytdlp_path,
            "--dump-single-json",
            "--flat-playlist",
            "--skip-download",
            "--no-warnings",
        ]
        args += ytdlp_cli.base_args(self.bin_dir)
        args += ytdlp_cli.client_args(self.config)
        args += ytdlp_cli.cookie_args(self.config)

        args.append(target_url)
        timeout = self._resolve_timeout()

        logger.info(
            "resolving channelId via yt-dlp: url=%s, target=%s",
            url,
            target_url,
        )

        try:
            result = subprocess.run(
                args,
                capture_output=True,
                check=True,
                env=self._get_env(),
                timeout=timeout,
            )
            data = json.loads(
                ytdlp_cli.decode_child_output(result.stdout)
            )
        except subprocess.CalledProcessError as exc:
            stderr = ytdlp_cli.decode_child_output(
                exc.stderr or b""
            ).strip()
            last_line = (
                stderr.splitlines()[-1] if stderr else "no stderr"
            )
            raise ValueError(
                "Failed to resolve artist channelId: "
                f"{url} (yt-dlp: {last_line})"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise ValueError(
                "Artist channelId resolution timed out: "
                f"{url} ({timeout}s)"
            ) from exc
        except (FileNotFoundError, json.JSONDecodeError) as exc:
            raise ValueError(
                "Failed to resolve artist channelId: "
                f"{url}"
            ) from exc

        channel_id = data.get("channel_id") or data.get("channel")
        if not channel_id:
            raise ValueError(
                "Failed to resolve artist channelId: "
                f"{url}"
            )
        logger.info("channelId via yt-dlp: %s -> %s", url, channel_id)
        self._channel_id_cache[url] = channel_id
        self._persist_channel_ids()
        return channel_id

    @staticmethod
    def _pick_thumbnail(source: Optional[dict]) -> Optional[str]:
        return thumbnails.pick_thumbnail(source)

    @staticmethod
    def _extract_mpreb(url: str) -> Optional[str]:
        m = re.search(r"MPREb_[A-Za-z0-9_-]+", url)
        return m.group(0) if m else None

    @staticmethod
    def _extract_olak(url: str) -> Optional[str]:
        m = re.search(r"OLAK5uy_[A-Za-z0-9_-]+", url)
        return m.group(0) if m else None

    @staticmethod
    def _extract_artist(url: str) -> Optional[str]:
        m = re.search(
            r"music\.youtube\.com/(@[A-Za-z0-9_.-]+)", url
        )
        if m:
            return m.group(1)
        m = re.search(
            r"music\.youtube\.com/channel/(UC[A-Za-z0-9_-]+)",
            url,
        )
        if m:
            return m.group(1)
        m = re.search(r"browse/(MPADUC[A-Za-z0-9_-]+)", url)
        if m:
            return m.group(1)
        return None

    def _get_env(self) -> dict:
        return ytdlp_cli.env(self.bin_dir)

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
