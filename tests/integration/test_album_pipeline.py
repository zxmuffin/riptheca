"""End-to-end tests for the album pipeline."""

from __future__ import annotations

from pathlib import Path

from mutagen.id3 import ID3

from tests.integration.helpers import (
    install_popen,
    make_album_browse,
    make_track,
    start_download,
    wait_for_task,
)

ALBUM_URL = "https://music.youtube.com/browse/MPREb_abc"


def _setup_album(pipeline, count=3):
    tracks = [
        make_track(f"vid{i}", f"Track {i}", i) for i in range(1, count + 1)
    ]
    pipeline["ytmusic_client"].get_album.return_value = make_album_browse(
        "MPREb_abc", "Test Album", "Test Artist", year="2021", tracks=tracks
    )


def _album_dir(pipeline):
    return (
        Path(pipeline["tmp_dirs"]["download"])
        / "mp3"
        / "Test Artist"
        / "Albums"
        / "2021 - Test Album"
    )


def test_album_full_pipeline(pipeline, mocker):
    _setup_album(pipeline)
    install_popen(mocker)

    task_id = start_download(pipeline["client"], ALBUM_URL)
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "completed"
    assert len(record.downloaded) == 3
    folder = _album_dir(pipeline)
    assert (folder / "01 - Track 1.mp3").exists()
    assert (folder / "02 - Track 2.mp3").exists()
    assert (folder / "03 - Track 3.mp3").exists()
    assert (folder / "cover.png").exists()


def test_album_id3_tags(pipeline, mocker):
    _setup_album(pipeline)
    install_popen(mocker)

    task_id = start_download(pipeline["client"], ALBUM_URL)
    wait_for_task(pipeline["server"].tasks, task_id)

    tags = ID3(str(_album_dir(pipeline) / "01 - Track 1.mp3"))
    assert tags["TIT2"].text[0] == "Track 1"
    assert tags["TPE1"].text[0] == "Test Artist"
    assert tags["TPE2"].text[0] == "Test Artist"
    assert tags["TALB"].text[0] == "Test Album"
    assert str(tags["TDRC"].text[0]) == "2021"
    assert tags["TRCK"].text[0] == "1"


def test_album_no_overwrite_collision(pipeline, mocker):
    pipeline["config"].set("overwrite", "no_overwrite")
    _setup_album(pipeline)
    install_popen(mocker)

    client = pipeline["client"]
    first = start_download(client, ALBUM_URL)
    wait_for_task(pipeline["server"].tasks, first)
    second = start_download(client, ALBUM_URL)
    wait_for_task(pipeline["server"].tasks, second)

    folder = _album_dir(pipeline)
    assert (folder / "01 - Track 1.mp3").exists()
    assert (folder / "01 - Track 1_1.mp3").exists()


def test_album_embed_thumbnail_false(pipeline, mocker):
    pipeline["config"].set("music_embed_thumbnail_mp3", False)
    _setup_album(pipeline)
    install_popen(mocker)

    task_id = start_download(pipeline["client"], ALBUM_URL)
    wait_for_task(pipeline["server"].tasks, task_id)

    folder = _album_dir(pipeline)
    assert not (folder / "cover.png").exists()
    tags = ID3(str(folder / "01 - Track 1.mp3"))
    assert tags["TIT2"].text[0] == "Track 1"


def test_album_progress_updates(pipeline, mocker):
    _setup_album(pipeline)
    install_popen(mocker)

    task_id = start_download(pipeline["client"], ALBUM_URL)
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.progress == 100.0
    assert len(record.downloaded) == 3


def test_album_saved_covers_dedup(pipeline, mocker):
    _setup_album(pipeline)
    install_popen(mocker)

    task_id = start_download(pipeline["client"], ALBUM_URL)
    wait_for_task(pipeline["server"].tasks, task_id)

    covers = list(_album_dir(pipeline).rglob("cover.png"))
    assert len(covers) == 1
