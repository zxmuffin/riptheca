"""Tests for server.app."""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from unittest.mock import Mock

import pytest

from core.failures import FailureCategory
from core.interfaces import (
    IConfig,
    IDownloader,
    IPostProcessor,
    IProgressReporter,
    IResolver,
)
from core.models import (
    DownloadJob,
    DownloadMode,
    ReleaseGroup,
    ReleaseType,
    VideoQuality,
)
from infra.integrity import IntegrityIndex
from server.app import (
    _NON_RETRYABLE,
    RipthecaServer,
    _is_allowed_origin,
)
from sorter.sorter import Sorter

_DEFAULT_RETRY_PATH = None


@pytest.fixture(autouse=True)
def _isolate_retry_queue(tmp_path, monkeypatch):
    """Give every test its own retry queue; tmp_path is auto-cleaned."""
    monkeypatch.setattr(
        sys.modules[__name__],
        "_DEFAULT_RETRY_PATH",
        tmp_path / "retry_candidates.json",
    )


def _make_config(values=None):
    values = dict(values or {})
    config = Mock(spec=IConfig)
    config.get.side_effect = lambda key, default=None: values.get(key, default)
    return config


def _make_server(
    config_values=None, retry_path=None, integrity_index_path=None,
):
    downloader = Mock(spec=IDownloader)
    downloader.is_stopped.return_value = False
    downloader.is_draining.return_value = False
    server = RipthecaServer(
        resolver=Mock(spec=IResolver),
        downloader=downloader,
        sorter=Mock(spec=Sorter),
        config=_make_config(config_values),
        progress=Mock(spec=IProgressReporter),
        post_processor=Mock(spec=IPostProcessor),
        integrity_index_path=integrity_index_path,
    )
    server._executor = Mock()
    server._resolve_executor = Mock()
    # Default: no interactive accept — mirrors the pre-ask_yn behaviour of
    # Mock(spec=IProgressReporter), which had no waiter attribute at all.
    server.progress.ask_yn.return_value = False
    if retry_path is not None:
        server._retry_path = str(retry_path)
    elif _DEFAULT_RETRY_PATH is not None:
        server._retry_path = str(_DEFAULT_RETRY_PATH)
    return server


def _make_group(count: int) -> ReleaseGroup:
    jobs = [
        DownloadJob(url=f"u{i}", mode=DownloadMode.AUDIO, title=f"t{i}")
        for i in range(count)
    ]
    return ReleaseGroup(
        type=ReleaseType.ALBUM, title="Album", artist="Artist", jobs=jobs
    )


# ------------------------------------------------------------------ /test
def test_test_route_post():
    response = _make_server().app.test_client().post("/test")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_test_route_get():
    response = _make_server().app.test_client().get("/test")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_test_route_options():
    response = _make_server().app.test_client().options(
        "/test", headers={"Origin": "https://www.youtube.com"}
    )
    assert response.status_code == 200


def test_cors_rejects_youtube_origin():
    response = _make_server().app.test_client().post(
        "/test", headers={"Origin": "https://www.youtube.com"}
    )
    assert response.headers.get("Access-Control-Allow-Origin") is None


def test_cors_rejects_evil_origin():
    response = _make_server().app.test_client().post(
        "/test", headers={"Origin": "https://evil.com"}
    )
    assert response.headers.get("Access-Control-Allow-Origin") is None


def test_cors_rejects_null_origin():
    response = _make_server().app.test_client().post(
        "/test", headers={"Origin": "null"}
    )
    assert response.headers.get("Access-Control-Allow-Origin") is None


def test_cors_allows_extension_origin():
    response = _make_server().app.test_client().post(
        "/test", headers={"Origin": "chrome-extension://abc"}
    )
    assert response.headers.get("Access-Control-Allow-Origin") == (
        "chrome-extension://abc"
    )
    assert response.headers.get("Vary") == "Origin"


# -------------------------------------------------------------- /download
def test_download_invalid_json():
    response = _make_server().app.test_client().post("/download")
    assert response.status_code == 400
    assert response.get_json()["error"] == "Invalid JSON"


def test_download_requires_url():
    response = _make_server().app.test_client().post("/download", json={})
    assert response.status_code == 400
    assert response.get_json()["error"] == "URL is required"


@pytest.mark.parametrize(
    "url",
    [
        "notaurl",
        "youtube.com/watch?v=x",
        "ftp://example.com/x",
        "file:///C:/x.mp3",
        "https://",
    ],
)
def test_download_rejects_non_http_url(url):
    response = _make_server().app.test_client().post(
        "/download", json={"url": url}
    )
    assert response.status_code == 400
    assert response.get_json()["error"] == "Invalid URL"


def test_download_accepts_non_youtube_http_url():
    """Trust policy (ADR 0009): any http(s) host is accepted."""
    response = _make_server().app.test_client().post(
        "/download", json={"url": "https://example.com/media"}
    )
    assert response.status_code == 202


def test_download_invalid_mode():
    response = _make_server().app.test_client().post(
        "/download", json={"url": "https://www.youtube.com/watch?v=x", "mode": "garbage"}
    )
    assert response.status_code == 400
    assert response.get_json()["error"] == "Invalid mode: garbage"


def test_download_defaults_audio_mp3():
    server = _make_server()
    response = server.app.test_client().post("/download", json={"url": "https://www.youtube.com/watch?v=x"})

    assert response.status_code == 202
    snapshot = server.tasks.snapshot()
    assert snapshot[0]["id"] == response.get_json()["task_id"]
    assert snapshot[0]["mode"] == "audio"
    assert snapshot[0]["quality"] == "mp3"


def test_download_rejects_non_string_quality():
    response = _make_server().app.test_client().post(
        "/download", json={"url": "https://www.youtube.com/watch?v=x", "quality": 320}
    )
    assert response.status_code == 400
    assert "Invalid quality" in response.get_json()["error"]


def test_download_rejects_non_string_url():
    response = _make_server().app.test_client().post(
        "/download", json={"url": ["x"]}
    )
    assert response.status_code == 400


def test_download_rejects_non_string_video_sort():
    response = _make_server().app.test_client().post(
        "/download",
        json={"url": "https://www.youtube.com/watch?v=x", "mode": "video", "video_sort": ["res,br"]},
    )
    assert response.status_code == 400


def test_download_defaults_video_bestp():
    server = _make_server()
    response = server.app.test_client().post(
        "/download", json={"url": "https://www.youtube.com/watch?v=x", "mode": "video"}
    )

    assert response.status_code == 202
    assert server.tasks.snapshot()[0]["quality"] == "BESTp"


def test_download_invalid_video_sort():
    response = _make_server().app.test_client().post(
        "/download",
        json={"url": "https://www.youtube.com/watch?v=x", "mode": "video", "video_sort": "garbage"},
    )
    assert response.status_code == 400
    assert response.get_json()["error"] == "Invalid video_sort: garbage"


def test_download_invalid_release_filter():
    response = _make_server().app.test_client().post(
        "/download",
        json={
            "url": "https://www.youtube.com/watch?v=x",
            "release_filter": "garbage",
        },
    )
    assert response.status_code == 400
    assert response.get_json()["error"] == "Invalid release_filter: garbage"


def test_download_rejects_non_string_release_filter():
    response = _make_server().app.test_client().post(
        "/download",
        json={
            "url": "https://www.youtube.com/watch?v=x",
            "release_filter": ["ep"],
        },
    )
    assert response.status_code == 400


@pytest.mark.parametrize(
    "payload",
    [
        {"url": "https://www.youtube.com/watch?v=x"},
        {"url": "https://www.youtube.com/watch?v=x", "release_filter": "album"},
        {"url": "https://www.youtube.com/watch?v=x", "release_filter": "EP"},
        {"url": "https://www.youtube.com/watch?v=x", "release_filter": None},
    ],
)
def test_download_valid_release_filter(payload):
    response = _make_server().app.test_client().post(
        "/download", json=payload
    )
    assert response.status_code == 202


def test_download_release_filter_reaches_queued_session_record(tmp_path):
    server = _make_server()
    server._session_path = str(tmp_path / "session_state.json")
    response = server.app.test_client().post(
        "/download",
        json={
            "url": "https://music.youtube.com/@korn",
            "release_filter": "ep",
        },
    )
    assert response.status_code == 202
    loaded = server._session.load()
    assert loaded[0]["release_filter"] == "ep"


@pytest.mark.parametrize(
    "payload",
    [
        {"url": "https://www.youtube.com/watch?v=x"},
        {"url": "https://www.youtube.com/watch?v=x", "video_sort": "res,br"},
        {"url": "https://www.youtube.com/watch?v=x", "video_sort": "res,fps"},
        {"url": "https://www.youtube.com/watch?v=x", "video_sort": None},
    ],
)
def test_download_valid_video_sort(payload):
    response = _make_server().app.test_client().post("/download", json=payload)
    assert response.status_code == 202


def test_download_after_shutdown_returns_503():
    server = _make_server()
    server.shutdown()

    response = server.app.test_client().post("/download", json={"url": "https://www.youtube.com/watch?v=x"})
    assert response.status_code == 503


def test_download_dedup_active_url():
    server = _make_server()
    client = server.app.test_client()

    first = client.post(
        "/download", json={"url": "https://www.youtube.com/watch?v=same"}
    )
    second = client.post(
        "/download", json={"url": "https://www.youtube.com/watch?v=same"}
    )

    assert first.status_code == 202
    assert second.status_code == 202
    assert first.get_json()["task_id"] == second.get_json()["task_id"]
    assert server._resolve_executor.submit.call_count == 1
    assert server._executor.submit.call_count == 0


def test_download_options():
    response = _make_server().app.test_client().options("/download")
    assert response.status_code == 200
    assert response.get_data(as_text=True) == ""


def test_download_forwards_context_artist_to_worker():
    server = _make_server()
    response = server.app.test_client().post(
        "/download", json={"url": "https://www.youtube.com/watch?v=x", "context_artist": "Scriptz"}
    )

    assert response.status_code == 202
    args = server._resolve_executor.submit.call_args.args
    assert args[-2] == "Scriptz"


def test_download_blank_context_artist_becomes_none():
    server = _make_server()
    response = server.app.test_client().post(
        "/download", json={"url": "https://www.youtube.com/watch?v=x", "context_artist": "   "}
    )

    assert response.status_code == 202
    args = server._resolve_executor.submit.call_args.args
    assert args[-2] is None


def test_run_task_passes_context_artist_to_resolver():
    server = _make_server({"album_sleep_interval": 0})
    server.resolver.resolve.return_value = []
    task = server.tasks.create("url", "audio", "mp3")

    server._run_task(
        task.id, "url", DownloadMode.AUDIO, "mp3", None, "Scriptz"
    )

    _, kwargs = server.resolver.resolve.call_args
    assert kwargs["context_artist"] == "Scriptz"


# ---------------------------------------------------------------- /status
def test_status_empty():
    response = _make_server().app.test_client().get("/status")
    assert response.status_code == 200
    assert response.get_json() == {"tasks": []}


def test_status_after_create():
    server = _make_server()
    server.tasks.create("url", "audio", "mp3")

    response = server.app.test_client().get("/status")
    tasks = response.get_json()["tasks"]
    assert len(tasks) == 1
    assert tasks[0]["url"] == "url"


def test_status_one_exists():
    server = _make_server()
    record = server.tasks.create("url", "audio", "mp3")

    response = server.app.test_client().get(f"/status/{record.id}")
    body = response.get_json()
    assert response.status_code == 200
    assert body["id"] == record.id
    assert "created_at" not in body
    assert "finished_at" not in body


def test_status_one_missing():
    response = _make_server().app.test_client().get("/status/nope")
    assert response.status_code == 404
    assert response.get_json()["error"] == "Unknown task: nope"


# --------------------------------------------------------------- _run_task
def test_run_task_success_pipeline():
    server = _make_server({"album_sleep_interval": 0})
    server.resolver.resolve.return_value = [_make_group(2)]
    server.sorter.resolve.side_effect = lambda job: job
    def fake_group(group, progress, on_job_complete=None, on_job_failed=None):
        paths = ["p1", "p2"]
        for job, path in zip(group.jobs, paths):
            if on_job_complete is not None:
                on_job_complete(job, path)
        return paths, []

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    assert server.sorter.resolve.call_count == 2
    server.downloader.download_group_resilient.assert_called_once()
    assert server.post_processor.process.call_count == 2
    covers = [call.args[2] for call in server.post_processor.process.call_args_list]
    assert covers[0] is covers[1]
    server.post_processor.cleanup_cache.assert_called_once()
    assert server.tasks.get(task.id).status.value == "completed"


def test_log_final_batch_complete_cleans_cache_and_rows():
    server = _make_server()

    server._log_final_batch_complete(0)

    server.post_processor.cleanup_cache.assert_called_once_with()
    server.progress.retire_finished.assert_called_once_with()


def test_server_startup_prunes_missing_integrity_records(
    tmp_path,
):
    index_path = tmp_path / "integrity_index.json"
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / "kept.opus").write_bytes(b"x")
    writer = IntegrityIndex(index_path, flush_delay=10.0)
    writer.record("kept.opus", duration=1.0, size=1)
    writer.record("gone.opus", duration=2.0, size=2)
    writer.flush()

    server = _make_server(
        {"download_folder": str(downloads)},
        integrity_index_path=index_path,
    )
    server._index.flush()

    assert server._index.get("kept.opus") is not None
    assert server._index.get("gone.opus") is None
    data = json.loads(
        index_path.read_text(encoding="utf-8")
    )
    assert set(data) == {"kept.opus"}


def test_thumbnail_fetch_runs_outside_post_lock():
    import threading

    server = _make_server({"album_sleep_interval": 0})
    server.resolver.resolve.return_value = [_make_group(2)]
    server.sorter.resolve.side_effect = lambda job: job

    barrier = threading.Barrier(2, timeout=5)

    def fake_fetch(job):
        # Both downloads must reach this point concurrently. If the
        # fetch ran under post_lock the second thread could never
        # arrive and the barrier would break.
        barrier.wait()
        return b"thumb"

    server.post_processor.fetch_thumbnail.side_effect = fake_fetch

    def fake_group(group, progress, on_job_complete=None, on_job_failed=None):
        paths = ["p1", "p2"]
        threads = [
            threading.Thread(target=on_job_complete, args=(job, path))
            for job, path in zip(group.jobs, paths)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return paths, []

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    assert not barrier.broken
    assert server.post_processor.process.call_count == 2


def test_run_task_no_jobs_marks_failed():
    server = _make_server()
    server.resolver.resolve.return_value = []

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    record = server.tasks.get(task.id)
    assert record.status.value == "failed"
    assert "No jobs resolved" in record.error


def test_run_task_download_error_marks_failed():
    server = _make_server({"album_sleep_interval": 0})
    server.resolver.resolve.return_value = [_make_group(1)]
    server.sorter.resolve.side_effect = lambda job: job
    server.downloader.download_group_resilient.side_effect = RuntimeError("boom")

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    record = server.tasks.get(task.id)
    assert record.status.value == "failed"
    assert record.error == "boom"
    server.progress.log.assert_any_call("error", "Couldn't process url: boom")


def test_run_task_unhandled_downloader_exception_marks_failed():
    server = _make_server({"album_sleep_interval": 0})
    server.resolver.resolve.return_value = [_make_group(3)]
    server.sorter.resolve.side_effect = lambda job: job
    def fake_group(group, progress, on_job_complete=None, on_job_failed=None):
        paths = ["p1", "p2", "p3"]
        for job, path in zip(group.jobs, paths):
            if on_job_complete is not None:
                on_job_complete(job, path)
        return paths, []

    server.downloader.download_group_resilient.side_effect = fake_group
    server.post_processor.process.side_effect = Exception("bad cover")

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    assert server.post_processor.process.call_count == 1
    assert server.tasks.get(task.id).status.value == "failed"


def test_run_task_postprocess_failure_isolates_to_failed_track():
    server = _make_server({
        "album_sleep_interval": 0, "batch_retry_passes": 0,
    })
    server.resolver.resolve.return_value = [_make_group(3)]
    server.sorter.resolve.side_effect = lambda job: job

    def fake_group(group, progress, on_job_complete=None, on_job_failed=None):
        # Mirrors the new downloader contract: on_job_complete
        # exception -> on_job_failed(POSTPROCESS) + entry in failures.
        paths, failures = [], []
        for idx, job in enumerate(group.jobs):
            path = f"p{idx}"
            try:
                if on_job_complete is not None:
                    on_job_complete(job, path)
                paths.append(path)
            except Exception as exc:  # noqa: BLE001
                msg = f"postprocess: {exc}"
                if on_job_failed is not None:
                    on_job_failed(
                        job, msg, FailureCategory.POSTPROCESS
                    )
                failures.append(
                    (job, msg, FailureCategory.POSTPROCESS)
                )
        return paths, failures

    server.downloader.download_group_resilient.side_effect = fake_group
    server.post_processor.process.side_effect = Exception("bad cover")

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    assert server.post_processor.process.call_count == 3
    record = server.tasks.get(task.id)
    assert record.status.value == "completed"
    assert len(record.failed_tracks) == 3


def test_run_task_shutdown_before_start():
    server = _make_server()
    task = server.tasks.create("url", "audio", "mp3")
    server._shutdown_event.set()

    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    server.resolver.resolve.assert_not_called()
    record = server.tasks.get(task.id)
    assert record.status.value == "failed"
    assert record.error == "Server shutting down"


def test_run_task_shutdown_after_first_group():
    server = _make_server({"album_sleep_interval": 0})
    server.resolver.resolve.return_value = [_make_group(1), _make_group(2)]
    server.sorter.resolve.side_effect = lambda job: job
    server.downloader.download_group_resilient.side_effect = (
        lambda group, progress, on_job_complete=None, on_job_failed=None: (
            server._shutdown_event.set() or (["p1"], [])
        )
    )

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    assert server.downloader.download_group_resilient.call_count == 1
    assert server.tasks.get(task.id).status.value == "completed"


def test_run_task_cancelled_by_downloader_stop():
    server = _make_server({"album_sleep_interval": 0})
    server.resolver.resolve.return_value = [_make_group(1)]
    server.downloader.is_stopped.return_value = True

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    server.downloader.download_group_resilient.assert_not_called()
    assert server.tasks.get(task.id).status.value == "completed"


def test_run_task_saved_covers_per_release():
    server = _make_server({"album_sleep_interval": 0})
    server._group_window = lambda: 1
    server.resolver.resolve.return_value = [_make_group(2), _make_group(3)]
    server.sorter.resolve.side_effect = lambda job: job
    results = [["p1", "p2"], ["p3", "p4", "p5"]]

    def fake_group(group, progress, on_job_complete=None, on_job_failed=None):
        paths = results.pop(0)
        for job, path in zip(group.jobs, paths):
            if on_job_complete is not None:
                on_job_complete(job, path)
        return paths, []

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    calls = server.post_processor.process.call_args_list
    assert len(calls) == 5
    first_covers = calls[0].args[2]
    assert calls[1].args[2] is first_covers
    second_covers = calls[2].args[2]
    assert calls[4].args[2] is second_covers
    assert second_covers is not first_covers


def test_run_task_streams_downloaded_per_track():
    server = _make_server({"album_sleep_interval": 0})
    server.resolver.resolve.return_value = [_make_group(3)]
    server.sorter.resolve.side_effect = lambda job: job
    paths = ["p1", "p2", "p3"]

    def fake_group(group, progress, on_job_complete=None, on_job_failed=None):
        for job, path in zip(group.jobs, paths):
            if on_job_complete is not None:
                on_job_complete(job, path)
        return paths, []

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    assert server.post_processor.process.call_count == 3
    downloaded = [
        call
        for call in server.progress.log.call_args_list
        if call.args[0] == "info"
        and str(call.args[1]).startswith("Downloaded:")
    ]
    assert len(downloaded) == 3


    # --------------------------------------------------- _retry_failed_attempts
@pytest.mark.parametrize(
    "values,expected",
    [
        ({"batch_retry_passes": 0}, 0),
        ({"batch_retry_passes": 5}, 3),
        ({"batch_retry_passes": -1}, 0),
        ({"batch_retry_passes": "garbage"}, 0),
    ],
)
def test_retry_failed_attempts_config(values, expected):
    server = _make_server(values)
    assert server._retry_failed_attempts() == expected


def test_run_task_records_failed_tracks():
    server = _make_server(
        {"album_sleep_interval": 0, "batch_retry_passes": 0}
    )
    group = _make_group(1)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    job = group.jobs[0]

    def fake_group(group, progress, on_job_complete=None, on_job_failed=None):
        on_job_failed(job, "err", FailureCategory.UNKNOWN)
        return [], [(job, "err", FailureCategory.UNKNOWN)]

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    record = server.tasks.get(task.id)
    assert record.status.value == "completed"
    assert record.failed_tracks == [
        {"url": job.url, "title": job.title, "error": "err"}
    ]


def test_run_task_retry_pass_success():
    server = _make_server(
        {
            "album_sleep_interval": 0,
            "batch_retry_passes": 1,
        }
    )
    group = _make_group(1)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    job = group.jobs[0]
    calls = []

    def fake_group(group, progress, on_job_complete=None, on_job_failed=None):
        calls.append(group)
        if len(calls) == 1:
            on_job_failed(job, "err", FailureCategory.UNKNOWN)
            return [], [(job, "err", FailureCategory.UNKNOWN)]
        on_job_complete(job, "p1")
        return ["p1"], []

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    record = server.tasks.get(task.id)
    assert len(calls) == 2
    assert calls[1].type == ReleaseType.VARIOUS
    assert record.status.value == "completed"
    assert record.failed_tracks == []


def test_run_task_retry_pass_progress_never_exceeds_100():
    server = _make_server(
        {
            "album_sleep_interval": 0,
            "batch_retry_passes": 1,
        }
    )
    group = _make_group(1)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    job = group.jobs[0]
    calls = []

    def fake_group(
        group, progress, on_job_complete=None, on_job_failed=None,
    ):
        calls.append(group)
        if len(calls) == 1:
            on_job_failed(job, "err", FailureCategory.UNKNOWN)
            return [], [(job, "err", FailureCategory.UNKNOWN)]
        on_job_complete(job, "p1")
        return ["p1"], []

    server.downloader.download_group_resilient.side_effect = (
        fake_group
    )

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(
        task.id, "url", DownloadMode.AUDIO, "mp3", None
    )

    record = server.tasks.get(task.id)
    assert len(calls) == 2
    assert record.status.value == "completed"
    # Retry pass calls on_complete twice for total == 1.
    assert record.progress <= 100.0


def test_run_task_retry_exhausted():
    server = _make_server(
        {
            "album_sleep_interval": 0,
            "batch_retry_passes": 1,
        }
    )
    group = _make_group(1)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    job = group.jobs[0]
    calls = []

    def fake_group(group, progress, on_job_complete=None, on_job_failed=None):
        calls.append(group)
        on_job_failed(job, "err", FailureCategory.UNKNOWN)
        return [], [(job, "err", FailureCategory.UNKNOWN)]

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    record = server.tasks.get(task.id)
    assert len(calls) == 2
    assert record.status.value == "completed"
    assert record.failed_tracks == [
        {"url": job.url, "title": job.title, "error": "err"}
    ]


def test_run_task_retry_duplicates_avoided():
    server = _make_server(
        {
            "album_sleep_interval": 0,
            "batch_retry_passes": 2,
        }
    )
    group = _make_group(1)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    job = group.jobs[0]
    calls = []

    def fake_group(group, progress, on_job_complete=None, on_job_failed=None):
        calls.append(group)
        on_job_failed(job, "err", FailureCategory.UNKNOWN)
        return [], [(job, "err", FailureCategory.UNKNOWN)]

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    record = server.tasks.get(task.id)
    assert len(calls) == 3
    assert len(record.failed_tracks) == 1
    assert record.status.value == "completed"


def test_run_task_retry_task_skips_auto_retry():
    server = _make_server(
        {
            "album_sleep_interval": 0,
            "batch_retry_passes": 1,
        }
    )
    job = DownloadJob(url="u1", mode=DownloadMode.AUDIO, title="t1")
    group = ReleaseGroup(
        type=ReleaseType.VARIOUS,
        title="retry",
        artist="retry",
        jobs=[job],
    )
    server.sorter.resolve.side_effect = lambda j: j
    def fake_group(
        group, progress, on_job_complete=None, on_job_failed=None,
    ):
        if on_job_failed is not None:
            on_job_failed(job, "err", FailureCategory.UNKNOWN)
        return [], [(job, "err", FailureCategory.UNKNOWN)]

    server.downloader.download_group_resilient.side_effect = fake_group
    server.tasks.create("other", "audio", "mp3")

    task = server.tasks.create("retry-batch", "audio", "mp3")
    server._run_task(
        task.id,
        "retry-batch",
        DownloadMode.AUDIO,
        "mp3",
        None,
        groups=[group],
    )

    assert server.downloader.download_group_resilient.call_count == 1


    # ---------------------------------------------------------------- _pool_size
@pytest.mark.parametrize(
    "value,expected",
    [(5, 5), (-5, 1), ("garbage", 12), (0, 1)],
)
def test_pool_size(value, expected):
    server = _make_server({"max_concurrent_downloads": value})
    assert server._pool_size() == expected


def test_download_executor_uses_hard_max():
    from infra.config import HARD_MAX_CONCURRENT_DOWNLOADS

    server = RipthecaServer(
        resolver=Mock(spec=IResolver),
        downloader=Mock(spec=IDownloader),
        sorter=Mock(spec=Sorter),
        config=_make_config(),
        progress=Mock(spec=IProgressReporter),
        post_processor=Mock(spec=IPostProcessor),
    )
    try:
        assert (
            server._executor._max_workers
            == HARD_MAX_CONCURRENT_DOWNLOADS
        )
    finally:
        server._executor.shutdown(wait=False)
        server._resolve_executor.shutdown(wait=False)


def test_session_plan_uses_relative_paths(tmp_path):
    server = _make_server(
        {"download_folder": str(tmp_path)}
    )
    job = DownloadJob(
        url="u",
        mode=DownloadMode.AUDIO,
        title="t",
    )
    job.output_dir = str(tmp_path / "Artist" / "Album")
    job.filename_template = "01 - t.mp3"
    group = ReleaseGroup(
        type=ReleaseType.ALBUM,
        title="A",
        artist="B",
        jobs=[job],
    )
    plan = server._session_task_plan(
        "t1",
        "src",
        DownloadMode.AUDIO,
        "mp3",
        None,
        None,
        [group],
    )
    item = plan["releases"][0]["jobs"][0]
    assert item["output_dir"] == os.path.join(
        "Artist", "Album"
    )
    assert plan["base"] == str(tmp_path)


def test_groups_from_plan_skips_completed_and_failed(
    tmp_path,
):
    server = _make_server(
        {"download_folder": str(tmp_path)}
    )
    done_file = (
        tmp_path / "Artist" / "Album" / "01.mp3"
    )
    done_file.parent.mkdir(parents=True)
    done_file.write_text("x", encoding="utf-8")
    plan = {
        "id": "t1",
        "mode": "audio",
        "quality": "mp3",
        "base": str(tmp_path),
        "context_artist": None,
        "releases": [
            {
                "type": "album",
                "title": "A",
                "artist": "B",
                "jobs": [
                    {
                        "url": "done",
                        "title": "d",
                        "state": "done",
                        "path": os.path.relpath(
                            done_file, tmp_path
                        ),
                        "output_dir": "Artist/Album",
                        "filename_template": "01.mp3",
                    },
                    {
                        "url": "missing",
                        "title": "m",
                        "state": "done",
                        "path": "missing.mp3",
                        "output_dir": "Artist/Album",
                        "filename_template": "02.mp3",
                    },
                    {
                        "url": "pending",
                        "title": "p",
                        "state": "pending",
                        "output_dir": "Artist/Album",
                        "filename_template": "03.mp3",
                    },
                    {
                        "url": "failed",
                        "title": "f",
                        "state": "failed",
                    },
                ],
            }
        ],
    }

    groups = server._groups_from_plan(
        plan, DownloadMode.AUDIO, "mp3"
    )

    urls = [
        job.url
        for group in groups
        for job in group.jobs
    ]
    assert urls == ["missing", "pending"]
    assert groups[0].jobs[0].output_dir == str(
        tmp_path / "Artist" / "Album"
    )
    assert (
        groups[0].jobs[0].audio_format.value == "mp3"
    )


def test_adopt_existing_renames_same_tail_sibling(tmp_path):
    server = _make_server({"download_folder": str(tmp_path)})
    folder = tmp_path / "Channel"
    folder.mkdir()
    (folder / "01 - Song.mkv").write_bytes(b"x" * 4)
    job = DownloadJob(
        url="u", mode=DownloadMode.VIDEO, title="Song",
    )
    job.output_dir = str(folder)
    job.filename_template = "Song.mkv"
    group = ReleaseGroup(
        type=ReleaseType.VARIOUS,
        title="Channel",
        artist="A",
        jobs=[job],
    )
    groups, present = server._adopt_existing([group])
    assert present == 1
    assert groups == []
    assert (folder / "Song.mkv").is_file()
    assert not (folder / "01 - Song.mkv").exists()


def test_adopt_existing_target_counts_as_present(tmp_path):
    server = _make_server({"download_folder": str(tmp_path)})
    folder = tmp_path / "Channel"
    folder.mkdir()
    (folder / "Song.mkv").write_bytes(b"x" * 4)
    job = DownloadJob(
        url="u", mode=DownloadMode.VIDEO, title="Song",
    )
    job.output_dir = str(folder)
    job.filename_template = "Song.mkv"
    group = ReleaseGroup(
        type=ReleaseType.VARIOUS,
        title="Channel",
        artist="A",
        jobs=[job],
    )
    groups, present = server._adopt_existing([group])
    assert present == 1
    assert groups == []


def test_adopt_existing_keeps_new_job(tmp_path):
    server = _make_server({"download_folder": str(tmp_path)})
    folder = tmp_path / "Channel"
    folder.mkdir()
    job = DownloadJob(
        url="u", mode=DownloadMode.VIDEO, title="New",
    )
    job.output_dir = str(folder)
    job.filename_template = "New.mkv"
    group = ReleaseGroup(
        type=ReleaseType.VARIOUS,
        title="Channel",
        artist="A",
        jobs=[job],
    )
    groups, present = server._adopt_existing([group])
    assert present == 0
    assert [j.url for g in groups for j in g.jobs] == ["u"]


def test_adopt_existing_moves_index_entry(tmp_path):
    base = tmp_path / "download"
    folder = base / "Channel"
    folder.mkdir(parents=True)
    (folder / "01 - Song.mkv").write_bytes(b"x" * 4)
    index_path = tmp_path / "integrity_index.json"
    index = IntegrityIndex(index_path, flush_delay=10.0)
    index.record("Channel/01 - Song.mkv", duration=42.0, size=4)
    index.flush()
    server = _make_server(
        {"download_folder": str(base)},
        integrity_index_path=index_path,
    )
    job = DownloadJob(url="u", mode=DownloadMode.VIDEO, title="Song")
    job.output_dir = str(folder)
    job.filename_template = "Song.mkv"
    group = ReleaseGroup(
        type=ReleaseType.VARIOUS,
        title="Channel",
        artist="A",
        jobs=[job],
    )
    groups, present = server._adopt_existing([group])
    assert present == 1
    data = json.loads(index_path.read_text(encoding="utf-8"))
    assert "Channel/01 - Song.mkv" not in data
    assert data["Channel/Song.mkv"] == {"size": 4, "duration": 42.0}


def test_adopt_existing_keeps_real_date_over_placeholder(tmp_path):
    base = tmp_path / "download"
    folder = base / "Playlist"
    folder.mkdir(parents=True)
    existing = folder / "2021.01.01 - V1.mp4"
    existing.write_bytes(b"x" * 8)
    server = _make_server({"download_folder": str(base)})
    job = DownloadJob(url="u", mode=DownloadMode.VIDEO, title="V1")
    job.output_dir = str(folder)
    job.filename_template = "0000.00.00 - V1.mp4"
    group = ReleaseGroup(
        type=ReleaseType.VARIOUS,
        title="Playlist",
        artist="A",
        jobs=[job],
    )
    groups, present = server._adopt_existing([group])
    assert present == 1
    assert groups == []
    assert existing.is_file()
    assert not (folder / "0000.00.00 - V1.mp4").exists()


def test_adopt_existing_does_not_steal_same_tail(tmp_path):
    folder = tmp_path / "release"
    folder.mkdir()
    first = folder / "01 - Intro.opus"
    first.write_bytes(b"x" * 4)
    server = _make_server({"download_folder": str(tmp_path)})
    jobs = []
    for name in ("01 - Intro.opus", "02 - Intro.opus"):
        job = DownloadJob(
            url=name, mode=DownloadMode.AUDIO, title="Intro"
        )
        job.output_dir = str(folder)
        job.filename_template = name
        jobs.append(job)
    group = ReleaseGroup(
        type=ReleaseType.ALBUM,
        title="Album",
        artist="A",
        jobs=jobs,
    )
    groups, present = server._adopt_existing([group])
    assert present == 1
    assert [
        job.filename_template
        for g in groups
        for job in g.jobs
    ] == ["02 - Intro.opus"]
    assert first.is_file()
    assert not (folder / "02 - Intro.opus").exists()


def test_adopt_existing_skips_empty_target(tmp_path):
    folder = tmp_path / "Channel"
    folder.mkdir()
    target = folder / "Song.mkv"
    target.write_bytes(b"")
    server = _make_server({"download_folder": str(tmp_path)})
    job = DownloadJob(url="u", mode=DownloadMode.VIDEO, title="Song")
    job.output_dir = str(folder)
    job.filename_template = "Song.mkv"
    group = ReleaseGroup(
        type=ReleaseType.VARIOUS,
        title="Channel",
        artist="A",
        jobs=[job],
    )
    groups, present = server._adopt_existing([group])
    assert present == 0
    assert [j.url for g in groups for j in g.jobs] == ["u"]
    assert target.is_file()


def test_adopt_existing_rejects_index_size_mismatch(tmp_path):
    base = tmp_path / "download"
    folder = base / "Channel"
    folder.mkdir(parents=True)
    existing = folder / "01 - Song.mkv"
    existing.write_bytes(b"x" * 4)
    index_path = tmp_path / "integrity_index.json"
    index = IntegrityIndex(index_path, flush_delay=10.0)
    index.record("Channel/01 - Song.mkv", duration=42.0, size=999)
    index.flush()
    server = _make_server(
        {"download_folder": str(base)},
        integrity_index_path=index_path,
    )
    job = DownloadJob(url="u", mode=DownloadMode.VIDEO, title="Song")
    job.output_dir = str(folder)
    job.filename_template = "Song.mkv"
    group = ReleaseGroup(
        type=ReleaseType.VARIOUS,
        title="Channel",
        artist="A",
        jobs=[job],
    )
    groups, present = server._adopt_existing([group])
    assert present == 0
    assert [j.url for g in groups for j in g.jobs] == ["u"]
    assert existing.is_file()
    assert not (folder / "Song.mkv").exists()


def test_adopt_existing_matches_nfkc_tail(tmp_path):
    folder = tmp_path / "Channel"
    folder.mkdir()
    existing = folder / "\uff33\uff4f\uff4e\uff47.mkv"
    existing.write_bytes(b"x" * 4)
    server = _make_server({"download_folder": str(tmp_path)})
    job = DownloadJob(url="u", mode=DownloadMode.VIDEO, title="Song")
    job.output_dir = str(folder)
    job.filename_template = "Song.mkv"
    group = ReleaseGroup(
        type=ReleaseType.VARIOUS,
        title="Channel",
        artist="A",
        jobs=[job],
    )
    groups, present = server._adopt_existing([group])
    assert present == 1
    assert (folder / "Song.mkv").is_file()
    assert not existing.exists()


def test_adopt_existing_matches_decorated_title_without_rename(
    tmp_path,
):
    folder = tmp_path / "Channel"
    folder.mkdir()
    existing = folder / "Song (Official Video).mp3"
    existing.write_bytes(b"x" * 4)
    server = _make_server({"download_folder": str(tmp_path)})
    job = DownloadJob(url="u", mode=DownloadMode.AUDIO, title="Song")
    job.output_dir = str(folder)
    job.filename_template = "Song.mp3"
    group = ReleaseGroup(
        type=ReleaseType.VARIOUS,
        title="Channel",
        artist="A",
        jobs=[job],
    )
    groups, present = server._adopt_existing([group])
    assert present == 1
    assert groups == []
    assert existing.is_file()
    assert not (folder / "Song.mp3").exists()


def test_adopt_existing_does_not_adopt_overwrite_suffix(tmp_path):
    folder = tmp_path / "Album"
    folder.mkdir()
    existing = folder / "01 - Track 1.mp3"
    existing.write_bytes(b"x" * 4)
    server = _make_server({"download_folder": str(tmp_path)})
    job = DownloadJob(
        url="u", mode=DownloadMode.AUDIO, title="Track 1"
    )
    job.output_dir = str(folder)
    job.filename_template = "01 - Track 1_1.mp3"
    group = ReleaseGroup(
        type=ReleaseType.ALBUM,
        title="Album",
        artist="A",
        jobs=[job],
    )
    groups, present = server._adopt_existing([group])
    assert present == 0
    assert [j.url for g in groups for j in g.jobs] == ["u"]
    assert not (folder / "01 - Track 1_1.mp3").exists()


def test_collect_startup_session_accepts(tmp_path):
    server = _make_server()
    server._session_path = str(
        tmp_path / "session_state.json"
    )
    server._session.register_task(
        {
            "id": "t1",
            "source_url": "src",
            "mode": "audio",
            "quality": "mp3",
            "base": str(tmp_path),
            "releases": [
                {
                    "jobs": [
                        {
                            "url": "u",
                            "state": "pending",
                        }
                    ]
                }
            ],
        }
    )
    server.progress.ask_yn.return_value = True

    tasks = server.collect_startup_session()

    assert tasks and tasks[0]["id"] == "t1"
    server.progress.ask_yn.assert_called_once()


def test_pending_session_items_skip_files_on_disk(tmp_path):
    server = _make_server()
    task = {
        "base": str(tmp_path),
        "releases": [
            {
                "jobs": [
                    {
                        "url": "u1",
                        "state": "pending",
                        "path": "one.mp3",
                    },
                    {
                        "url": "u2",
                        "state": "pending",
                        "path": "two.mp3",
                    },
                ]
            }
        ],
    }
    (tmp_path / "one.mp3").write_text("x")

    items = server._pending_session_items(task)

    assert [item["url"] for item in items] == ["u2"]


def test_pending_session_items_skip_planned_file(tmp_path):
    server = _make_server({"download_folder": str(tmp_path)})
    target = tmp_path / "Artist" / "Album" / "01.mp3"
    target.parent.mkdir(parents=True)
    target.write_text("x", encoding="utf-8")
    task = {
        "base": str(tmp_path),
        "releases": [
            {
                "jobs": [
                    {
                        "url": "u1",
                        "state": "pending",
                        "output_dir": "Artist/Album",
                        "filename_template": "01.mp3",
                    },
                    {
                        "url": "u2",
                        "state": "pending",
                        "output_dir": "Artist/Album",
                        "filename_template": "02.mp3",
                    },
                ]
            }
        ],
    }

    items = server._pending_session_items(task)

    assert [item["url"] for item in items] == ["u2"]


def test_groups_from_plan_skips_pending_and_cancelled_with_file(
    tmp_path,
):
    server = _make_server({"download_folder": str(tmp_path)})
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    (folder / "01.mp3").write_text("x", encoding="utf-8")
    (folder / "02.mp3").write_text("x", encoding="utf-8")
    plan = {
        "id": "t1",
        "mode": "audio",
        "quality": "mp3",
        "base": str(tmp_path),
        "context_artist": None,
        "releases": [
            {
                "type": "album",
                "title": "A",
                "artist": "B",
                "jobs": [
                    {
                        "url": "pending-done",
                        "title": "p",
                        "state": "pending",
                        "output_dir": "Artist/Album",
                        "filename_template": "01.mp3",
                    },
                    {
                        "url": "cancelled-done",
                        "title": "c",
                        "state": "cancelled",
                        "output_dir": "Artist/Album",
                        "filename_template": "02.mp3",
                    },
                    {
                        "url": "pending-missing",
                        "title": "m",
                        "state": "pending",
                        "output_dir": "Artist/Album",
                        "filename_template": "03.mp3",
                    },
                ],
            }
        ],
    }

    groups = server._groups_from_plan(
        plan, DownloadMode.AUDIO, "mp3"
    )

    urls = [
        job.url for group in groups for job in group.jobs
    ]
    assert urls == ["pending-missing"]


def test_resume_from_session_adopts_same_tail_sibling(tmp_path):
    server = _make_server({"download_folder": str(tmp_path)})
    server._session_path = str(
        tmp_path / "session_state.json"
    )
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    (folder / "01 - Song.mp3").write_bytes(b"x" * 4)
    plan = {
        "id": "old",
        "source_url": "src",
        "mode": "audio",
        "quality": "mp3",
        "base": str(tmp_path),
        "releases": [
            {
                "type": "album",
                "title": "A",
                "artist": "B",
                "jobs": [
                    {
                        "url": "u",
                        "title": "Song",
                        "state": "pending",
                        "output_dir": "Artist/Album",
                        "filename_template": "Song.mp3",
                    }
                ],
            }
        ],
    }

    server.resume_from_session([plan])

    server._executor.submit.assert_not_called()
    assert (folder / "Song.mp3").is_file()
    assert not (folder / "01 - Song.mp3").exists()


def test_submit_batch_retry_adopts_job_on_disk(tmp_path):
    server = _make_server({"download_folder": str(tmp_path)})
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    (folder / "01 - Song.mp3").write_bytes(b"x" * 4)
    job = DownloadJob(
        url="u1", mode=DownloadMode.AUDIO, title="Song"
    )
    job.output_dir = str(folder)
    job.filename_template = "Song.mp3"
    server._save_retry_candidates([(job, "err")])

    server._submit_batch_retry([(job, "err")])

    server._executor.submit.assert_not_called()
    assert (
        server._load_retry_candidates(suppress_warnings=True)
        == []
    )
    assert (folder / "Song.mp3").is_file()


def test_resume_from_retry_skips_job_on_disk(tmp_path):
    server = _make_server({"download_folder": str(tmp_path)})
    folder = tmp_path / "Channel"
    folder.mkdir()
    (folder / "Song.mp3").write_bytes(b"x" * 4)
    job = DownloadJob(
        url="u", mode=DownloadMode.AUDIO, title="Song"
    )
    job.output_dir = str(folder)
    job.filename_template = "Song.mp3"

    server.resume_from_retry([job])

    server._executor.submit.assert_not_called()
    server._resolve_executor.submit.assert_not_called()


def test_deferred_session_submits_once(tmp_path):
    server = _make_server()
    task = {
        "id": "t1",
        "mode": "audio",
        "quality": "mp3",
        "base": str(tmp_path),
        "releases": [
            {"jobs": [{"url": "u", "state": "pending"}]}
        ],
    }
    server.resume_from_session = Mock()
    server.defer_session_resume([task])

    assert server._resume_deferred_session() is True
    server.resume_from_session.assert_called_once()
    assert server._resume_deferred_session() is False


def test_collect_startup_session_declines_clears(
    tmp_path,
):
    server = _make_server()
    server._session_path = str(
        tmp_path / "session_state.json"
    )
    server._session.register_task(
        {
            "id": "t1",
            "releases": [
                {
                    "jobs": [
                        {
                            "url": "u",
                            "state": "pending",
                        }
                    ]
                }
            ],
        }
    )
    server.progress.ask_yn.return_value = False

    assert server.collect_startup_session() == []
    assert server._session.load() == []


def test_persist_shutdown_state_writes_manifest_on_drain(
    tmp_path,
):
    server = _make_server()
    server._session_path = str(
        tmp_path / "session_state.json"
    )
    server._draining = True
    server._pending_tasks = [
        (
            "https://example.com/a",
            DownloadMode.AUDIO,
            "mp3",
            None,
            None,
        )
    ]

    server._persist_shutdown_state()

    loaded = server._session.load()
    assert loaded[0]["state"] == "queued"
    assert loaded[0]["source_url"] == (
        "https://example.com/a"
    )
    assert server._load_retry_candidates() == []


def test_submit_download_writes_queued_session_record(tmp_path):
    server = _make_server()
    server._session_path = str(tmp_path / "session_state.json")

    task = server._submit_download(
        "https://example.com/a", DownloadMode.AUDIO, "mp3", None, None
    )

    loaded = server._session.load()
    assert loaded[0]["id"] == task.id
    assert loaded[0]["state"] == "queued"
    assert loaded[0]["source_url"] == "https://example.com/a"


def test_resolve_failure_replaces_queued_record(tmp_path):
    server = _make_server({"album_sleep_interval": 0})
    server._session_path = str(tmp_path / "session_state.json")
    server.resolver.resolve.side_effect = RuntimeError("boom")
    task = server._submit_download(
        "https://example.com/a", DownloadMode.AUDIO, "mp3", None, None
    )

    server._resolve_then_run(
        task.id, "https://example.com/a", DownloadMode.AUDIO, "mp3", None
    )

    assert server._session.load() == []
    records = server._load_retry_candidates(suppress_warnings=True)
    assert records and records[0]["job"].resolve_failed is True


def test_drain_guard_keeps_queued_record(tmp_path):
    server = _make_server()
    server._session_path = str(tmp_path / "session_state.json")
    task = server._submit_download(
        "https://example.com/a", DownloadMode.AUDIO, "mp3", None, None
    )
    server._draining = True

    server._resolve_then_run(
        task.id, "https://example.com/a", DownloadMode.AUDIO, "mp3", None
    )

    loaded = server._session.load()
    assert loaded[0]["state"] == "queued"


def test_empty_resolve_removes_queued_record(tmp_path):
    server = _make_server()
    server._session_path = str(tmp_path / "session_state.json")
    server.resolver.resolve.return_value = []
    task = server._submit_download(
        "https://example.com/a", DownloadMode.AUDIO, "mp3", None, None
    )

    server._resolve_then_run(
        task.id, "https://example.com/a", DownloadMode.AUDIO, "mp3", None
    )

    assert server._session.load() == []


def test_resume_from_session_requeues_record(tmp_path):
    server = _make_server()
    server._session_path = str(tmp_path / "session_state.json")
    server._session.register_task(
        {
            "id": "old-id",
            "source_url": "https://example.com/a",
            "mode": "audio",
            "quality": "mp3",
            "video_sort": None,
            "context_artist": None,
            "base": str(tmp_path),
            "state": "queued",
            "releases": [],
        }
    )

    server.resume_from_session(server._session.load())

    loaded = server._session.load()
    assert len(loaded) == 1
    assert loaded[0]["state"] == "queued"
    assert loaded[0]["source_url"] == "https://example.com/a"


def test_unfinished_session_items_counts_pending(tmp_path):
    server = _make_server(
        {"download_folder": str(tmp_path)}
    )
    server._session_path = str(
        tmp_path / "session_state.json"
    )
    server._session.register_task(
        {
            "id": "t1",
            "source_url": "src",
            "mode": "audio",
            "quality": "mp3",
            "base": str(tmp_path),
            "releases": [
                {
                    "type": "album",
                    "title": "A",
                    "artist": "B",
                    "jobs": [
                        {
                            "url": "u",
                            "title": "t",
                            "state": "pending",
                        }
                    ],
                }
            ],
        }
    )

    assert server.unfinished_session_items() == 1
    server._session.remove_task("t1")
    assert server.unfinished_session_items() == 0


def test_resume_from_session_submits_run_task(tmp_path):
    server = _make_server(
        {"download_folder": str(tmp_path)}
    )
    server._session_path = str(
        tmp_path / "session_state.json"
    )
    plan = {
        "id": "old",
        "source_url": "src",
        "mode": "audio",
        "quality": "mp3",
        "base": str(tmp_path),
        "releases": [
            {
                "type": "album",
                "title": "A",
                "artist": "B",
                "jobs": [
                    {
                        "url": "u",
                        "title": "t",
                        "state": "pending",
                        "output_dir": "Artist/Album",
                        "filename_template": "01.mp3",
                    }
                ],
            }
        ],
    }

    server.resume_from_session([plan])

    server._executor.submit.assert_called_once()
    args = server._executor.submit.call_args.args
    kwargs = server._executor.submit.call_args.kwargs
    assert args[1] != "old"
    assert kwargs["session_base"] == str(tmp_path)
    assert [t["id"] for t in server._session.load()] == [args[1]]


def test_completed_resume_clears_session_plan(tmp_path):
    server = _make_server(
        {"download_folder": str(tmp_path)}
    )
    server._session_path = str(
        tmp_path / "session_state.json"
    )
    server.downloader.is_draining.return_value = False
    plan = {
        "id": "old",
        "source_url": "src",
        "mode": "audio",
        "quality": "mp3",
        "base": str(tmp_path),
        "releases": [
            {
                "type": "album",
                "title": "A",
                "artist": "B",
                "jobs": [
                    {
                        "url": "u",
                        "title": "t",
                        "state": "pending",
                        "output_dir": "Artist/Album",
                        "filename_template": "01.mp3",
                    }
                ],
            }
        ],
    }

    server.resume_from_session([plan])
    resumed_id = server._executor.submit.call_args.args[1]
    assert [t["id"] for t in server._session.load()] == [
        resumed_id
    ]

    server._runner._finalize_task(resumed_id, [])

    assert server._session.load() == []


def test_safe_quit_drains_and_logs(mocker):
    server = _make_server()
    thread = mocker.patch("server.app.threading.Thread")

    server.safe_quit()

    assert server._draining is True
    server.downloader.drain.assert_called_once()
    server.progress.log.assert_not_called()
    thread.return_value.start.assert_called_once()


def test_drain_then_stop_shuts_down_when_idle(mocker):
    server = _make_server()
    server.tasks.active_count = Mock(return_value=0)
    server.shutdown = Mock()

    server._drain_then_stop()

    server.shutdown.assert_called_once()


def test_drain_then_stop_waits_for_active_downloads(mocker):
    server = _make_server()
    counts = [2, 1, 0]
    server.tasks.active_count = Mock(side_effect=lambda: counts.pop(0))
    server.shutdown = Mock()
    sleep = mocker.patch("server.app.time.sleep")

    server._drain_then_stop()

    assert sleep.call_count == 2
    server.shutdown.assert_called_once()
    assert not any(
        "deadline reached" in str(call.args[1])
        for call in server.progress.log.call_args_list
    )


def test_drain_then_stop_does_not_force_shutdown():
    server = _make_server()
    server.tasks.active_count = Mock(return_value=3)
    server.shutdown = Mock()
    server._shutdown_event.set()

    server._drain_then_stop()

    server.shutdown.assert_called_once()
    assert not any(
        "deadline reached" in str(call.args[1])
        for call in server.progress.log.call_args_list
    )


def test_draining_suppresses_all_done_prompt():
    server = _make_server()
    server._draining = True

    server._maybe_notify_all_done()

    server.progress.ask_yn.assert_not_called()


def test_safe_quit_passes_callback_to_thread(mocker):
    server = _make_server()
    thread = mocker.patch(
        "server.app.threading.Thread"
    )
    callback = Mock()

    server.safe_quit(callback)

    assert thread.call_args.kwargs["args"] == (callback,)


def test_drain_then_stop_invokes_callback(mocker):
    server = _make_server()
    server.tasks.active_count = Mock(return_value=0)
    server.shutdown = Mock()
    callback = Mock()

    server._drain_then_stop(callback)

    server.shutdown.assert_called_once()
    callback.assert_called_once()


def test_resolve_pool_size_is_constant():
    server = _make_server()
    assert server._resolve_pool_size() == 2


def test_download_routes_through_resolve_lane():
    server = _make_server()

    response = server.app.test_client().post("/download", json={"url": "https://www.youtube.com/watch?v=x"})

    assert response.status_code == 202
    server._resolve_executor.submit.assert_called_once()
    args = server._resolve_executor.submit.call_args.args
    assert args[0] == server._resolve_then_run
    server._executor.submit.assert_not_called()


def test_resolve_then_run_counts_planned_and_hands_off():
    server = _make_server({"album_sleep_interval": 0})
    group = _make_group(3)
    server.resolver.resolve.return_value = [group]
    task = server.tasks.create("url", "audio", "mp3")

    server._resolve_then_run(
        task.id, "url", DownloadMode.AUDIO, "mp3", None, "Scriptz"
    )

    server.progress.set_stats.assert_called_with(planned=3)
    server._executor.submit.assert_called_once()
    args = server._executor.submit.call_args.args
    assert args[0] == server._run_task
    assert args[7] == [group]
    assert args[8] is True
    resolved_with = server.resolver.resolve.call_args.kwargs
    assert resolved_with["context_artist"] == "Scriptz"
    assert server.tasks.get(task.id).status.value == "queued"


def test_resolve_then_run_drain_during_resolve_does_not_count_planned():
    server = _make_server({"album_sleep_interval": 0})
    group = _make_group(3)

    def resolve_during_drain(*_args, **_kwargs):
        server._draining = True
        return [group]

    server.resolver.resolve.side_effect = resolve_during_drain
    task = server.tasks.create("url", "audio", "mp3")

    server._resolve_then_run(
        task.id, "url", DownloadMode.AUDIO, "mp3", None
    )

    server.progress.set_stats.assert_not_called()
    server._executor.submit.assert_not_called()
    assert server._batch_planned == 0


def test_resolve_then_run_marks_failed_on_resolver_error():
    server = _make_server({"album_sleep_interval": 0})
    server.resolver.resolve.side_effect = RuntimeError("boom")
    task = server.tasks.create("url", "audio", "mp3")

    server._resolve_then_run(
        task.id, "url", DownloadMode.AUDIO, "mp3", None
    )

    record = server.tasks.get(task.id)
    assert record.status.value == "failed"
    assert "boom" in record.error
    server._executor.submit.assert_not_called()


def test_resolve_failure_records_resolve_candidate():
    server = _make_server({"album_sleep_interval": 0})
    server.resolver.resolve.side_effect = ConnectionError("no network")
    task = server.tasks.create("url", "audio", "mp3")

    server._resolve_then_run(
        task.id, "url", DownloadMode.AUDIO, "mp3", None
    )

    records = server._load_retry_candidates(suppress_warnings=True)
    assert len(records) == 1
    assert records[0]["job"].resolve_failed is True
    assert records[0]["job"].url == "url"
    assert records[0]["category"] is FailureCategory.RESOLVE


def test_resolve_failure_raises_all_done_prompt():
    server = _make_server({"album_sleep_interval": 0})
    server.resolver.resolve.side_effect = ConnectionError("no network")
    task = server.tasks.create("url", "audio", "mp3")

    server._resolve_then_run(
        task.id, "url", DownloadMode.AUDIO, "mp3", None
    )

    server.progress.ask_yn.assert_called_once()
    logged = [call.args for call in server.progress.log.call_args_list]
    assert ("error", "  url") in logged


def test_resolve_success_prunes_parked_candidate():
    server = _make_server({"album_sleep_interval": 0})
    server.resolver.resolve.return_value = [_make_group(1)]
    placeholder = server._resolve_placeholder_job(
        "url", DownloadMode.AUDIO, "mp3", None, None
    )
    server._save_retry_candidates([(placeholder, "no network")])
    task = server.tasks.create("url", "audio", "mp3")

    server._resolve_then_run(
        task.id, "url", DownloadMode.AUDIO, "mp3", None
    )

    assert server._load_retry_candidates(suppress_warnings=True) == []


def test_retry_batch_resubmits_resolve_failed_job():
    server = _make_server({"album_sleep_interval": 0})
    url = "https://music.youtube.com/browse/MPADUC"
    job = DownloadJob(
        url=url, mode=DownloadMode.AUDIO, title=url,
        resolve_failed=True,
    )

    server._submit_batch_retry([(job, "no network")])

    args = server._resolve_executor.submit.call_args.args
    assert args[0] == server._resolve_then_run
    assert args[2] == url
    server._executor.submit.assert_not_called()


def test_resolve_failed_record_bypasses_track_url_filter():
    server = _make_server()
    parked_url = "https://music.youtube.com/browse/MPADUC"
    legacy_url = "https://music.youtube.com/browse/MPAOTHER"
    parked = DownloadJob(
        url=parked_url, mode=DownloadMode.AUDIO, title=parked_url,
        resolve_failed=True,
    )
    legacy = DownloadJob(
        url=legacy_url, mode=DownloadMode.AUDIO, title=legacy_url,
    )

    server._save_retry_candidates(
        [(parked, "no network"), (legacy, "no network")]
    )

    records = server._load_retry_candidates(suppress_warnings=True)
    assert [record["job"].url for record in records] == [parked_url]


def test_run_task_precount_skips_planned_stats():
    server = _make_server({"album_sleep_interval": 0})
    server.sorter.resolve.side_effect = lambda job: job
    server.downloader.download_group_resilient.return_value = ([], [])
    task = server.tasks.create("url", "audio", "mp3")

    server._run_task(
        task.id, "url", DownloadMode.AUDIO, "mp3", None,
        groups=[_make_group(2)], planned_counted=True,
    )

    planned_calls = [
        call for call in server.progress.set_stats.call_args_list
        if "planned" in call.kwargs
    ]
    assert planned_calls == []


def test_run_task_shutdown_interrupts_album_sleep():
    import time as _time

    server = _make_server({"album_sleep_interval": 5})
    server.resolver.resolve.return_value = [
        _make_group(1), _make_group(1)
    ]

    def fake_download(group, progress, on_job_complete=None,
                      on_job_failed=None):
        server._shutdown_event.set()
        return (["p1"], [])

    server.downloader.download_group_resilient = fake_download
    task = server.tasks.create("url", "audio", "mp3")
    start = _time.monotonic()
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)
    assert _time.monotonic() - start < 0.5


# --------------------------------------------------------- _album_sleep_seconds
@pytest.mark.parametrize(
    "value,expected",
    [(5, 5.0), (-1, 0.0), ("garbage", 3.0)],
)
def test_album_sleep_seconds(value, expected):
    server = _make_server({"album_sleep_interval": value})
    assert server._album_sleep_seconds() == expected


# --------------------------------------------------------- _group_window
@pytest.mark.parametrize(
    "value,expected",
    [(4, 4), (0, 1), ("garbage", 2), (99, 8)],
)
def test_group_window_reads_config(value, expected):
    server = _make_server({"release_group_window": value})
    assert server._group_window() == expected


# ---------------------------------------------------------------- shutdown
def test_shutdown_calls_dependencies():
    server = _make_server()
    executor = server._executor
    resolve_executor = server._resolve_executor

    server.shutdown()

    assert server._shutdown_event.is_set()
    server.downloader.stop.assert_called_once()
    executor.shutdown.assert_called_once()
    resolve_executor.shutdown.assert_called_once()
    assert server._executor is None
    assert server._resolve_executor is None


def test_shutdown_twice_is_idempotent():
    server = _make_server()
    server.shutdown()
    server.shutdown()

    assert server.downloader.stop.call_count == 2
    assert server._executor is None


def test_shutdown_when_executor_none():
    server = _make_server()
    server._executor = None

    server.shutdown()

    assert server._shutdown_event.is_set()


# -------------------------------------------------------------------- run
def test_run_calls_app_run():
    server = _make_server()
    server.app.run = Mock()

    server.run()

    server.app.run.assert_called_once_with(
        host="127.0.0.1", port=5000, threaded=True
    )


# ------------------------------------------------------- _is_allowed_origin
def test_is_allowed_origin():
    assert _is_allowed_origin("https://youtube.com") is False
    assert _is_allowed_origin("https://music.youtube.com") is False
    assert _is_allowed_origin("moz-extension://x") is True
    assert _is_allowed_origin("chrome-extension://x") is True
    assert _is_allowed_origin("https://evil.com") is False
    assert _is_allowed_origin("") is False


# ------------------------------------------------------------ _shorten_path
def test_shorten_path_inside_download_folder():
    folder = os.path.expanduser("~/Downloads")
    server = _make_server({"download_folder": folder})
    full = os.path.join(folder, "Artist", "Album", "01.mp3")
    assert server._shorten_path(full) == os.path.join(
        "Artist", "Album", "01.mp3"
    )


def test_shorten_path_outside_folder_returns_original():
    folder = os.path.expanduser("~/Downloads")
    server = _make_server({"download_folder": folder})
    outside = os.path.abspath(os.path.join(os.sep, "tmp", "outside.mp3"))
    assert server._shorten_path(outside) == outside


# ------------------------------------------------- _maybe_notify_all_done
def test_maybe_notify_all_done_first_time():
    server = _make_server()
    record = server.tasks.create("url", "audio", "mp3")
    server.tasks.mark_completed(record.id)
    server._maybe_notify_all_done()
    server.progress.log.assert_called_once_with(
        "success", "All downloads complete"
    )


def test_maybe_notify_all_done_idempotent():
    server = _make_server()
    record = server.tasks.create("url", "audio", "mp3")
    server.tasks.mark_completed(record.id)
    server._maybe_notify_all_done()
    server._maybe_notify_all_done()
    assert server.progress.log.call_count == 1


def test_maybe_notify_all_done_skipped_when_running():
    server = _make_server()
    done = server.tasks.create("u1", "audio", "mp3")
    server.tasks.mark_completed(done.id)
    server.tasks.create("u2", "audio", "mp3")
    server._maybe_notify_all_done()
    server.progress.log.assert_not_called()


def test_maybe_notify_all_done_warns_while_running_with_failures(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    job, err = _failed_job()
    server._save_retry_candidates([(job, err)])
    server._increment_failed_counter(1)
    server.tasks.create("u", "audio", "mp3")  # status=queued
    server._maybe_notify_all_done()
    warnings = [
        call.args[1]
        for call in server.progress.log.call_args_list
        if call.args[0] == "warning"
    ]
    assert any(
        "waiting for retry —" in w and "task" in w
        for w in warnings
    )


def test_maybe_notify_all_done_warns_once_per_failed_count(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    job1, err = _failed_job("u1")
    job2, _ = _failed_job("u2")
    server._save_retry_candidates([(job1, err)])
    server._increment_failed_counter(1)
    server.tasks.create("u", "audio", "mp3")
    # First warning
    server._maybe_notify_all_done()
    first_count = sum(
        1 for c in server.progress.log.call_args_list
        if c.args[0] == "warning"
        and "waiting for retry —" in c.args[1]
    )
    assert first_count == 1
    # Same state → no new warning
    server._maybe_notify_all_done()
    second_count = sum(
        1 for c in server.progress.log.call_args_list
        if c.args[0] == "warning"
        and "waiting for retry —" in c.args[1]
    )
    assert second_count == 1
    # New failure → new warning (epoch is bumped by _persist_failures)
    server._persist_failures([(job2, "err2")], silent=True)
    server._increment_failed_counter(1)
    server._maybe_notify_all_done()
    third_count = sum(
        1 for c in server.progress.log.call_args_list
        if c.args[0] == "warning"
        and "waiting for retry —" in c.args[1]
    )
    assert third_count == 2


def test_maybe_notify_all_done_no_running_warning_when_no_failures(
    tmp_path,
):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server.tasks.create("u", "audio", "mp3")  # running/queued
    server._maybe_notify_all_done()
    assert not any(
        "waiting for retry —" in str(c.args[1] if len(c.args) > 1 else "")
        for c in server.progress.log.call_args_list
    )


def test_submit_download_resets_running_warning(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server._all_done_notified = True
    server._last_warned_epoch = 5
    server.app.test_client().post(
        "/download", json={"url": "https://www.youtube.com/watch?v=x"}
    )
    assert server._last_warned_epoch == -1


def test_on_failed_does_not_invoke_maybe_notify_all_done(mocker):
    server = _make_server(
        {"album_sleep_interval": 0, "batch_retry_passes": 0}
    )
    group = _make_group(1)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    job = group.jobs[0]
    spy = mocker.patch.object(server, "_maybe_notify_all_done")

    def fake_group(group, progress, on_job_complete=None,
                   on_job_failed=None):
        if on_job_failed is not None:
            on_job_failed(job, "err", FailureCategory.UNKNOWN)
        return [], [(job, "err", FailureCategory.UNKNOWN)]

    server.downloader.download_group_resilient.side_effect = fake_group
    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    # _run_task.finally is the only caller; on_failed must not call it.
    assert spy.call_count == 1


def test_stale_task_failure_triggers_all_done():
    server = _make_server()
    record = server.tasks.create("url", "audio", "mp3")
    server.tasks.mark_running(record.id)
    record.last_progress_at = time.time() - 9000

    # Any registry entrypoint applies stale cleanup, then notifies.
    server.tasks.snapshot()

    server.progress.log.assert_any_call(
        "success", "All downloads complete"
    )


def test_on_failed_emits_pending_warning_without_full_snapshot(mocker):
    server = _make_server(
        {"album_sleep_interval": 0, "batch_retry_passes": 0}
    )
    group = _make_group(1)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    job = group.jobs[0]
    warn_spy = mocker.patch.object(
        server, "_warn_if_pending_failures"
    )
    done_spy = mocker.patch.object(server, "_maybe_notify_all_done")

    def fake_group(group, progress, on_job_complete=None,
                   on_job_failed=None):
        if on_job_failed is not None:
            on_job_failed(job, "err", FailureCategory.UNKNOWN)
        return [], [(job, "err", FailureCategory.UNKNOWN)]

    server.downloader.download_group_resilient.side_effect = fake_group
    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    warn_spy.assert_called_once_with()
    assert done_spy.call_count == 1


def test_maybe_notify_all_done_empty_no_notify():
    server = _make_server()
    server._maybe_notify_all_done()
    server.progress.log.assert_not_called()


def test_maybe_notify_all_done_skipped_when_shutdown():
    server = _make_server()
    record = server.tasks.create("url", "audio", "mp3")
    server.tasks.mark_completed(record.id)
    server._shutdown_event.set()
    server._maybe_notify_all_done()
    server.progress.log.assert_not_called()


def test_post_download_resets_all_done_notified():
    server = _make_server()
    server._all_done_notified = True
    server.app.test_client().post("/download", json={"url": "https://www.youtube.com/watch?v=x"})
    assert server._all_done_notified is False


def test_run_task_notifies_all_done_on_completion():
    server = _make_server({"album_sleep_interval": 0})
    server.resolver.resolve.return_value = [_make_group(1)]
    server.sorter.resolve.side_effect = lambda job: job

    def fake_group(group, progress, on_job_complete=None, on_job_failed=None):
        if on_job_complete is not None:
            on_job_complete(group.jobs[0], "p1")
        return ["p1"], []

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    server.progress.log.assert_any_call(
        "success", "All downloads complete"
    )


def test_maybe_notify_all_done_ignores_previous_batch_failures():
    server = _make_server()
    record = server.tasks.create("url", "audio", "mp3")
    server.tasks.add_failed_track(record.id, "u1", "t1", "e1")
    server.tasks.add_failed_track(record.id, "u2", "t2", "e2")
    server.tasks.mark_completed(record.id)
    server._maybe_notify_all_done()
    server.progress.log.assert_called_once_with(
        "success", "All downloads complete"
    )


# ------------------------------------------------- BP23 helpers
def test_handle_failed_message_carries_category():
    server = _make_server()
    job = DownloadJob(
        url="u", mode=DownloadMode.AUDIO, title="t"
    )

    server._runner._handle_failed(
        job, "Read timed out", FailureCategory.TIMEOUT
    )

    messages = [
        call.args[1]
        for call in server.progress.log.call_args_list
        if len(call.args) >= 2
    ]
    assert any(
        message == "Couldn't download t: the download timed out"
        for message in messages
    )
    assert not any("[timeout]" in message for message in messages)


def test_short_error_bot():
    assert RipthecaServer._short_error(
        FailureCategory.BOT,
        "Sign in to confirm you're not a bot",
    ) == "cookies required"


def test_short_error_403():
    assert RipthecaServer._short_error(
        FailureCategory.HTTP_403, "yt-dlp HTTP 403 for u"
    ) == "HTTP 403"


def test_short_error_429():
    assert RipthecaServer._short_error(
        FailureCategory.HTTP_429,
        "HTTP Error 429: Too Many Requests",
    ) == "HTTP 429"


def test_short_error_timeout():
    assert RipthecaServer._short_error(
        FailureCategory.TIMEOUT, "Read timed out"
    ) == "timeout"


def test_short_error_fallback():
    assert RipthecaServer._short_error(
        FailureCategory.UNKNOWN,
        "some fatal thing happened. more detail",
    ) == "some fatal thing happened"


def test_short_error_extracts_postprocessing():
    error = (
        "yt-dlp failed to download https://youtu.be/abc "
        "(returncode 1): ERROR: Postprocessing: audio conversion "
        "failed: Conversion failed!"
    )
    assert RipthecaServer._short_error(
        FailureCategory.UNKNOWN, error
    ) == (
        "Postprocessing: audio conversion failed: Conversion failed!"
    )


def test_short_error_word_boundary():
    error = (
        "alpha bravo charlie delta echo foxtrot golf hotel "
        "india juliet kilo lima mike november oscar papa quebec"
    )
    result = RipthecaServer._short_error(FailureCategory.UNKNOWN, error)
    assert len(result) <= 80
    assert result == (
        "alpha bravo charlie delta echo foxtrot golf hotel "
        "india juliet kilo lima…"
    )


def test_non_retryable_categories():
    assert FailureCategory.BOT in _NON_RETRYABLE
    assert FailureCategory.CONVERSION in _NON_RETRYABLE
    assert FailureCategory.FORMAT_UNAVAILABLE in _NON_RETRYABLE
    assert FailureCategory.POSTPROCESS in _NON_RETRYABLE
    assert FailureCategory.HTTP_403 not in _NON_RETRYABLE


def test_retry_pass_skips_bot_failures():
    server = _make_server(
        {
            "album_sleep_interval": 0,
            "batch_retry_passes": 1,
        }
    )
    group = _make_group(1)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    job = group.jobs[0]

    def fake_group(group, progress, on_job_complete=None, on_job_failed=None):
        return [], [(job, "Sign in to confirm you're not a bot", FailureCategory.BOT)]

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    assert server.downloader.download_group_resilient.call_count == 1
    record = server.tasks.get(task.id)
    assert len(record.failed_tracks) == 1


def test_retry_pass_mixed_failures():
    server = _make_server(
        {
            "album_sleep_interval": 0,
            "batch_retry_passes": 1,
        }
    )
    group = _make_group(2)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    bot_job, other_job = group.jobs
    calls = []

    def fake_group(group, progress, on_job_complete=None, on_job_failed=None):
        calls.append(group)
        if len(calls) == 1:
            return [], [
                (
                    bot_job,
                    "Sign in to confirm you're not a bot",
                    FailureCategory.BOT,
                ),
                (other_job, "HTTP 403", FailureCategory.HTTP_403),
            ]
        return [], []

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    assert len(calls) == 2
    assert [j.url for j in calls[1].jobs] == [other_job.url]
    record = server.tasks.get(task.id)
    assert len(record.failed_tracks) == 1
    assert record.failed_tracks[0]["url"] == bot_job.url


def test_retry_pass_preserves_bot_failures():
    server = _make_server(
        {
            "album_sleep_interval": 0,
            "batch_retry_passes": 1,
        }
    )
    group = _make_group(1)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    job = group.jobs[0]

    def fake_group(group, progress, on_job_complete=None, on_job_failed=None):
        return [], [(job, "Sign in to confirm you're not a bot", FailureCategory.BOT)]

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    server.progress.log.assert_any_call(
        "info",
        "Skipping retry pass: 1 item requires cookies",
    )
    record = server.tasks.get(task.id)
    assert len(record.failed_tracks) == 1


def test_short_error_conversion_label():
    assert RipthecaServer._short_error(
        FailureCategory.CONVERSION, "whatever"
    ) == "conversion failed"


def test_retry_pass_skips_conversion_failures():
    server = _make_server(
        {
            "album_sleep_interval": 0,
            "batch_retry_passes": 1,
        }
    )
    group = _make_group(1)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    job = group.jobs[0]
    err = (
        "yt-dlp failed: ERROR: Postprocessing: audio conversion "
        "failed: Conversion failed!"
    )

    def fake_group(
        group, progress, on_job_complete=None, on_job_failed=None
    ):
        return [], [(job, err, FailureCategory.CONVERSION)]

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    assert server.downloader.download_group_resilient.call_count == 1
    record = server.tasks.get(task.id)
    assert [t["url"] for t in record.failed_tracks] == [job.url]
    server.progress.log.assert_any_call(
        "info",
        "Skipping retry pass: 1 item cannot be retried "
        "(deterministic failure)",
    )


def test_short_error_postprocess():
    assert RipthecaServer._short_error(
        FailureCategory.POSTPROCESS, "postprocess: bad cover"
    ) == "postprocess failed"


def test_retry_pass_skips_postprocess_failures():
    server = _make_server({
        "album_sleep_interval": 0,
        "batch_retry_passes": 1,
    })
    group = _make_group(1)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    job = group.jobs[0]

    def fake_group(group, progress, on_job_complete=None, on_job_failed=None):
        return [], [
            (job, "postprocess: bad cover", FailureCategory.POSTPROCESS)
        ]

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    assert server.downloader.download_group_resilient.call_count == 1
    record = server.tasks.get(task.id)
    assert [t["url"] for t in record.failed_tracks] == [job.url]
    server.progress.log.assert_any_call(
        "info",
        "Skipping retry pass: 1 item cannot be retried "
        "(deterministic failure)",
    )


def test_non_retryable_excludes_transient_categories():
    assert FailureCategory.HTTP_429 not in _NON_RETRYABLE
    assert FailureCategory.TIMEOUT not in _NON_RETRYABLE
    assert FailureCategory.UNKNOWN not in _NON_RETRYABLE


def test_geo_blocked_is_non_retryable_and_labelled():
    assert FailureCategory.GEO_BLOCKED in _NON_RETRYABLE
    assert FailureCategory.NETWORK not in _NON_RETRYABLE
    assert RipthecaServer._short_error(
        FailureCategory.GEO_BLOCKED,
        "yt-dlp geo-blocked for https://x: ERROR: [youtube] abc: "
        "The uploader has not made this video available in your "
        "country",
    ) == "geo-blocked"
    assert RipthecaServer._short_error(
        FailureCategory.NETWORK,
        "yt-dlp network error for https://x: last",
    ) == "network error"


def test_short_error_format_not_available():
    assert RipthecaServer._short_error(
        FailureCategory.FORMAT_UNAVAILABLE,
        "yt-dlp failed to download https://x "
        "(returncode 1): ERROR: [youtube] abc: Requested format is "
        "not available. Use --list-formats for a list of available "
        "formats",
    ) == "format not available"


def test_short_error_js_runtime_label():
    assert RipthecaServer._short_error(
        FailureCategory.JS_RUNTIME,
        "yt-dlp JS challenge failed for u",
    ) == "JS challenge failed"


def test_category_reason_covers_every_label():
    from server.app import _CATEGORY_LABELS, _CATEGORY_REASONS

    assert set(_CATEGORY_REASONS) == set(_CATEGORY_LABELS)


def test_failure_line_uses_reason_not_token():
    line = RipthecaServer._failure_line(
        "Song",
        FailureCategory.HTTP_403,
        "yt-dlp HTTP 403 for u",
    )
    assert line == (
        "Couldn't download Song: the server returned HTTP 403"
    )
    assert "[http403]" not in line


def test_failure_line_unknown_falls_back_to_parsed_error():
    line = RipthecaServer._failure_line(
        "Song",
        FailureCategory.UNKNOWN,
        "some fatal thing happened. more detail",
    )
    assert line == (
        "Couldn't download Song: some fatal thing happened"
    )


def test_category_summary_uses_noun_labels():
    server = _make_server()
    records = [
        {"category": FailureCategory.BOT},
        {"category": FailureCategory.BOT},
        {"category": FailureCategory.HTTP_403},
    ]
    assert (
        server._category_summary(records)
        == "2 × cookies required, 1 × HTTP 403"
    )


def test_retry_pass_skips_format_unavailable():
    server = _make_server(
        {
            "album_sleep_interval": 0,
            "batch_retry_passes": 1,
        }
    )
    group = _make_group(1)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    job = group.jobs[0]

    def fake_group(
        group, progress, on_job_complete=None, on_job_failed=None
    ):
        return [], [
            (
                job,
                "Requested format is not available",
                FailureCategory.FORMAT_UNAVAILABLE,
            )
        ]

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    assert server.downloader.download_group_resilient.call_count == 1
    record = server.tasks.get(task.id)
    assert [t["url"] for t in record.failed_tracks] == [job.url]
    server.progress.log.assert_any_call(
        "info",
        "Skipping retry pass: 1 item cannot be retried "
        "(deterministic failure)",
    )


def test_retry_pass_mixed_bot_conversion_no_attempts():
    server = _make_server(
        {
            "album_sleep_interval": 0,
            "batch_retry_passes": 1,
        }
    )
    group = _make_group(2)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    bot_job, conv_job = group.jobs

    def fake_group(
        group, progress, on_job_complete=None, on_job_failed=None
    ):
        return [], [
            (
                bot_job,
                "Sign in to confirm you're not a bot",
                FailureCategory.BOT,
            ),
            (
                conv_job,
                "ERROR: Postprocessing: audio conversion failed: "
                "Conversion failed!",
                FailureCategory.CONVERSION,
            ),
        ]

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    assert server.downloader.download_group_resilient.call_count == 1
    record = server.tasks.get(task.id)
    assert {t["url"] for t in record.failed_tracks} == {
        bot_job.url,
        conv_job.url,
    }


# ------------------------------------------------- BP28 batch stats
def test_stats_planned_accumulates(mocker):
    server = _make_server()
    set_stats = mocker.patch.object(server.progress, "set_stats")
    server._stats_planned(10)
    server._stats_planned(5)
    set_stats.assert_called_with(planned=15)


def test_stats_reset_when_notified():
    server = _make_server()
    server._all_done_notified = True
    server._batch_planned = 100
    server._batch_done = 50
    server._reset_stats_locked()
    assert server._batch_planned == 0
    assert server._batch_done == 0


def test_post_download_resets_when_notified(mocker):
    server = _make_server()
    server._all_done_notified = True
    server._batch_planned = 100
    set_stats = mocker.patch.object(server.progress, "set_stats")
    server.app.test_client().post("/download", json={"url": "https://www.youtube.com/watch?v=x"})
    assert server._batch_planned == 0
    assert server._all_done_notified is False
    set_stats.assert_called_once_with(planned=0, done=0, failed=0)


def test_post_download_no_reset_when_active(mocker):
    server = _make_server()
    server._all_done_notified = False
    server._batch_planned = 100
    set_stats = mocker.patch.object(server.progress, "set_stats")
    server.app.test_client().post("/download", json={"url": "https://www.youtube.com/watch?v=x"})
    assert server._batch_planned == 100
    assert server._all_done_notified is False
    set_stats.assert_not_called()


# ------------------------------------------------------ BP58 B1
def test_stop_downloader_failure_logs_warning(mocker, caplog):
    server = _make_server()
    mocker.patch.object(
        server.downloader, "stop", side_effect=RuntimeError("boom")
    )
    with caplog.at_level("WARNING", logger="riptheca.console"):
        server.shutdown()
    assert "downloader.stop() failed" in caplog.text
    assert "boom" in caplog.text


# ------------------------------------------- retry queue persistence
def _failed_job(url="u0"):
    return (
        DownloadJob(
            url=url, mode=DownloadMode.AUDIO, title="t0", artist="A"
        ),
        "HTTP 403",
    )


def test_save_retry_candidates_creates_file(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)

    server._save_retry_candidates([_failed_job()])

    assert path.exists()
    assert not (tmp_path / "retry_candidates.json.tmp").exists()
    records = server._load_retry_candidates()
    assert len(records) == 1
    assert records[0]["job"].url == "u0"
    assert records[0]["error"] == "HTTP 403"
    assert records[0]["failed_at"]


def test_save_retry_candidates_deduplicates(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)

    server._save_retry_candidates([_failed_job()])
    server._save_retry_candidates([_failed_job()])

    assert len(server._load_retry_candidates()) == 1


def test_save_retry_candidates_keeps_same_url_different_album(
    tmp_path,
):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    job_album = DownloadJob(
        url="u0", mode=DownloadMode.AUDIO, title="t0", artist="A",
        album="10 Songs", release_type=ReleaseType.ALBUM,
    )
    job_single = DownloadJob(
        url="u0", mode=DownloadMode.AUDIO, title="t0", artist="A",
        album="A Ghost", release_type=ReleaseType.SINGLE,
    )

    server._save_retry_candidates(
        [(job_album, "err"), (job_single, "err")]
    )

    records = server._load_retry_candidates()
    assert [r["job"].album for r in records] == [
        "10 Songs", "A Ghost",
    ]


def test_save_retry_candidates_returns_added_count(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)

    assert server._save_retry_candidates([_failed_job()]) == 1
    assert server._save_retry_candidates([_failed_job()]) == 0


def test_retry_key_distinguishes_albums():
    base = {
        "url": "u0",
        "mode": "audio",
        "audio_format": "opus",
        "context_artist": "Travis",
        "album": "10 Songs",
        "release_type": "album",
    }
    other = dict(base, album="A Ghost", release_type="single")
    assert (
        RipthecaServer._retry_key(base)
        != RipthecaServer._retry_key(other)
    )
    assert RipthecaServer._retry_key(base) == RipthecaServer._retry_key(
        dict(base)
    )


def test_load_retry_candidates_missing_file(tmp_path):
    server = _make_server(retry_path=tmp_path / "missing.json")

    assert server._load_retry_candidates() == []


def test_load_retry_candidates_skips_corrupt_json(tmp_path):
    path = tmp_path / "retry_candidates.json"
    path.write_text("{not json", encoding="utf-8")
    server = _make_server(retry_path=path)

    assert server._load_retry_candidates() == []


def test_load_retry_candidates_logs_schema_drift(tmp_path, caplog):
    path = tmp_path / "retry_candidates.json"
    path.write_text(
        "["
        '{"job": {"url": "u0", "mode": "audio", "title": "t0"}, '
        '"error": "e", "failed_at": "x"},'
        '{"job": {"url": "u1"}, "error": "e", "failed_at": "x"},'
        '{"job": {"url": "u2", "mode": "garbage", "title": "t2"}, '
        '"error": "e", "failed_at": "x"}'
        "]",
        encoding="utf-8",
    )
    server = _make_server(retry_path=path)

    with caplog.at_level("WARNING", logger="riptheca.console"):
        records = server._load_retry_candidates()

    assert len(records) == 1
    assert records[0]["job"].url == "u0"
    warnings = [
        r
        for r in caplog.records
        if "retry_candidates" in r.getMessage()
    ]
    assert len(warnings) >= 2
    assert any("u1" in w.getMessage() for w in warnings)
    assert any("u2" in w.getMessage() for w in warnings)


def test_load_retry_candidates_filters_non_track_urls(tmp_path, caplog):
    path = tmp_path / "retry_candidates.json"
    path.write_text(
        "["
        '{"job": {"url": "https://music.youtube.com/browse/'
        'UC-Iu0Ugjj4BGgMP_Qz3g2kw", '
        '"mode": "audio", "title": "Unknown Title"}, '
        '"error": "did not output final file path", "failed_at": "x"},'
        '{"job": {"url": "https://www.youtube.com/watch?v=abc", '
        '"mode": "audio", "title": "Real Track"}, '
        '"error": "HTTP 403", "failed_at": "x"}'
        "]",
        encoding="utf-8",
    )
    server = _make_server(retry_path=path)

    with caplog.at_level("WARNING", logger="riptheca.console"):
        records = server._load_retry_candidates()

    assert len(records) == 1
    assert (
        records[0]["job"].url
        == "https://www.youtube.com/watch?v=abc"
    )
    assert any(
        "dropped non-track URL" in r.getMessage()
        for r in caplog.records
    )


def test_load_retry_candidates_no_warning_for_valid_urls(tmp_path, caplog):
    path = tmp_path / "retry_candidates.json"
    path.write_text(
        "["
        '{"job": {"url": "https://www.youtube.com/watch?v=abc", '
        '"mode": "audio", "title": "Real Track"}, '
        '"error": "HTTP 403", "failed_at": "x"}'
        "]",
        encoding="utf-8",
    )
    server = _make_server(retry_path=path)

    with caplog.at_level("WARNING", logger="riptheca.console"):
        records = server._load_retry_candidates()

    assert len(records) == 1
    assert not any(
        "dropped non-track URL" in r.getMessage()
        for r in caplog.records
    )


def test_collect_startup_retry_yes_returns_jobs(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server._save_retry_candidates([_failed_job()])

    server.progress.ask_yn.return_value = True

    jobs = server.collect_startup_retry()

    assert [job.url for job in jobs] == ["u0"]
    # Accepted jobs stay in the queue until a per-job success prunes them.
    assert path.exists()
    assert len(server._load_retry_candidates()) == 1


def test_startup_retry_accept_then_shutdown_keeps_queue(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server._save_retry_candidates([_failed_job()])
    server.progress.ask_yn.return_value = True

    jobs = server.collect_startup_retry()
    server._shutdown_event.set()
    server.resume_from_retry(jobs)

    assert path.exists()
    assert len(server._load_retry_candidates()) == 1


def test_collect_startup_retry_no_discards_file(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server._save_retry_candidates([_failed_job()])
    server.progress.ask_yn.return_value = False

    jobs = server.collect_startup_retry()

    assert jobs == []
    assert not path.exists()


def test_run_task_failure_persists_retry_queue(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(
        {"album_sleep_interval": 0, "batch_retry_passes": 0},
        retry_path=path,
    )
    group = _make_group(1)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    job = group.jobs[0]
    def fake_group(
        group, progress, on_job_complete=None, on_job_failed=None,
    ):
        if on_job_failed is not None:
            on_job_failed(job, "err", FailureCategory.UNKNOWN)
        return [], [(job, "err", FailureCategory.UNKNOWN)]

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    records = server._load_retry_candidates()
    assert [r["job"].url for r in records] == [job.url]


def test_run_task_persists_failures_with_debounce(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(
        {"album_sleep_interval": 0, "batch_retry_passes": 0},
        retry_path=path,
    )
    group = _make_group(2)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    counts = []

    def fake_group(
        group, progress, on_job_complete=None, on_job_failed=None,
    ):
        failures = []
        for job in group.jobs:
            on_job_failed(job, "err", FailureCategory.UNKNOWN)
            counts.append(len(server._load_retry_candidates()))
            failures.append((job, "err"))
        return [], failures

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    # P3 debounce: the first failure flushes immediately, the second is
    # buffered until the group-boundary / finalize flush.
    assert counts == [1, 1]
    assert len(server._load_retry_candidates()) == 2


def test_run_task_incremental_persist_dedupes_retry_failures(
    tmp_path,
):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(
        {
            "album_sleep_interval": 0,
            "batch_retry_passes": 1,
        },
        retry_path=path,
    )
    group = _make_group(1)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    job = group.jobs[0]

    def fake_group(
        group, progress, on_job_complete=None, on_job_failed=None,
    ):
        on_job_failed(job, "err", FailureCategory.UNKNOWN)
        return [], [(job, "err", FailureCategory.UNKNOWN)]

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    assert len(server._load_retry_candidates()) == 1


def test_on_complete_prunes_retry_candidate(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(
        {"album_sleep_interval": 0, "batch_retry_passes": 0},
        retry_path=path,
    )
    album_job = DownloadJob(
        url="u0", mode=DownloadMode.AUDIO, title="t0", artist="A",
        album="Alb",
    )
    single_job = DownloadJob(
        url="u0", mode=DownloadMode.AUDIO, title="t0", artist="A",
        album=None,
    )
    server._save_retry_candidates(
        [(album_job, "e"), (single_job, "e")]
    )
    assert len(server._load_retry_candidates()) == 2

    group = ReleaseGroup(
        type=ReleaseType.ALBUM, title="Alb", artist="A",
        jobs=[album_job],
    )
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job

    def fake_group(
        group, progress, on_job_complete=None, on_job_failed=None,
    ):
        on_job_complete(album_job, "/tmp/out.mp3")
        return ["/tmp/out.mp3"], []

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    records = server._load_retry_candidates()
    assert [r["job"].album for r in records] == [None]
    assert records[0]["job"].url == "u0"


def test_on_complete_prunes_retry_candidate_on_retry_pass(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(
        {
            "album_sleep_interval": 0,
            "batch_retry_passes": 1,
        },
        retry_path=path,
    )
    group = _make_group(1)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    job = group.jobs[0]

    calls = []

    def fake_group(
        group, progress, on_job_complete=None, on_job_failed=None,
    ):
        calls.append(group)
        if len(calls) == 1:
            on_job_failed(job, "err", FailureCategory.UNKNOWN)
            return [], [(job, "err", FailureCategory.UNKNOWN)]
        on_job_complete(job, "/tmp/out.mp3")
        return ["/tmp/out.mp3"], []

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("url", "audio", "mp3")
    server._run_task(task.id, "url", DownloadMode.AUDIO, "mp3", None)

    # Retry pass ran (2 calls) and on_complete pruned the record
    # that the initial failure persisted via on_failed.
    assert len(calls) == 2
    assert server._load_retry_candidates() == []


def test_on_complete_removes_failed_track_from_origin_task(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(
        {"album_sleep_interval": 0, "batch_retry_passes": 0},
        retry_path=path,
    )
    group = _make_group(1)
    server.resolver.resolve.return_value = [group]
    server.sorter.resolve.side_effect = lambda job: job
    job = group.jobs[0]

    origin = server.tasks.create("origin", "audio", "mp3")
    server.tasks.add_failed_track(
        origin.id, job.url, job.title, "err"
    )
    server._save_retry_candidates([(job, "err")])
    assert len(server._load_retry_candidates()) == 1

    def fake_group(
        group, progress, on_job_complete=None, on_job_failed=None,
    ):
        on_job_complete(job, "/tmp/out.mp3")
        return ["/tmp/out.mp3"], []

    server.downloader.download_group_resilient.side_effect = fake_group

    task = server.tasks.create("retry", "audio", "mp3")
    server._run_task(task.id, "retry", DownloadMode.AUDIO, "mp3", None)

    assert server.tasks.get(origin.id).failed_tracks == []
    assert server._load_retry_candidates() == []


def test_flush_pending_tasks_persists_remainder_fields(tmp_path, mocker):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server._enter_prompt("startup")
    client = server.app.test_client()
    response = client.post(
        "/download",
        json={
            "url": "https://www.youtube.com/watch?v=q1",
            "mode": "audio",
            "quality": "opus",
            "context_artist": "Scriptz",
        },
    )
    assert response.status_code == 202
    response = client.post(
        "/download",
        json={
            "url": "https://www.youtube.com/watch?v=q2",
            "mode": "video",
            "quality": "1080p",
            "video_sort": "res,br",
            "context_artist": "Artist",
        },
    )
    assert response.status_code == 202
    server._exit_prompt()
    assert len(server._pending_tasks) == 2

    def fake_submit(
        url, mode, quality, video_sort, context_artist, release_filter=None
    ):
        server._shutdown_event.set()

    mocker.patch.object(
        server, "_submit_download", side_effect=fake_submit
    )

    server.flush_pending_tasks()

    assert server._pending_tasks == []
    records = server._load_retry_candidates()
    assert len(records) == 1
    rec = records[0]
    assert rec["job"].url == "https://www.youtube.com/watch?v=q2"
    assert rec["job"].mode == DownloadMode.VIDEO
    assert rec["job"].video_quality == VideoQuality("1080p")
    assert rec["job"].video_sort == "res,br"
    assert rec["job"].context_artist == "Artist"
    assert rec["job"].resolve_failed is True
    assert rec["error"] == "server shutdown before start"


def test_resume_from_retry_resubmits_pending_placeholder():
    server = _make_server({"album_sleep_interval": 0})
    url = "https://music.youtube.com/browse/MPADUC"
    job = DownloadJob(
        url=url, mode=DownloadMode.AUDIO, title=url,
        resolve_failed=True,
    )

    server.resume_from_retry([job])

    args = server._resolve_executor.submit.call_args.args
    assert args[0] == server._resolve_then_run
    assert args[2] == url
    server._executor.submit.assert_not_called()


def test_remove_retry_candidate_noop_when_missing(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    job = DownloadJob(
        url="ux", mode=DownloadMode.AUDIO, title="tx", artist="A"
    )

    assert server._remove_retry_candidate(job) is False
    assert not path.exists()


# ----------------------------------------- silent accept during prompt
def test_download_queues_silently_during_startup_prompt():
    server = _make_server()
    server._enter_prompt("startup")

    response = server.app.test_client().post(
        "/download", json={"url": "https://www.youtube.com/watch?v=x"}
    )

    assert response.status_code == 202
    assert (
        response.get_json()["message"]
        == "Queued pending user input"
    )
    server._resolve_executor.submit.assert_not_called()
    server._executor.submit.assert_not_called()
    server.progress.log.assert_not_called()
    assert len(server._pending_tasks) == 1


def test_flush_pending_tasks_submits_queued_requests():
    server = _make_server()
    server._enter_prompt("startup")
    server.app.test_client().post("/download", json={"url": "https://www.youtube.com/watch?v=x"})
    server._exit_prompt()

    server.flush_pending_tasks()

    server._resolve_executor.submit.assert_called_once()
    assert server._pending_tasks == []


def test_collect_startup_retry_marks_prompt_active(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server._save_retry_candidates([_failed_job()])
    seen = []

    def answer(_question, _event, **_kwargs):
        seen.append(server._has_active_prompt())
        return False

    server.progress.ask_yn.side_effect = answer

    jobs = server.collect_startup_retry()

    # Single prompt: one call, made while the prompt is active
    assert seen == [True]
    assert jobs == []
    assert not server._has_active_prompt()
    assert not path.exists()


def test_collect_startup_retry_clears_file_on_refusal(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server._save_retry_candidates([_failed_job()])
    server.progress.ask_yn.return_value = False

    jobs = server.collect_startup_retry()

    assert jobs == []
    assert not path.exists()
    server.progress.ask_yn.assert_called_once()


def test_collect_startup_retry_logs_user_choices(tmp_path, caplog):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server._save_retry_candidates([_failed_job()])
    server.progress.ask_yn.side_effect = [False, False]

    with caplog.at_level(logging.INFO, logger="riptheca.console"):
        server.collect_startup_retry()

    log_messages = [
        call.args[1]
        for call in server.progress.log.call_args_list
        if len(call.args) >= 2
    ]
    joined = "\n".join(log_messages)
    assert "→ User:" not in joined
    assert "User answered N" in caplog.text
    asked = [
        call.args[0]
        for call in server.progress.ask_yn.call_args_list
    ]
    assert asked == [
        "Retry 1 failed item from the previous session?",
    ]
    only = server.progress.ask_yn.call_args
    assert only.kwargs.get("default") is True
    assert only.kwargs.get("hint") == (
        "[Enter = Retry / Esc = Discard]"
    )


def test_collect_startup_retry_clears_prompt_on_exception(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server._save_retry_candidates([_failed_job()])

    def answer(_question, _event, **_kwargs):
        raise KeyboardInterrupt

    server.progress.ask_yn.side_effect = answer

    with pytest.raises(KeyboardInterrupt):
        server.collect_startup_retry()

    assert not server._has_active_prompt()


# ----------------------------------------- batch-level retry prompt
def test_maybe_notify_all_done_defers_prompt_when_rate_limited(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server.progress = Mock()
    server.progress.ask_yn.return_value = True
    server.downloader = Mock()
    server.downloader.is_rate_limited.return_value = True
    job, err = _failed_job()
    server._save_retry_candidates([(job, err)])
    task = server.tasks.create("u", "audio", "mp3")
    server.tasks.mark_completed(task.id)

    server._maybe_notify_all_done()

    server.progress.ask_yn.assert_not_called()
    server._executor.submit.assert_not_called()
    assert path.exists()
    logged = [
        call.args[1]
        for call in server.progress.log.call_args_list
        if len(call.args) >= 2
    ]
    assert any("YouTube rate limit" in str(m) for m in logged)


def test_rate_limit_category_is_non_retryable():
    from core.failures import FailureCategory
    from server.task_runner import _NON_RETRYABLE

    assert FailureCategory.RATE_LIMIT in _NON_RETRYABLE


def test_sync_f3_hint_marks_try_now_when_blocked():
    server = _make_server()
    server.progress = Mock()
    server.downloader = Mock()
    server.downloader.is_paused.return_value = False
    server.downloader.is_rate_limited.return_value = True

    server._sync_f3_hint()

    server.progress.set_hotkey_hint.assert_called_once_with(
        "f3", "F3 Try now", alert=True
    )


def test_sync_f3_hint_restores_pause_when_free():
    server = _make_server()
    server.progress = Mock()
    server.downloader = Mock()
    server.downloader.is_paused.return_value = False
    server.downloader.is_rate_limited.return_value = False

    server._sync_f3_hint()

    server.progress.set_hotkey_hint.assert_called_once_with(
        "f3", "F3 Pause"
    )


def test_sync_f3_hint_keeps_user_pause():
    server = _make_server()
    server.progress = Mock()
    server.downloader = Mock()
    server.downloader.is_paused.return_value = True

    server._sync_f3_hint()

    server.progress.set_hotkey_hint.assert_not_called()


def test_sync_f3_hint_pushes_cooldown_deadline():
    server = _make_server()
    server.progress = Mock()
    server.downloader = Mock()
    server.downloader.is_paused.return_value = False
    server.downloader.is_rate_limited.return_value = True
    deadline = time.time() + 600
    server.downloader.rate_limit_until.return_value = deadline

    server._sync_f3_hint()

    pushed = server.progress.set_pause_deadline.call_args.args[0]
    assert pushed == pytest.approx(deadline, abs=1)


def test_sync_f3_hint_clears_deadline_on_user_pause():
    server = _make_server()
    server.progress = Mock()
    server.downloader = Mock()
    server.downloader.is_paused.return_value = True
    server.downloader.is_rate_limited.return_value = True

    server._sync_f3_hint()

    server.progress.set_pause_deadline.assert_called_once_with(None)


def test_maybe_notify_all_done_prompts_on_batch_failures(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server.progress = Mock()
    server.progress.ask_yn.return_value = True
    job, err = _failed_job()
    server._save_retry_candidates([(job, err)])
    task = server.tasks.create("u", "audio", "mp3")
    server.tasks.mark_completed(task.id)

    server._maybe_notify_all_done()

    server._executor.submit.assert_called_once()
    server.progress.retire_finished.assert_called_once()
    groups = server._executor.submit.call_args.args[7]
    assert [j.url for j in groups[0].jobs] == ["u0"]
    assert groups[0].title == "Retry"
    assert server._all_done_notified is False
    logged = [
        call.args[1]
        for call in server.progress.log.call_args_list
        if len(call.args) >= 2
    ]
    assert not any(
        str(m).startswith("All downloads complete") for m in logged
    )


def test_maybe_notify_all_done_no_duplicate_prompt_after_accept(
    tmp_path,
):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server.progress = Mock()
    server.progress.ask_yn.return_value = True
    server._executor = Mock()
    job, err = _failed_job()
    server._save_retry_candidates([(job, err)])

    first = server.tasks.create("u", "audio", "mp3")
    server.tasks.mark_completed(first.id)
    server._maybe_notify_all_done()

    assert server.progress.ask_yn.call_count == 1
    server.progress.log.reset_mock()

    second = server.tasks.create("u", "audio", "mp3")
    server.tasks.mark_completed(second.id)
    server._maybe_notify_all_done()

    assert server.progress.ask_yn.call_count == 1
    logged = [
        str(call.args[1])
        for call in server.progress.log.call_args_list
        if len(call.args) >= 2
    ]
    assert not any(m.startswith("Retrying") for m in logged)


def test_maybe_notify_all_done_persists_before_prompt(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server.progress = Mock()
    seen = {}

    def answer(_question, _event, **_kwargs):
        seen["exists"] = path.exists()
        return False

    server.progress.ask_yn.side_effect = answer
    job, err = _failed_job()
    server._save_retry_candidates([(job, err)])
    task = server.tasks.create("u", "audio", "mp3")
    server.tasks.mark_completed(task.id)

    server._maybe_notify_all_done()

    assert seen["exists"] is True
    assert path.exists()


def test_maybe_notify_all_done_no_waiter_persists_and_logs(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    job, err = _failed_job()
    server._save_retry_candidates([(job, err)])
    task = server.tasks.create("u", "audio", "mp3")
    server.tasks.add_failed_track(
        task.id, job.url, job.title, err
    )
    server.tasks.mark_completed(task.id)

    server._maybe_notify_all_done()

    records = server._load_retry_candidates()
    assert [r["job"].url for r in records] == ["u0"]
    server.progress.log.assert_any_call(
        "success", "All downloads complete (1 failed item)"
    )


def test_maybe_notify_all_done_logs_failed_count_after_no(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server.progress = Mock()
    server.progress.ask_yn.return_value = False
    job1, err1 = _failed_job("u1")
    job2, err2 = _failed_job("u2")
    server._save_retry_candidates([(job1, err1), (job2, err2)])
    task = server.tasks.create("u", "audio", "mp3")
    server.tasks.mark_completed(task.id)

    server._maybe_notify_all_done()

    server.progress.log.assert_any_call(
        "milestone", "2 failed items in retry_candidates.json"
    )
    assert not any(
        "Saved" in str(call.args[1])
        for call in server.progress.log.call_args_list
        if len(call.args) >= 2
    )


def test_maybe_notify_all_done_enumerates_failures_with_album(
    tmp_path,
):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server.progress = Mock()
    server.progress.ask_yn.return_value = False
    album_job = DownloadJob(
        url="dup",
        mode=DownloadMode.AUDIO,
        title="A Ghost",
        artist="Travis",
        album="10 Songs",
    )
    single_job = DownloadJob(
        url="dup",
        mode=DownloadMode.AUDIO,
        title="A Ghost",
        artist="Travis",
        album="A Ghost",
    )
    server._save_retry_candidates(
        [(album_job, "e1"), (single_job, "e2")]
    )
    task = server.tasks.create("u", "audio", "mp3")
    server.tasks.mark_completed(task.id)

    server._maybe_notify_all_done()

    error_logs = [
        str(call.args[1])
        for call in server.progress.log.call_args_list
        if len(call.args) >= 2 and call.args[0] == "error"
    ]
    assert any("[10 Songs]" in m for m in error_logs)
    assert any("[A Ghost]" in m for m in error_logs)
    assert len(error_logs) == 2


def test_maybe_notify_all_done_label_without_album_for_video(
    tmp_path,
):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server.progress = Mock()
    server.progress.ask_yn.return_value = False
    video_job = DownloadJob(
        url="v", mode=DownloadMode.VIDEO, title="Clip", artist="A"
    )
    server._save_retry_candidates([(video_job, "e")])
    task = server.tasks.create("v", "video", "BESTp")
    server.tasks.mark_completed(task.id)

    server._maybe_notify_all_done()

    error_logs = [
        str(call.args[1])
        for call in server.progress.log.call_args_list
        if len(call.args) >= 2 and call.args[0] == "error"
    ]
    assert len(error_logs) == 1
    assert "[]" not in error_logs[0]


# ------------------------ Step A in-memory failed counter
def test_increment_failed_counter_updates_stats(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)

    server._increment_failed_counter(1)
    server._increment_failed_counter(2)

    assert server._batch_failed == 3
    last = server.progress.set_stats.call_args_list[-1]
    assert last.kwargs["failed"] == 3


def test_on_failed_increments_counter_by_persisted_count(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    job1, err1 = _failed_job("u1")

    added = server._persist_failures([(job1, err1)], silent=True)
    server._increment_failed_counter(added)
    assert added == 1
    assert server._batch_failed == 1

    # Duplicate failure is deduped: added == 0, counter unchanged.
    job2, err2 = _failed_job("u1")
    added = server._persist_failures([(job2, err2)], silent=True)
    server._increment_failed_counter(added)
    assert added == 0
    assert server._batch_failed == 1


def test_on_complete_decrements_counter_after_prune(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    job1, err1 = _failed_job("u1")
    job2, err2 = _failed_job("u2")
    server._save_retry_candidates([(job1, err1), (job2, err2)])
    server._reset_stats_locked()
    assert server._batch_failed == 2

    removed = server._remove_retry_candidate(job1)
    server._decrement_failed_counter(removed)

    assert removed is True
    assert server._batch_failed == 1


def test_decrement_failed_counter_ignores_missing_record(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server.progress.set_stats.reset_mock()

    server._decrement_failed_counter(False)

    assert server._batch_failed == 0
    server.progress.set_stats.assert_not_called()


def test_reset_stats_locked_reads_json_count(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server._save_retry_candidates(
        [_failed_job("u1"), _failed_job("u2"), _failed_job("u3")]
    )

    failed = server._reset_stats_locked()

    assert failed == 3
    assert server._batch_failed == 3


def test_maybe_notify_all_done_uses_json_source(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server.progress = Mock()
    server.progress.ask_yn.return_value = False
    job1, err1 = _failed_job("u1")
    job2, err2 = _failed_job("u2")
    server._save_retry_candidates([(job1, err1), (job2, err2)])
    task = server.tasks.create("u", "audio", "mp3")
    server.tasks.mark_completed(task.id)

    server._maybe_notify_all_done()

    error_logs = [
        str(call.args[1])
        for call in server.progress.log.call_args_list
        if len(call.args) >= 2 and call.args[0] == "error"
    ]
    assert len(error_logs) == 2


# ---------------------------------------------- shutdown persistence
def test_shutdown_persists_pending_tasks(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server._enter_prompt("startup")
    server.app.test_client().post(
        "/download", json={"url": "https://www.youtube.com/watch?v=q1"}
    )

    server.shutdown()

    records = server._load_retry_candidates()
    assert [r["job"].url for r in records] == [
        "https://www.youtube.com/watch?v=q1"
    ]
    assert records[0]["job"].mode == DownloadMode.AUDIO
    assert server._pending_tasks == []


def test_shutdown_preserves_in_flight_failures_via_json(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    job1, err1 = _failed_job("u1")

    # Mirrors on_failed: the in-flight failure is already in JSON.
    server._persist_failures([(job1, err1)], silent=True)

    server.shutdown()

    records = server._load_retry_candidates()
    assert [r["job"].url for r in records] == ["u1"]


def test_shutdown_without_state_writes_nothing(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)

    server.shutdown()

    assert not path.exists()


def test_flush_pending_tasks_persists_remainder_on_shutdown(
    tmp_path, mocker
):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    server._enter_prompt("startup")
    client = server.app.test_client()
    for url in (
        "https://www.youtube.com/watch?v=q1",
        "https://www.youtube.com/watch?v=q2",
        "https://www.youtube.com/watch?v=q3",
    ):
        response = client.post("/download", json={"url": url})
        assert response.status_code == 202
    server._exit_prompt()
    assert len(server._pending_tasks) == 3

    submitted = []

    def fake_submit(
        url, mode, quality, video_sort, context_artist, release_filter=None
    ):
        submitted.append(url)
        server._shutdown_event.set()

    mocker.patch.object(
        server, "_submit_download", side_effect=fake_submit
    )

    server.flush_pending_tasks()

    assert submitted == ["https://www.youtube.com/watch?v=q1"]
    records = server._load_retry_candidates()
    assert sorted(r["job"].url for r in records) == [
        "https://www.youtube.com/watch?v=q2",
        "https://www.youtube.com/watch?v=q3",
    ]
    assert [r["error"] for r in records] == [
        "server shutdown before start",
        "server shutdown before start",
    ]
    assert "https://www.youtube.com/watch?v=q1" not in {
        r["job"].url for r in records
    }
    assert server._pending_tasks == []


# ---------------------------------------- retry guards after shutdown
def test_submit_batch_retry_after_shutdown_is_noop():
    server = _make_server()
    server.shutdown()
    assert server._executor is None

    job = DownloadJob(url="u", mode=DownloadMode.AUDIO, title="t")
    server._submit_batch_retry([(job, "err")])
    assert server._executor is None

    # Guard must also hold in the shutdown race window (event not set yet).
    server._shutdown_event.clear()
    server._submit_batch_retry([(job, "err")])
    assert server._executor is None


def test_resume_from_retry_after_shutdown_is_noop():
    server = _make_server()
    server.shutdown()
    assert server._executor is None

    job = DownloadJob(url="u", mode=DownloadMode.AUDIO, title="t")
    server.resume_from_retry([job])
    assert server._executor is None

    # Guard must also hold in the shutdown race window (event not set yet).
    server._shutdown_event.clear()
    server.resume_from_retry([job])
    assert server._executor is None


# ---------------------------------------------------- D2-1 / D2-3
def test_persist_failures_silent_param_no_log(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    job, err = _failed_job("u1")
    server.progress.log.reset_mock()

    added = server._persist_failures([(job, err)], silent=True)

    assert added == 1
    assert not any(
        c.args[0] == "milestone" and "Saved" in c.args[1]
        for c in server.progress.log.call_args_list
    )

    job2, err2 = _failed_job("u2")
    added = server._persist_failures([(job2, err2)])

    assert added == 1
    assert any(
        c.args[0] == "milestone" and "Saved" in c.args[1]
        for c in server.progress.log.call_args_list
    )


def test_failure_epoch_bumps_on_new_persist(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    job1, err1 = _failed_job("u1")
    job2, err2 = _failed_job("u2")
    assert server._failure_epoch == 0

    server._persist_failures([(job1, err1)], silent=True)
    server._persist_failures([(job2, err2)], silent=True)
    assert server._failure_epoch == 2

    # Duplicate record is not persisted -> epoch must not grow.
    dup, dup_err = _failed_job("u1")
    added = server._persist_failures([(dup, dup_err)], silent=True)
    assert added == 0
    assert server._failure_epoch == 2


def test_warn_uses_epoch_not_count(tmp_path):
    path = tmp_path / "retry_candidates.json"
    server = _make_server(retry_path=path)
    job, err = _failed_job("u1")
    server._persist_failures([(job, err)], silent=True)
    server._increment_failed_counter(1)
    server.tasks.create("u", "audio", "mp3")

    server._warn_if_pending_failures()
    assert server._last_warned_epoch == server._failure_epoch

    # Same JSON count, new warning cycle -> warn again.
    server._last_warned_epoch = -1
    server._warn_if_pending_failures()

    warnings = [
        c.args[1]
        for c in server.progress.log.call_args_list
        if c.args[0] == "warning" and "waiting for retry —" in c.args[1]
    ]
    assert len(warnings) == 2
