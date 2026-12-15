"""Smoke tests for core.models."""

from __future__ import annotations

from core.models import (
    AudioFormat,
    DownloadJob,
    DownloadMode,
    ReleaseGroup,
    ReleaseType,
)


def _make_job(**overrides: object) -> DownloadJob:
    data = {
        "url": "https://example.com/v",
        "mode": DownloadMode.AUDIO,
        "title": "Title",
    }
    data.update(overrides)
    return DownloadJob(**data)


def test_download_job_creation() -> None:
    job = DownloadJob(
        url="https://example.com/v",
        mode=DownloadMode.VIDEO,
        title="Title",
    )
    assert job.artist == "Unknown Artist"
    assert job.album is None
    assert job.year is None


def test_model_copy_returns_updated_copy() -> None:
    job = _make_job()
    copy = job.model_copy(update={"title": "Changed"})
    assert copy is not job
    assert copy.title == "Changed"
    assert job.title == "Title"


def test_release_type_lookup() -> None:
    assert ReleaseType("album") is ReleaseType.ALBUM


def test_audio_format_lookup() -> None:
    assert AudioFormat("mp3") is AudioFormat.MP3


def test_release_group_defaults() -> None:
    group = ReleaseGroup(
        type=ReleaseType.ALBUM,
        title="Album",
        artist="Artist",
    )
    assert group.jobs == []
    assert group.year is None
