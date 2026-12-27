"""Core domain models for Riptheca."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class DownloadMode(str, Enum):
    """Download mode: full video or audio only."""

    VIDEO = "video"
    AUDIO = "audio"


class AudioFormat(str, Enum):
    """Target audio container format."""

    MP3 = "mp3"
    OPUS = "opus"


class VideoQuality(str, Enum):
    """Target video quality."""

    BEST = "BESTp"
    Q2160 = "2160p"
    Q1440 = "1440p"
    Q1080 = "1080p"
    Q720 = "720p"
    Q480 = "480p"
    Q360 = "360p"
    Q240 = "240p"
    Q144 = "144p"


class ReleaseType(str, Enum):
    """Type of a music release group."""

    ALBUM = "album"
    SINGLE = "single"
    EP = "ep"
    VARIOUS = "various"


class DownloadJob(BaseModel):
    """A single download task."""

    url: str
    mode: DownloadMode
    title: str
    artist: str = "Unknown Artist"
    artists: list[str] = Field(default_factory=list)
    context_artist: str | None = None
    album: str | None = None
    album_artist: str | None = None
    year: int | None = None
    upload_date: str | None = None
    track_number: int | None = None
    release_type: ReleaseType | None = None
    # True for a playlist listing (list= in the URL); channels and single
    # videos stay False — selects video_date_prefix_playlist vs standalone.
    is_playlist: bool = False
    thumbnail_url: str | None = None
    audio_format: AudioFormat | None = None
    video_quality: VideoQuality | None = None
    video_sort: str | None = None
    # per-request release-type filter (artist catalog only, ADR 0018)
    release_filter: str | None = None
    output_dir: str | None = None
    filename_template: str | None = None
    # True for a parked source URL whose resolve failed: the record keeps
    # the URL, mode and quality instead of a resolved track.
    resolve_failed: bool = False


class ReleaseGroup(BaseModel):
    """A group of download jobs belonging to one release."""

    type: ReleaseType
    title: str
    artist: str
    year: int | None = None
    thumbnail_url: str | None = None
    jobs: list[DownloadJob] = Field(default_factory=list)
