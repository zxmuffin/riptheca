"""End-to-end tests for the single-audio pipeline."""

from __future__ import annotations

import threading
from pathlib import Path

from tests.integration.helpers import (
    arg_value,
    install_popen,
    install_run,
    make_video_payload,
    post_download,
    start_download,
    wait_for_task,
    wait_until,
)

VIDEO_URL = "https://www.youtube.com/watch?v=abc12345678"


def _setup_run(mocker, *, upload_date=None, title="Song"):
    payload = make_video_payload(
        VIDEO_URL, title, uploader="Artist", upload_date=upload_date
    )
    return install_run(mocker, data=payload)


def test_single_audio_youtube_url_success(pipeline, mocker):
    _setup_run(mocker)
    pipeline["ytmusic_client"].get_song.return_value = {
        "album": {"year": "2021", "name": "Test Album"}
    }
    popen = install_popen(
        mocker, stdout_lines=["[download] 50.0%", "[download] 100.0%"]
    )

    task_id = start_download(pipeline["client"], VIDEO_URL)
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "completed"
    assert record.downloaded
    for path in record.downloaded:
        assert Path(path).exists()

    args = popen.call_args.args[0]
    assert "--print-to-file" in args
    assert "-o" in args
    assert "--continue" in args
    assert "ejs:npm" in args


def test_single_audio_youtube_url_sorter_path(pipeline, mocker):
    _setup_run(mocker)
    pipeline["ytmusic_client"].get_song.return_value = {}
    popen = install_popen(mocker)

    task_id = start_download(pipeline["client"], VIDEO_URL)
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "completed"
    out = arg_value(popen.call_args.args[0], "-o")
    assert out is not None
    assert "%" not in out
    expected_dir = Path(pipeline["tmp_dirs"]["download"]) / "mp3"
    assert Path(out).parent == expected_dir
    assert Path(out).suffix == ".mp3"


def test_single_audio_include_release_date_rename(pipeline, mocker):
    pipeline["config"].set("filenames_include_release_date", True)
    _setup_run(mocker)
    pipeline["ytmusic_client"].get_song.return_value = {}
    install_popen(mocker, dates={"Song": "20210810"})

    task_id = start_download(pipeline["client"], VIDEO_URL)
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "completed"
    assert record.downloaded
    assert Path(record.downloaded[0]).name == "2021.08.10 - Song.mp3"


def test_single_audio_ytmusic_url_enrich(pipeline, mocker):
    _setup_run(mocker)
    get_song = pipeline["ytmusic_client"].get_song
    get_song.return_value = {"album": {"year": "2021", "name": "Album"}}
    install_popen(mocker)

    task_id = start_download(pipeline["client"], VIDEO_URL)
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "completed"
    assert get_song.called
    assert Path(record.downloaded[0]).parent == (
        Path(pipeline["tmp_dirs"]["download"]) / "mp3"
    )


def test_single_audio_with_cookies_browser(pipeline, mocker):
    pipeline["config"].set("ytdlp_cookies_source", "browser")
    pipeline["config"].set("ytdlp_cookies_browser", "firefox")
    _setup_run(mocker)
    pipeline["ytmusic_client"].get_song.return_value = {}
    popen = install_popen(mocker)

    task_id = start_download(pipeline["client"], VIDEO_URL)
    wait_for_task(pipeline["server"].tasks, task_id)

    args = popen.call_args.args[0]
    assert "--cookies-from-browser" in args
    assert "firefox" in args


def test_single_audio_server_returns_202_and_task_id(pipeline, mocker):
    _setup_run(mocker)
    pipeline["ytmusic_client"].get_song.return_value = {}
    event = threading.Event()
    install_popen(mocker, wait_event=event)

    response = post_download(pipeline["client"], VIDEO_URL)
    assert response.status_code == 202
    payload = response.get_json()
    assert payload["status"] == "accepted"
    task_id = payload["task_id"]

    record = pipeline["server"].tasks.get(task_id)
    assert record is not None
    assert record.status.value in ("queued", "running")

    event.set()
    wait_for_task(pipeline["server"].tasks, task_id)


def test_single_audio_second_request_same_url_dedup(pipeline, mocker):
    _setup_run(mocker)
    pipeline["ytmusic_client"].get_song.return_value = {}
    event = threading.Event()
    popen = install_popen(mocker, wait_event=event)

    client = pipeline["client"]
    first = post_download(client, VIDEO_URL).get_json()["task_id"]
    wait_until(lambda: popen.call_count >= 1, message="Popen not called")
    second = post_download(client, VIDEO_URL).get_json()["task_id"]

    assert first == second
    event.set()
    wait_for_task(pipeline["server"].tasks, first)
    assert popen.call_count == 1
