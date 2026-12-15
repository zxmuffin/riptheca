"""Path planning and filename templating for downloads."""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

from core.interfaces import IConfig, ISorter
from core.models import DownloadJob, DownloadMode, ReleaseType
from core.naming import (
    fit_filename,
    format_date,
    move_leading_article_to_end,
)
from infra.config import DEFAULTS


_TYPE_FOLDERS = {
    ReleaseType.ALBUM: "Albums",
    ReleaseType.SINGLE: "Singles",
    ReleaseType.EP: "EPs",
}

_FORBIDDEN_MAP = (
    ("<", "\uff1c"),
    (">", "\uff1e"),
    (":", "\uff1a"),
    ("/", "\u29f8"),
    ("\\", "\uff3c"),
    ("|", "\uff5c"),
    ("?", "\uff1f"),
    ("*", "\uff0a"),
)

_MINIMAL_SUBST = re.compile(r'[<>:"/\\|?*]')


class Sorter(ISorter):
    """Resolves a DownloadJob into an absolute output folder and filename."""

    def __init__(self, config: IConfig) -> None:
        self.config = config

    # ------------------------------------------------------------------ API
    def resolve(self, job: DownloadJob) -> DownloadJob:
        """Return a copy of job with output_dir and filename_template filled in."""
        base = Path(
            os.path.expanduser(
                str(self.config.get("download_folder", "downloads"))
            )
        )
        if self.config.get("separate_formats", True):
            base = base / self._format_subfolder(job)

        ext = self._get_extension(job)
        sanitize = bool(self.config.get("filenames_sanitize", True))
        fold = bool(self.config.get("filenames_force_unicode", True))

        def clean(text):
            return self._clean(text, sanitize, fold)

        title = clean(job.title)
        use_date = (
            self.config.get("filenames_include_release_date", False)
            and job.release_type not in _TYPE_FOLDERS
        )

        if job.release_type in _TYPE_FOLDERS:
            primary_artist = (
                job.context_artist
                or job.album_artist
                or job.artist.split("/")[0]
            )
            if self.config.get("filenames_article_to_end", False):
                primary_artist = move_leading_article_to_end(primary_artist)
            album = clean(job.album or "Unknown Album")
            year = str(job.year) if job.year else "Unknown Year"
            folder = (
                base
                / clean(primary_artist)
                / _TYPE_FOLDERS[job.release_type]
                / f"{year} - {album}"
            )
            prefix: str | None = self._format_track(job)
        elif job.release_type == ReleaseType.VARIOUS:
            folder = base / clean(job.album or "Unknown Album")
            prefix = (
                format_date(job.upload_date)
                if use_date
                else self._format_track(job)
            )
        else:
            folder = base
            prefix = format_date(job.upload_date) if use_date else None

        filename = self._filename(folder, prefix, title, ext)
        return job.model_copy(
            update={
                "output_dir": str(folder),
                "filename_template": filename,
            }
        )

    @classmethod
    def _clean(
        cls, name: str, sanitize: bool, fold: bool = True
    ) -> str:
        if sanitize:
            return cls._sanitize(name, fold=fold)
        return cls._sanitize_minimal(name)

    def _filename(
        self, folder: Path, prefix: str | None, title: str, ext: str,
    ) -> str:
        name = f"{prefix} - {title}.{ext}" if prefix else f"{title}.{ext}"
        return self._apply_overwrite_mode(
            folder, fit_filename(folder, name)
        )

    # -------------------------------------------------------------- helpers
    def _format_subfolder(self, job: DownloadJob) -> str:
        if job.mode == DownloadMode.VIDEO:
            return "video"
        if job.audio_format is not None:
            return job.audio_format.value
        return "mp3"

    def _get_extension(self, job: DownloadJob) -> str:
        if job.mode == DownloadMode.VIDEO:
            ext = str(self.config.get("video_remux", "mkv")).lstrip(".").lower()
            return ext or "mkv"
        if job.audio_format is not None:
            return job.audio_format.value or "mp3"
        return "mp3"

    @staticmethod
    def _format_track(job: DownloadJob) -> str:
        if job.track_number:
            return f"{job.track_number:02d}"
        return "01"

    def _apply_overwrite_mode(self, folder: Path, filename: str) -> str:
        # Only no_overwrite adds a numeric suffix; continue/overwrite leave the name intact.
        mode = str(
            self.config.get("overwrite", DEFAULTS["overwrite"])
        ).lower()
        if mode != "no_overwrite":
            return filename
        stem, suffix = os.path.splitext(filename)
        candidate = filename
        index = 1
        while (folder / candidate).exists():
            candidate = f"{stem}_{index}{suffix}"
            index += 1
        return candidate

    # ----------------------------------------------------------- sanitizers
    @staticmethod
    def _normalize_name(name, fold: bool = True) -> str:
        # Fold first, escape second: NFKC maps the escaped
        # fullwidth forms back to Windows-invalid ASCII, so the
        # map must run afterwards to re-escape them.
        text = str(name)
        if fold:
            text = unicodedata.normalize("NFKC", text)
        for char, replacement in _FORBIDDEN_MAP:
            text = text.replace(char, replacement)
        text = "".join(ch for ch in text if ord(ch) >= 32)
        result = []
        opening = True
        for ch in text:
            if ch == '"':
                result.append("\u201c" if opening else "\u201d")
                opening = not opening
            else:
                result.append(ch)
        text = "".join(result)
        text = re.sub(r"\s+", " ", text).strip()
        text = re.sub(r",(\S)", r", \1", text)
        return text

    @classmethod
    def _sanitize(
        cls, name, max_length: int = 200, fold: bool = True
    ) -> str:
        text = cls._normalize_name(name, fold=fold).rstrip(" .")
        text = text[:max_length].rstrip(" .")
        return text or "_"

    @classmethod
    def _sanitize_minimal(cls, name) -> str:
        return _MINIMAL_SUBST.sub("_", str(name)) or "_"
