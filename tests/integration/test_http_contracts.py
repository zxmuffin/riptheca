"""HTTP contract tests for the end-to-end server."""

from __future__ import annotations

import threading

from tests.integration.helpers import (
    install_popen,
    install_run,
    make_video_payload,
    post_download,
    start_download,
    wait_for_task,
    wait_until,
)

VIDEO_URL = "https://www.youtube.com/watch?v=abc12345678"


def test_full_download_lifecycle(pipeline, mocker):
    install_run(mocker, data=make_video_payload(VIDEO_URL, "Song"))
    pipeline["ytmusic_client"].get_song.return_value = {}
    event = threading.Event()
    install_popen(mocker, wait_event=event)

    client = pipeline["client"]
    response = post_download(client, VIDEO_URL)
    assert response.status_code == 202
    task_id = response.get_json()["task_id"]

    initial = client.get(f"/status/{task_id}")
    assert initial.status_code == 200
    assert initial.get_json()["status"] in ("queued", "running")

    listing = client.get("/status")
    assert listing.status_code == 200
    ids = [task["id"] for task in listing.get_json()["tasks"]]
    assert task_id in ids

    event.set()
    wait_for_task(pipeline["server"].tasks, task_id)

    final = client.get(f"/status/{task_id}")
    assert final.status_code == 200
    body = final.get_json()
    assert body["status"] == "completed"
    assert body["progress"] == 100.0
    assert body["downloaded"]


def test_unknown_task_returns_404(pipeline):
    response = pipeline["client"].get("/status/nonexistent")
    assert response.status_code == 404


def test_cors_headers(pipeline):
    client = pipeline["client"]
    allowed = client.options(
        "/download", headers={"Origin": "chrome-extension://abc"}
    )
    assert allowed.status_code == 200
    assert (
        allowed.headers.get("Access-Control-Allow-Origin")
        == "chrome-extension://abc"
    )

    page_origin = client.options(
        "/download", headers={"Origin": "https://music.youtube.com"}
    )
    assert page_origin.status_code == 200
    assert "Access-Control-Allow-Origin" not in page_origin.headers

    null_origin = client.options("/download", headers={"Origin": "null"})
    assert null_origin.status_code == 200
    assert "Access-Control-Allow-Origin" not in null_origin.headers


def test_test_endpoint_available_during_download(pipeline, mocker):
    install_run(mocker, data=make_video_payload(VIDEO_URL, "Song"))
    pipeline["ytmusic_client"].get_song.return_value = {}
    event = threading.Event()
    popen = install_popen(mocker, wait_event=event)

    client = pipeline["client"]
    task_id = start_download(client, VIDEO_URL)
    wait_until(lambda: popen.call_count >= 1, message="Popen not called")

    assert client.post("/test").status_code == 200

    event.set()
    wait_for_task(pipeline["server"].tasks, task_id)
