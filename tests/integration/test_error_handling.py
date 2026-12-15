"""End-to-end tests for error handling across pipeline stages."""

from __future__ import annotations

from tests.integration.helpers import (
    install_popen,
    install_run,
    make_album_browse,
    make_playlist_payload,
    make_track,
    make_video_payload,
    start_download,
    wait_for_task,
)

VIDEO_URL = "https://www.youtube.com/watch?v=abc12345678"
ALBUM_URL = "https://music.youtube.com/browse/MPREb_abc"
PLAYLIST_URL = "https://www.youtube.com/playlist?list=PLxyz"
ARTIST_URL = "https://music.youtube.com/channel/UCabc"


def test_resolver_returns_empty_fails_task(pipeline, mocker):
    install_run(mocker, data=make_playlist_payload("Empty", "U", []))
    install_popen(mocker)

    task_id = start_download(
        pipeline["client"], PLAYLIST_URL, mode="video", quality="720p"
    )
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "failed"
    assert "No jobs resolved" in record.error


def test_downloader_raises_fails_task(pipeline, mocker):
    install_run(mocker, data=make_video_payload(VIDEO_URL, "Song"))
    pipeline["ytmusic_client"].get_song.return_value = {}
    install_popen(mocker, returncode=1)

    task_id = start_download(pipeline["client"], VIDEO_URL)
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "completed"
    assert len(record.failed_tracks) == 1
    assert "yt-dlp failed" in record.failed_tracks[0]["error"]


def test_downloader_stall_fails_task(pipeline, mocker):
    install_run(mocker, data=make_video_payload(VIDEO_URL, "Song"))
    pipeline["ytmusic_client"].get_song.return_value = {}
    install_popen(mocker, wait_seconds=0.2)

    class _InstantWatchdog:
        def __init__(self, proc, on_stall, stall_seconds, **kwargs):
            self._on_stall = on_stall

        def start(self):
            self._on_stall()

        def touch(self, line):
            return None

        def stop(self):
            return None

    mocker.patch(
        "downloader.ytdlp_downloader._StallWatchdog", _InstantWatchdog
    )

    task_id = start_download(pipeline["client"], VIDEO_URL)
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "completed"
    assert len(record.failed_tracks) == 1
    assert "stalled" in record.failed_tracks[0]["error"]


def test_ytmusic_falls_back_to_ytdlp(pipeline, mocker):
    pipeline["ytmusic_client"].get_album.side_effect = RuntimeError("API down")
    install_run(
        mocker,
        data=make_playlist_payload(
            "Fallback", "Uploader", [{"url": "vid1", "title": "Song"}]
        ),
    )
    install_popen(mocker)

    task_id = start_download(pipeline["client"], ALBUM_URL)
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "completed"
    assert len(record.downloaded) == 1


def test_server_survives_task_exception(pipeline, mocker):
    install_run(mocker, data=make_video_payload(VIDEO_URL, "Song"))
    pipeline["ytmusic_client"].get_song.return_value = {}
    install_popen(mocker, raise_on_call=RuntimeError("boom"))

    task_id = start_download(pipeline["client"], VIDEO_URL)
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "completed"
    assert len(record.failed_tracks) == 1
    assert "boom" in record.failed_tracks[0]["error"]
    assert pipeline["client"].get("/test").status_code == 200


def test_shutdown_during_task_stops_new_groups(pipeline, mocker):
    pipeline["config"].set("album_sleep_interval", 0)
    client = pipeline["ytmusic_client"]
    album_ids = ("MPREb_a", "MPREb_b")
    ids = list(album_ids)
    sections = {
        "sectionListRenderer": {
            "contents": [
                {
                    "musicCarouselShelfRenderer": {
                        "header": {
                            "musicCarouselShelfBasicHeaderRenderer": {
                                "title": {"runs": [{"text": "Albums"}]},
                                "moreContentButton": {
                                    "buttonRenderer": {
                                        "navigationEndpoint": {
                                            "browseEndpoint": {
                                                "browseId": "MPADUC_albums",
                                                "params": "albums_params",
                                            }
                                        }
                                    }
                                },
                            }
                        }
                    }
                }
            ]
        }
    }

    def _send_request(endpoint, payload):
        if "continuation" in payload:
            return {}
        if "params" in payload:
            return {
                "musicShelfRenderer": {
                    "contents": [
                        {"browseId": aid} for aid in ids
                    ]
                }
            }
        return sections

    client._send_request.side_effect = _send_request
    albums = {
        aid: make_album_browse(
            aid,
            f"Album {aid}",
            "Artist",
            tracks=[make_track(f"{aid}v1", f"Song {aid}", 1)],
        )
        for aid in album_ids
    }
    client.get_album.side_effect = lambda browse_id: albums[browse_id]

    server = pipeline["server"]
    install_popen(mocker, on_call=lambda _proc: server.shutdown())

    task_id = start_download(pipeline["client"], ARTIST_URL)
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "failed"
    assert len(record.downloaded) <= 1
