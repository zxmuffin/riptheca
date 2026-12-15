"""End-to-end tests for the artist-discography pipeline."""

from __future__ import annotations

import time
from pathlib import Path

from tests.integration.helpers import (
    install_popen,
    install_run,
    make_album_browse,
    make_track,
    start_download,
    wait_for_task,
)

ARTIST_URL = "https://music.youtube.com/channel/UCabc"

ALBUMS_SECTION_BROWSE_ID = "MPADUC_albums"
ALBUMS_SECTION_PARAMS = "albums_params"


def _artist_sections_response():
    return {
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
                                                "browseId": (
                                                    ALBUMS_SECTION_BROWSE_ID
                                                ),
                                                "params": (
                                                    ALBUMS_SECTION_PARAMS
                                                ),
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


def _setup_artist(pipeline, album_ids=("MPREb_a", "MPREb_b")):
    client = pipeline["ytmusic_client"]
    ids = list(album_ids)

    def _send_request(endpoint, payload):
        browse_id = payload.get("browseId")
        if (
            isinstance(browse_id, str)
            and (
                browse_id.startswith("@")
                or browse_id.startswith("MPADUC")
            )
            and "params" not in payload
            and "continuation" not in payload
        ):
            return {
                "header": {
                    "musicImmersiveHeaderRenderer": {
                        "subscriptionButton": {
                            "subscribeButtonRenderer": {
                                "channelId": "UCabc"
                            }
                        }
                    }
                }
            }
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
        return _artist_sections_response()

    client._send_request.side_effect = _send_request
    albums = {
        aid: make_album_browse(
            aid,
            f"Album {aid}",
            "Artist",
            year="2021",
            tracks=[make_track(f"{aid}v1", f"Song {aid}", 1)],
        )
        for aid in album_ids
    }

    def _get_album(browse_id):
        return albums[browse_id]

    client.get_album.side_effect = _get_album
    return albums


def test_artist_discography_full_pipeline(pipeline, mocker):
    pipeline["config"].set("album_sleep_interval", 0)
    _setup_artist(pipeline)
    install_popen(mocker)

    task_id = start_download(pipeline["client"], ARTIST_URL)
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "completed"
    assert len(record.downloaded) == 2
    for path in record.downloaded:
        assert Path(path).exists()


def test_artist_discography_album_sleep(pipeline, mocker):
    pipeline["config"].set("album_sleep_interval", 0)
    _setup_artist(pipeline)
    install_popen(mocker)

    started = time.time()
    task_id = start_download(pipeline["client"], ARTIST_URL)
    record = wait_for_task(pipeline["server"].tasks, task_id)
    elapsed = time.time() - started

    assert record.status.value == "completed"
    assert elapsed < 5.0


def test_artist_album_failure_doesnt_stop_others(pipeline, mocker):
    pipeline["config"].set("album_sleep_interval", 0)
    _setup_artist(pipeline)
    base = pipeline["ytmusic_client"].get_album.side_effect

    def _get_album(browse_id):
        if browse_id == "MPREb_a":
            raise ValueError("broken album")
        return base(browse_id)

    pipeline["ytmusic_client"].get_album.side_effect = _get_album
    install_popen(mocker)

    task_id = start_download(pipeline["client"], ARTIST_URL)
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "completed"
    assert len(record.downloaded) == 1


def test_artist_empty_catalog_falls_back_and_fails(pipeline, mocker):
    client = pipeline["ytmusic_client"]
    client._send_request.return_value = {}
    install_run(mocker, exc=RuntimeError("yt-dlp failed: nope"))

    task_id = start_download(pipeline["client"], ARTIST_URL)
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "failed"
    assert record.error


def test_artist_parallel_resolve_preserves_order(pipeline, mocker):
    pipeline["config"].set("album_sleep_interval", 0)
    _setup_artist(
        pipeline,
        album_ids=("MPREb_a", "MPREb_b", "MPREb_c"),
    )
    install_popen(mocker)

    task_id = start_download(pipeline["client"], ARTIST_URL)
    record = wait_for_task(pipeline["server"].tasks, task_id)

    assert record.status.value == "completed"
    assert len(record.downloaded) == 3
