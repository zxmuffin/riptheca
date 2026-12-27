"""Scope label names resolved content, never task provenance."""

from __future__ import annotations

from core.models import (
    DownloadJob,
    DownloadMode,
    ReleaseGroup,
    ReleaseType,
)
from server.task_runner import _scope_label


def _job(url, artist="Korn", album=None):
    return DownloadJob(
        url=url,
        mode=DownloadMode.AUDIO,
        title="Track",
        artist=artist,
        album=album,
    )


def _group(title, jobs, artist="Korn", kind=ReleaseType.ALBUM):
    return ReleaseGroup(
        type=kind,
        title=title,
        artist=artist,
        jobs=list(jobs),
    )


def _call(
    groups, total, url, context_artist, mode, release_filter=None
):
    return _scope_label(
        groups, total, url, context_artist, mode, release_filter
    )


def test_single_release_uses_release_title():
    groups = [_group("Issues", [_job("https://x/1")])]
    assert _call(
        groups, 12, "https://x/a", None, DownloadMode.AUDIO
    ) == "Issues"


def test_artist_page_counts_releases():
    groups = [
        _group("Issues", [_job("https://x/1")]),
        _group("Follow the Leader", [_job("https://x/2")]),
    ]
    assert _call(
        groups, 24, "https://x/@korn", "Korn", DownloadMode.AUDIO
    ) == "Korn · 2 releases"


def test_artist_page_names_the_release_filter():
    groups = [
        _group("Issues", [_job("https://x/1")]),
        _group("Follow the Leader", [_job("https://x/2")]),
    ]
    assert _call(
        groups, 24, "https://x/@korn", "Korn", DownloadMode.AUDIO,
        "ep",
    ) == "Korn · 2 releases · EPs only"


def test_retry_batch_is_named_by_album():
    jobs = [
        _job(f"https://x/{n}", album="Issues") for n in range(12)
    ]
    groups = [
        _group(
            "retry-session",
            jobs,
            artist="retry",
            kind=ReleaseType.VARIOUS,
        )
    ]
    assert _call(
        groups, 12, "retry-session", None, DownloadMode.AUDIO
    ) == "Issues · 12"


def test_retry_batch_falls_back_to_item_count():
    jobs = [_job(f"https://x/{n}", artist=f"A{n}") for n in range(3)]
    groups = [
        _group(
            "retry-session",
            jobs,
            artist="retry",
            kind=ReleaseType.VARIOUS,
        )
    ]
    assert _call(
        groups, 3, "retry-session", None, DownloadMode.AUDIO
    ) == "3 items"


def test_retry_batch_video_uses_item_word():
    jobs = [_job(f"https://x/{n}", artist=f"A{n}") for n in range(2)]
    groups = [
        _group(
            "retry-session",
            jobs,
            artist="retry",
            kind=ReleaseType.VARIOUS,
        )
    ]
    assert _call(
        groups, 2, "retry-session", None, DownloadMode.VIDEO
    ) == "2 items"


def test_resume_keeps_release_title():
    groups = [_group("Issues", [_job("https://x/1")])]
    assert _call(
        groups, 5, "https://x/a", None, DownloadMode.AUDIO
    ) == "Issues"


def test_no_groups_shows_url():
    assert _call(
        [], 0, "https://x/unknown", None, DownloadMode.AUDIO
    ) == "https://x/unknown"
