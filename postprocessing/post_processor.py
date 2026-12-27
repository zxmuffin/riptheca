"""Post-processing policy: metadata, cover embedding and cover saving."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional, Set

from mutagen import MutagenError

from core.exceptions import ThumbnailProcessingError
from core.interfaces import (
    IConfig,
    IMetadataInjector,
    IPostProcessor,
    IThumbnailManager,
    NO_THUMBNAIL_PREFETCH,
)
from core.models import (
    DownloadJob,
    DownloadMode,
    ReleaseGroup,
    ReleaseType,
)

logger = logging.getLogger(__name__)

_MUSIC_DOMAIN = "music.youtube.com"
_RELEASE_TYPES = (ReleaseType.ALBUM, ReleaseType.SINGLE, ReleaseType.EP)


class PostProcessor(IPostProcessor):
    """Runs metadata injection and cover handling for a downloaded file."""

    def __init__(
        self,
        injector: IMetadataInjector,
        thumbnails: IThumbnailManager,
        config: IConfig,
    ) -> None:
        self.injector = injector
        self.thumbnails = thumbnails
        self.config = config

    # ----------------------------------------------------------------- API
    def actual_title(self, file_path: str) -> Optional[str]:
        """Return the title tag the download itself carried, if any.

        Best-effort probe: the caller compares it with the
        resolve-time title and may rename the file. A probe
        failure must never abort a completed download.
        """
        try:
            return self.injector.read_title(file_path)
        except Exception as exc:  # noqa: BLE001 - best effort probe
            logger.warning(
                "Cannot read title from %s: %s", file_path, exc
            )
            return None

    def fetch_thumbnail(self, job: DownloadJob) -> Optional[bytes]:
        """Fetch (or reuse cached) thumbnail bytes without any lock."""
        if job.mode == DownloadMode.VIDEO:
            return None
        fmt = job.audio_format.value if job.audio_format else "mp3"
        if not self._thumbnail_wanted(job, fmt):
            return None
        if not job.thumbnail_url:
            logger.warning("No thumbnail URL for %s", job.title)
            return None
        return self._fetch_thumbnail(job, job.title)

    def process(
        self,
        file_path: str,
        job: DownloadJob,
        saved_covers: Set[str],
        thumbnail: Any = NO_THUMBNAIL_PREFETCH,
    ) -> None:
        if job.mode == DownloadMode.VIDEO:
            # yt-dlp already embedded metadata and thumbnail for video.
            return

        if self.config.get("general_embed_metadata", True):
            try:
                self.injector.inject(file_path, job)
            except (OSError, MutagenError) as exc:
                # A tag write failure must not discard an already
                # downloaded track; the thumbnail steps below are
                # guarded the same way. ValueError stays a caller bug.
                logger.warning(
                    "Cannot write metadata into %s: %s", file_path, exc
                )

        ext = Path(file_path).suffix.lower().lstrip(".")
        if not self._thumbnail_wanted(job, ext):
            return

        if thumbnail is NO_THUMBNAIL_PREFETCH:
            if not job.thumbnail_url:
                logger.warning("No thumbnail URL for %s", file_path)
                return
            thumb = self._fetch_thumbnail(job, file_path)
        else:
            thumb = thumbnail

        if thumb is None:
            logger.warning("No thumbnail available for %s", file_path)
            return

        if self._thumbnail_embed_enabled(ext):
            try:
                self.thumbnails.embed_into_file(file_path, thumb)
            except (OSError, ThumbnailProcessingError, MutagenError) as exc:
                # ValueError is a caller bug and must propagate.
                logger.warning(
                    "Cannot embed thumbnail into %s: %s", file_path, exc
                )

        if (
            self._should_save_cover(job)
            and job.output_dir
            and job.output_dir not in saved_covers
        ):
            try:
                self.thumbnails.save_as_png(job.output_dir, thumb)
            except (OSError, ThumbnailProcessingError) as exc:
                logger.warning(
                    "Cannot save cover for %s: %s", job.output_dir, exc
                )
            else:
                saved_covers.add(job.output_dir)

    def cleanup_cache(self) -> None:
        self.thumbnails.cleanup_cache()

    def write_group_cover(
        self, group: ReleaseGroup, output_dir: str
    ) -> Optional[str]:
        """Write cover.png from the container art; never raises."""
        if not (output_dir and group.thumbnail_url and group.jobs):
            return None
        if not self._thumbnail_any_enabled():
            return None
        first = group.jobs[0]
        if (
            first.mode == DownloadMode.VIDEO
            or not self._should_save_cover(first)
        ):
            return None
        try:
            thumb = self.thumbnails.get_or_fetch(
                group.thumbnail_url,
                force_crop=self._should_crop(first),
            )
            if thumb is None:
                logger.warning(
                    "No container thumbnail for %s", group.title
                )
                return None
            return self.thumbnails.save_as_png(output_dir, thumb)
        except (OSError, ThumbnailProcessingError) as exc:
            logger.warning(
                "Cannot save cover for %s: %s", output_dir, exc
            )
            return None

    # -------------------------------------------------------------- policy
    def _fetch_thumbnail(
        self, job: DownloadJob, label: str
    ) -> Optional[bytes]:
        force_crop = self._should_crop(job)
        try:
            return self.thumbnails.get_or_fetch(
                job.thumbnail_url, force_crop=force_crop
            )
        except (OSError, ThumbnailProcessingError) as exc:
            # A cache/IO hiccup must never fail an already downloaded track.
            logger.warning("Thumbnail fetch failed for %s: %s", label, exc)
            return None

    def _is_music_release(self, job: DownloadJob) -> bool:
        """True when a release or music-domain URL implies cover/crop policy."""
        if job.release_type in _RELEASE_TYPES:
            return True
        return _MUSIC_DOMAIN in (job.url or "")

    def _should_crop(self, job: DownloadJob) -> bool:
        if self._is_music_release(job):
            return True
        return bool(self.config.get("video_to_audio_crop_thumbnail", True))

    def _should_save_cover(self, job: DownloadJob) -> bool:
        return self._is_music_release(job)

    def _thumbnail_any_enabled(self) -> bool:
        """True when at least one cover-embedding flag is on."""
        return bool(
            self.config.get("music_embed_thumbnail_mp3", True)
        ) or bool(self.config.get("music_embed_thumbnail_opus", False))

    def _thumbnail_embed_enabled(self, fmt: str) -> bool:
        """Per-format cover-embedding switch (opus has its own flag)."""
        if fmt == "opus":
            return bool(self.config.get("music_embed_thumbnail_opus", False))
        return bool(self.config.get("music_embed_thumbnail_mp3", True))

    def _thumbnail_wanted(self, job: DownloadJob, fmt: str) -> bool:
        """True when the file needs a thumbnail (embed or folder cover)."""
        if self._thumbnail_embed_enabled(fmt):
            return True
        return self._should_save_cover(job) and self._thumbnail_any_enabled()
