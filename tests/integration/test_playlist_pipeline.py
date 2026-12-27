"""End-to-end tests for the playlist pipeline."""

from __future__ import annotations

import io
import json
from pathlib import Path
from unittest.mock import MagicMock

from PIL import Image

from tests.integration.helpers import (
    install_popen,
    install_run,
    make_playlist_payload,
    start_download,
    wait_for_task,
)

PLAYLIST_URL = "https://www.youtube.com/playlist?list=PLxyz"
DYNAMIC_URL = "https://www.youtube.com/playlist?list=RDxyz"


def _setup_playlist(mocker, pipeline, count=3):
    pipeline["config"].set("video_remux", "mp4")
    entries = [
        {"url": f"vid{i}", "title": f"V{i}"} for i in range(1, count + 1)
    ]
    return install_run(
        mocker, data=make_playlist_payload("My Playlist", "Uploader", entries)
    )


def _playlist_dir(pipeline):
    return Path(pipeline["tmp_dirs"]["download"]) / "video" / "My Playlist"


def test_playlist_full_pipeline(pipeline, mocker):
    _setup_playlist(mocker, pipeline)
    install_popen(mocker)

    task_id = start_download(
        pipeline["client"], PLAYLIST_URL, mode="video", quality="720p"
    )
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "completed"
    assert len(record.downloaded) == 3
    folder = _playlist_dir(pipeline)
    assert (folder / "0000.00.00 - V1.mp4").exists()
    assert (folder / "0000.00.00 - V2.mp4").exists()
    assert (folder / "0000.00.00 - V3.mp4").exists()


def test_playlist_date_prefix_off_keeps_plain_names(pipeline, mocker):
    _setup_playlist(mocker, pipeline)
    pipeline["config"].set("video_date_prefix_playlist", False)
    install_popen(mocker)

    task_id = start_download(
        pipeline["client"], PLAYLIST_URL, mode="video", quality="720p"
    )
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "completed"
    folder = _playlist_dir(pipeline)
    assert (folder / "V1.mp4").exists()
    assert (folder / "V2.mp4").exists()
    assert (folder / "V3.mp4").exists()


def test_playlist_repeat_download_adopts_numbered_files(
    pipeline, mocker
):
    _setup_playlist(mocker, pipeline)
    pipeline["config"].set("video_date_prefix_playlist", False)
    folder = _playlist_dir(pipeline)
    folder.mkdir(parents=True)
    (folder / "01 - V1.mp4").write_bytes(b"x" * 8)
    (folder / "02 - V2.mp4").write_bytes(b"x" * 8)
    index_path = pipeline["tmp_dirs"]["tmp"] / "integrity_index.json"
    index_path.write_text(
        json.dumps(
            {
                "video/My Playlist/01 - V1.mp4": {
                    "size": 8,
                    "duration": 12.0,
                }
            }
        ),
        encoding="utf-8",
    )
    install_popen(mocker)

    task_id = start_download(
        pipeline["client"], PLAYLIST_URL, mode="video", quality="720p"
    )
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "completed"
    assert len(record.downloaded) == 1
    assert (folder / "V1.mp4").is_file()
    assert (folder / "02 - V2.mp4").exists() is False
    assert (folder / "V2.mp4").is_file()
    assert (folder / "V3.mp4").is_file()
    assert not (folder / "01 - V1.mp4").exists()
    data = json.loads(index_path.read_text(encoding="utf-8"))
    assert "video/My Playlist/01 - V1.mp4" not in data
    assert data["video/My Playlist/V1.mp4"] == {
        "size": 8,
        "duration": 12.0,
    }


def test_playlist_include_release_date(pipeline, mocker):
    _setup_playlist(mocker, pipeline)
    pipeline["config"].set("video_date_prefix_playlist", True)
    install_popen(
        mocker,
        dates={"V1": "20210101", "V2": "20210202", "V3": "20210303"},
    )

    task_id = start_download(
        pipeline["client"], PLAYLIST_URL, mode="video", quality="720p"
    )
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "completed"
    folder = _playlist_dir(pipeline)
    assert (folder / "2021.01.01 - V1.mp4").exists()
    assert (folder / "2021.02.02 - V2.mp4").exists()
    assert (folder / "2021.03.03 - V3.mp4").exists()


def test_playlist_include_release_date_missing_upload_date(pipeline, mocker):
    _setup_playlist(mocker, pipeline)
    pipeline["config"].set("video_date_prefix_playlist", True)
    install_popen(mocker)

    task_id = start_download(
        pipeline["client"], PLAYLIST_URL, mode="video", quality="720p"
    )
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "completed"
    assert (_playlist_dir(pipeline) / "0000.00.00 - V1.mp4").exists()


def test_playlist_max_tracks_static_no_limit(pipeline, mocker):
    run = _setup_playlist(mocker, pipeline)
    pipeline["config"].set("playlist_max_tracks", 2)
    install_popen(mocker)

    task_id = start_download(
        pipeline["client"], PLAYLIST_URL, mode="video", quality="720p"
    )
    record = wait_for_task(pipeline["server"].tasks, task_id)

    args = run.call_args.args[0]
    assert "--playlist-end" not in args
    assert len(record.downloaded) == 3


def test_playlist_max_tracks_dynamic_applies_limit(pipeline, mocker, caplog):
    run = _setup_playlist(mocker, pipeline)
    pipeline["config"].set("playlist_max_tracks", 2)
    install_popen(mocker)

    with caplog.at_level("WARNING"):
        task_id = start_download(
            pipeline["client"], DYNAMIC_URL, mode="video", quality="720p"
        )
        wait_for_task(pipeline["server"].tasks, task_id)

    args = run.call_args.args[0]
    assert "--playlist-end" in args
    end_index = args.index("--playlist-end")
    assert args[end_index + 1] == "2"
    assert any(
        "dynamic playlist" in rec.message.lower() for rec in caplog.records
    )


MUSIC_PLAYLIST_URL = "https://music.youtube.com/playlist?list=RDxyz"


def _png_bytes(color):
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), color=color).save(buffer, format="PNG")
    return buffer.getvalue()


def _container_payload(tracks):
    return {
        "title": "My Mix",
        "author": {"name": "Uploader"},
        "thumbnails": [
            {"url": "https://x/container.png", "width": 500}
        ],
        "tracks": [
            {
                "videoId": f"vid{index}",
                "title": f"V{index}",
                "trackNumber": index,
                "artists": [{"name": "Uploader"}],
                "thumbnails": [
                    {"url": f"https://x/t{index}.png", "width": 500}
                ],
            }
            for index in range(1, len(tracks) + 1)
        ],
    }


def test_playlist_cover_comes_from_container_art(pipeline, mocker):
    container = _png_bytes((10, 200, 10))
    track = _png_bytes((200, 10, 10))
    pipeline["ytmusic_client"].get_playlist.return_value = (
        _container_payload([track, track])
    )
    install_popen(mocker)

    def fake_urlopen(request, *args, **kwargs):
        url = getattr(request, "get_full_url", lambda: request)()
        data = container if "container" in url else track
        handle = MagicMock()
        handle.__enter__.return_value.read.return_value = data
        handle.__exit__.return_value = False
        return handle

    mocker.patch(
        "postprocessing.thumbnail_manager.urlopen",
        side_effect=fake_urlopen,
    )

    task_id = start_download(
        pipeline["client"], MUSIC_PLAYLIST_URL, mode="audio"
    )
    record = wait_for_task(pipeline["server"].tasks, task_id)

    folder = Path(record.downloaded[0]).parent
    with Image.open(folder / "cover.png") as cover:
        assert cover.convert("RGB").getpixel((0, 0)) == (10, 200, 10)


