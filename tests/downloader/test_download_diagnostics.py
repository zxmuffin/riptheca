"""Postprocess failures must say when the file is invisible to the app."""

from __future__ import annotations

import os

from core.failures import FailureCategory
from core.interfaces import IConfig, IProgressReporter
from core.models import (
    AudioFormat,
    DownloadJob,
    DownloadMode,
    ReleaseGroup,
    ReleaseType,
)
from downloader.ytdlp_downloader import YTDLPDownloader


def make_config(mocker):
    config = mocker.Mock(spec=IConfig)
    config.get.side_effect = lambda key, default=None: (
        1 if key == "max_concurrent_downloads" else default
    )
    return config


def make_job():
    return DownloadJob(
        url="https://example.com/a",
        mode=DownloadMode.AUDIO,
        title="A",
        audio_format=AudioFormat.MP3,
    )


def make_group(jobs):
    return ReleaseGroup(
        type=ReleaseType.ALBUM, title="X", artist="Y", jobs=jobs
    )


def make_downloader(mocker):
    return YTDLPDownloader(
        config=make_config(mocker), sleep_fn=lambda seconds: None
    )


def test_missing_file_adds_visibility_hint(mocker):
    downloader = make_downloader(mocker)
    missing = os.path.join("__riptheca_missing__", "13 - Track.opus")
    mocker.patch.object(downloader, "download", return_value=missing)
    on_complete = mocker.Mock(
        side_effect=FileNotFoundError(2, "No such file", missing)
    )

    _paths, failures = downloader.download_group_resilient(
        make_group([make_job()]),
        mocker.Mock(spec=IProgressReporter),
        on_job_complete=on_complete,
    )

    assert len(failures) == 1
    message = failures[0][1]
    assert message.startswith("postprocess:")
    assert missing in message
    assert "not visible to the app" in message
    assert failures[0][2] == FailureCategory.POSTPROCESS


def test_existing_file_keeps_plain_message(mocker, tmp_path):
    downloader = make_downloader(mocker)
    target = tmp_path / "song.opus"
    target.write_bytes(b"audio")
    mocker.patch.object(downloader, "download", return_value=str(target))
    mocker.patch.object(
        downloader, "_verify_downloaded_file", return_value=None
    )
    on_complete = mocker.Mock(side_effect=ValueError("bad"))

    _paths, failures = downloader.download_group_resilient(
        make_group([make_job()]),
        mocker.Mock(spec=IProgressReporter),
        on_job_complete=on_complete,
    )

    assert failures[0][1] == "postprocess: bad"
    assert failures[0][2] == FailureCategory.POSTPROCESS
