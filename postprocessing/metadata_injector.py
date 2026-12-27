"""Write metadata tags into downloaded audio files."""

from __future__ import annotations

from pathlib import Path

from mutagen import MutagenError
from mutagen.id3 import (
    ID3,
    ID3NoHeaderError,
    TALB,
    TDRC,
    TIT2,
    TPE1,
    TPE2,
    TRCK,
    TSO2,
    TSOP,
)
from mutagen.oggopus import OggOpus

from core.interfaces import IConfig, IMetadataInjector
from core.models import DownloadJob
from core.naming import move_leading_article_to_end


from core.media import VIDEO_EXTENSIONS as _VIDEO_EXTENSIONS


class MetadataInjector(IMetadataInjector):
    """Injects DownloadJob metadata into mp3/opus files."""

    def __init__(self, config: IConfig | None = None) -> None:
        self.config = config

    def _artist_values(self, job: DownloadJob) -> list[str]:
        """Return ARTIST tag values for the configured artist mode."""
        include_all = (
            bool(self.config.get("music_embed_featured_artists", False))
            if self.config is not None
            else False
        )
        if include_all:
            return job.artists or [job.artist]
        primary = (
            job.artists[0]
            if job.artists
            else (job.album_artist or job.artist)
        )
        return [primary]

    def _embed_sort(self) -> bool:
        """Return True when artist sort tags are enabled."""
        return bool(
            self.config.get("music_embed_sort_tags", False)
            if self.config is not None
            else False
        )

    def _sort_values(self, job: DownloadJob) -> tuple[str, str]:
        """Return ARTISTSORT / ALBUMARTISTSORT values."""
        artist = self._artist_values(job)[0]
        album_artist = job.album_artist or job.artist
        return (
            move_leading_article_to_end(artist),
            move_leading_article_to_end(album_artist),
        )

    def inject(self, file_path: str, job: DownloadJob) -> None:
        ext = Path(file_path).suffix.lower().lstrip(".")
        if not ext:
            return
        if ext in _VIDEO_EXTENSIONS:
            # Video containers: yt-dlp already embedded the thumbnail/metadata.
            return
        if ext == "mp3":
            self._inject_mp3(file_path, job)
        elif ext == "opus":
            self._inject_opus(file_path, job)
        else:
            raise ValueError(
                f"Unsupported audio extension for metadata: {ext}"
            )

    def read_title(self, file_path: str) -> str | None:
        """Return the title tag already present in the file.

        Called before ``inject`` so the caller can compare the record
        yt-dlp actually fetched with the resolved metadata. Video
        containers are written by yt-dlp itself and report None. Any
        unreadable or malformed tag stream is treated as "no title",
        never as an error.
        """
        ext = Path(file_path).suffix.lower().lstrip(".")
        if not ext or ext in _VIDEO_EXTENSIONS:
            return None
        if ext == "mp3":
            return self._read_mp3_title(file_path)
        if ext == "opus":
            return self._read_opus_title(file_path)
        return None

    @staticmethod
    def _read_mp3_title(file_path: str) -> str | None:
        try:
            tags = ID3(file_path)
        except (ID3NoHeaderError, MutagenError, OSError, ValueError):
            return None
        frame = tags.get("TIT2")
        text = getattr(frame, "text", None)
        if not text:
            return None
        first = str(text[0]).strip()
        return first or None

    @staticmethod
    def _read_opus_title(file_path: str) -> str | None:
        try:
            audio = OggOpus(file_path)
        except (MutagenError, OSError, ValueError):
            return None
        if audio.tags is None:
            return None
        for value in audio.get("title") or []:
            text = str(value).strip()
            if text:
                return text
        return None

    # ------------------------------------------------------------- MP3
    def _inject_mp3(self, file_path: str, job: DownloadJob) -> None:
        try:
            tags = ID3(file_path)
        except ID3NoHeaderError:
            tags = ID3()

        tags.add(TIT2(encoding=3, text=job.title))
        tags.add(TPE1(encoding=3, text=self._artist_values(job)))
        tags.add(TPE2(encoding=3, text=job.album_artist or job.artist))
        if self._embed_sort():
            artist_sort, album_artist_sort = self._sort_values(job)
            tags.add(TSOP(encoding=3, text=artist_sort))
            tags.add(TSO2(encoding=3, text=album_artist_sort))
        if job.album is not None:
            tags.add(TALB(encoding=3, text=job.album))
        if job.year is not None:
            tags.add(TDRC(encoding=3, text=str(job.year)))
        if job.track_number is not None:
            tags.add(TRCK(encoding=3, text=str(job.track_number)))
        tags.save(file_path, v2_version=4)

    # ------------------------------------------------------------ OPUS
    def _inject_opus(self, file_path: str, job: DownloadJob) -> None:
        audio = OggOpus(file_path)
        if audio.tags is None:
            audio.add_tags()

        audio["title"] = [job.title]
        audio["artist"] = self._artist_values(job)
        audio["albumartist"] = [job.album_artist or job.artist]
        if self._embed_sort():
            artist_sort, album_artist_sort = self._sort_values(job)
            audio["artistsort"] = [artist_sort]
            audio["albumartistsort"] = [album_artist_sort]
        if job.album is not None:
            audio["album"] = [job.album]
        if job.year is not None:
            audio["date"] = [str(job.year)]
        if job.track_number is not None:
            audio["tracknumber"] = [str(job.track_number)]
        audio.save()
