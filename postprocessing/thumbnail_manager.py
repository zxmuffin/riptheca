"""Fetch, cache, convert, crop and embed cover thumbnails."""

from __future__ import annotations

import base64
import hashlib
import io
import logging
import os
import threading
from pathlib import Path
from typing import Optional
from urllib.request import Request, urlopen

from mutagen.flac import Picture
from mutagen.id3 import APIC, ID3, ID3NoHeaderError
from mutagen.oggopus import OggOpus
from PIL import Image

from core.exceptions import ThumbnailProcessingError
from core.interfaces import IConfig, IThumbnailManager
from infra.atomic import write_bytes_atomic
from infra.config import read_int
from infra.retry import retry_call
from core.media import VIDEO_EXTENSIONS as _VIDEO_EXTENSIONS

logger = logging.getLogger(__name__)

# One lock per thumbnail URL: album jobs share one cover URL, and
# concurrent read/write on the same cache file raises
# PermissionError on Windows. The registry grows with distinct
# URLs per session (a Lock is tiny) and is never pruned: dropping
# an entry while another thread holds that lock would re-open
# the race.
_URL_LOCKS: dict[str, threading.Lock] = {}
_URL_LOCKS_GUARD = threading.Lock()


def _url_lock(url: str) -> threading.Lock:
    """Return the lock guarding cache access for one thumbnail URL."""
    with _URL_LOCKS_GUARD:
        lock = _URL_LOCKS.get(url)
        if lock is None:
            lock = threading.Lock()
            _URL_LOCKS[url] = lock
        return lock


def _read_cache(path: Path) -> Optional[bytes]:
    """Return cached bytes, None when missing or racing a writer."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    try:
        os.utime(path, None)
    except OSError:
        pass
    return data


class ThumbnailManager(IThumbnailManager):
    """Downloads thumbnails, caches them and embeds covers into media files."""

    def __init__(self, config: IConfig, cache_dir: Optional[str] = None) -> None:
        self.config = config
        if cache_dir is None:
            cache_dir = ".cache/thumbnails"
        self.cache_dir = Path(cache_dir)

    # --------------------------------------------------------------- cache
    def _cache_path(self, url: str, cropped: bool) -> Path:
        digest = hashlib.md5(url.encode("utf-8")).hexdigest()
        suffix = "_crop.png" if cropped else "_raw.png"
        return self.cache_dir / f"{digest}{suffix}"

    def _write_cache(self, path: Path, data: bytes) -> None:
        try:
            write_bytes_atomic(path, data)
        except OSError as exc:
            logger.warning("Cannot write thumbnail cache %s: %s", path, exc)

    # ----------------------------------------------------------- fetching
    def get_or_fetch(self, url: str, force_crop: bool = False) -> Optional[bytes]:
        """Fetch or reuse a cached thumbnail, serialized per URL."""
        if not url:
            return None
        with _url_lock(url):
            return self._get_or_fetch(url, force_crop)

    def _get_or_fetch(
        self, url: str, force_crop: bool = False
    ) -> Optional[bytes]:
        use_cache = bool(self.config.get("cache_thumbnail", True))
        raw_path = self._cache_path(url, cropped=False)
        crop_path = self._cache_path(url, cropped=True)

        if use_cache and force_crop:
            cached = _read_cache(crop_path)
            if cached is not None:
                return cached
        if use_cache and not force_crop:
            cached = _read_cache(raw_path)
            if cached is not None:
                return cached

        raw_png = _read_cache(raw_path) if use_cache else None

        if raw_png is None:
            try:
                downloaded = retry_call(
                    lambda: self._download(url), attempts=3
                )
            except Exception as exc:
                logger.warning(
                    "Failed to download thumbnail %s: %s", url, exc
                )
                return None
            try:
                raw_png = self.convert_to_png(downloaded)
            except ThumbnailProcessingError as exc:
                logger.warning(
                    "Failed to convert thumbnail %s: %s", url, exc
                )
                return None
            if use_cache:
                self._write_cache(raw_path, raw_png)

        if not force_crop:
            return raw_png

        try:
            cropped = self.crop_to_square(raw_png)
        except ThumbnailProcessingError as exc:
            logger.warning("Failed to crop thumbnail %s: %s", url, exc)
            return None
        if cropped is raw_png:
            # Square source: reuse _raw.png, do not duplicate on disk
            return raw_png
        if use_cache:
            self._write_cache(crop_path, cropped)
        return cropped

    @staticmethod
    def _download(url: str) -> bytes:
        request = Request(
            url, headers={"User-Agent": "Riptheca/3.0"}
        )
        with urlopen(request, timeout=15) as response:
            return response.read()

    # ---------------------------------------------------------- transform
    def convert_to_png(self, image_bytes: bytes) -> bytes:
        try:
            with Image.open(io.BytesIO(image_bytes)) as image:
                converted = image.convert("RGB")
                buffer = io.BytesIO()
                converted.save(buffer, format="PNG")
                return buffer.getvalue()
        except Exception as exc:
            raise ThumbnailProcessingError(
                f"Cannot convert to PNG: {exc}"
            ) from exc

    def crop_to_square(self, image_bytes: bytes) -> bytes:
        try:
            with Image.open(io.BytesIO(image_bytes)) as image:
                width, height = image.size
                if width == height:
                    return image_bytes
                side = min(width, height)
                left = (width - side) // 2
                top = (height - side) // 2
                cropped = image.crop(
                    (left, top, left + side, top + side)
                )
                buffer = io.BytesIO()
                cropped.save(buffer, format="PNG")
                return buffer.getvalue()
        except Exception as exc:
            raise ThumbnailProcessingError(
                f"Cannot crop image: {exc}"
            ) from exc

    # ------------------------------------------------------------- embed
    def embed_into_file(self, file_path: str, thumbnail_bytes: bytes) -> None:
        # Mechanism only: does NOT consult music_embed_thumbnail_opus (that policy
        # belongs to PostProcessor).
        ext = Path(file_path).suffix.lower().lstrip(".")
        if ext in _VIDEO_EXTENSIONS:
            return
        if ext == "mp3":
            self._embed_mp3(file_path, thumbnail_bytes)
        elif ext == "opus":
            self._embed_opus(file_path, thumbnail_bytes)
        else:
            raise ValueError(
                f"Unsupported audio extension for embedding: {ext}"
            )

    @staticmethod
    def _embed_mp3(file_path: str, thumbnail_bytes: bytes) -> None:
        try:
            tags = ID3(file_path)
        except ID3NoHeaderError:
            tags = ID3()
        tags.add(
            APIC(
                encoding=3,
                mime="image/png",
                type=3,
                desc="Cover",
                data=thumbnail_bytes,
            )
        )
        tags.save(file_path)

    @staticmethod
    def _embed_opus(file_path: str, thumbnail_bytes: bytes) -> None:
        picture = Picture()
        picture.type = 3
        picture.mime = "image/png"
        picture.desc = "Cover"
        picture.data = thumbnail_bytes
        encoded = base64.b64encode(picture.write()).decode("ascii")

        audio = OggOpus(file_path)
        if audio.tags is None:
            audio.add_tags()
        audio["metadata_block_picture"] = [encoded]
        audio.save()

    # -------------------------------------------------------------- save
    def save_as_png(self, dir_path: str, thumbnail_bytes: bytes) -> str:
        directory = Path(dir_path)
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / "cover.png"
        write_bytes_atomic(destination, thumbnail_bytes)
        return str(destination.resolve())

    # ------------------------------------------------------------- cleanup
    def cleanup_cache(self, max_size_mb: Optional[int] = None) -> None:
        if max_size_mb is None:
            max_size_mb = read_int(
                self.config, "cache_thumbnail_max_mb", 200, minimum=0
            )
        if max_size_mb <= 0:
            return
        if not self.cache_dir.is_dir():
            return
        max_bytes = int(max_size_mb) * 1024 * 1024
        entries = []
        total_size = 0
        for path in self.cache_dir.rglob("*"):
            try:
                if not path.is_file():
                    continue
                stat = path.stat()
            except OSError:
                continue
            entries.append((stat.st_mtime, path, stat.st_size))
            total_size += stat.st_size

        if total_size <= max_bytes:
            return

        entries.sort(key=lambda item: item[0])
        for _, path, size in entries:
            if total_size <= max_bytes:
                break
            try:
                path.unlink()
                total_size -= size
            except OSError:
                continue
