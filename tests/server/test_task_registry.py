"""Tests for server.task_registry."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

from server.task_registry import TaskRecord, TaskRegistry, TaskStatus


def test_create_returns_queued_record():
    registry = TaskRegistry()
    record = registry.create("url1", "audio", "mp3")

    assert isinstance(record, TaskRecord)
    assert record.status is TaskStatus.QUEUED
    assert record.progress == 0.0
    assert record.downloaded == []
    assert len(record.id) == 32
    assert all(char in "0123456789abcdef" for char in record.id)


def test_create_dedup_active_url():
    registry = TaskRegistry()
    first = registry.create("url1", "audio", "mp3")
    second = registry.create("url1", "audio", "mp3")

    assert first is second
    assert first.id == second.id
    assert len(registry.snapshot()) == 1


def test_create_after_completed_creates_new():
    registry = TaskRegistry()
    first = registry.create("url1", "audio", "mp3")
    registry.mark_completed(first.id)
    second = registry.create("url1", "audio", "mp3")

    assert second.id != first.id


def test_create_after_failed_creates_new():
    registry = TaskRegistry()
    first = registry.create("url1", "audio", "mp3")
    registry.mark_failed(first.id, "boom")
    second = registry.create("url1", "audio", "mp3")

    assert second.id != first.id


def test_mark_running_from_queued():
    registry = TaskRegistry()
    record = registry.create("url1", "audio", "mp3")

    assert registry.mark_running(record.id) is True
    assert record.status is TaskStatus.RUNNING


def test_mark_running_twice_returns_false():
    registry = TaskRegistry()
    record = registry.create("url1", "audio", "mp3")
    registry.mark_running(record.id)

    assert registry.mark_running(record.id) is False


def test_mark_running_unknown_returns_false():
    registry = TaskRegistry()
    assert registry.mark_running("nope") is False


def test_update_progress():
    registry = TaskRegistry()
    record = registry.create("url1", "audio", "mp3")
    registry.update_progress(record.id, 50.0)

    assert record.progress == 50.0


def test_update_progress_clamps_above_100():
    registry = TaskRegistry()
    record = registry.create("url1", "audio", "mp3")
    registry.update_progress(record.id, 150.0)

    assert record.progress == 100.0


def test_update_progress_clamps_negative():
    registry = TaskRegistry()
    record = registry.create("url1", "audio", "mp3")
    registry.update_progress(record.id, -10.0)

    assert record.progress == 0.0


def test_add_downloaded():
    registry = TaskRegistry()
    record = registry.create("url1", "audio", "mp3")
    registry.add_downloaded(record.id, "/path")

    assert record.downloaded == ["/path"]


def test_add_failed_track():
    registry = TaskRegistry()
    record = registry.create("url1", "audio", "mp3")
    registry.add_failed_track(record.id, "u1", "t1", "boom")

    assert record.failed_tracks == [
        {"url": "u1", "title": "t1", "error": "boom"}
    ]
    assert record.as_dict()["failed_tracks"] == [
        {"url": "u1", "title": "t1", "error": "boom"}
    ]


def test_remove_failed_track_across_tasks():
    registry = TaskRegistry()
    a = registry.create("urlA", "audio", "mp3")
    b = registry.create("urlB", "audio", "mp3")
    registry.add_failed_track(a.id, "u1", "t1", "boom")
    registry.add_failed_track(a.id, "u2", "t2", "boom")
    registry.add_failed_track(b.id, "u1", "t1", "boom")

    removed = registry.remove_failed_track("u1", "t1")

    assert removed == 2
    assert a.failed_tracks == [
        {"url": "u2", "title": "t2", "error": "boom"}
    ]
    assert b.failed_tracks == []


def test_remove_failed_track_uses_index_no_scan():
    """Removal must not touch tasks that never owned this (url, title)."""
    registry = TaskRegistry()
    noisy = registry.create("urlN", "audio", "mp3")
    for i in range(5):
        registry.add_failed_track(noisy.id, f"other{i}", f"t{i}", "e")

    # No matching entry: index miss returns 0 without inspecting noisy.
    assert registry.remove_failed_track("u1", "t1") == 0
    assert len(noisy.failed_tracks) == 5


def test_remove_failed_track_clears_index_entry():
    registry = TaskRegistry()
    record = registry.create("urlA", "audio", "mp3")
    registry.add_failed_track(record.id, "u1", "t1", "boom")
    assert ("u1", "t1") in registry._failed_track_index

    registry.remove_failed_track("u1", "t1")
    assert ("u1", "t1") not in registry._failed_track_index
    assert record.failed_tracks == []


def test_remove_failed_track_missing_task_in_index_is_safe():
    """TTL-removed task still indexed: pop + miss must not crash."""
    registry = TaskRegistry()
    record = registry.create("urlA", "audio", "mp3")
    registry.add_failed_track(record.id, "u1", "t1", "boom")
    # Simulate TTL removal of the task without cleaning the index.
    with registry._lock:
        registry._tasks.pop(record.id, None)

    assert registry.remove_failed_track("u1", "t1") == 0
    assert ("u1", "t1") not in registry._failed_track_index


def test_mark_completed_sets_fields_and_releases_url():
    registry = TaskRegistry()
    record = registry.create("url1", "audio", "mp3")
    registry.mark_completed(record.id)

    assert record.status is TaskStatus.COMPLETED
    assert record.progress == 100.0
    assert record.finished_at is not None

    fresh = registry.create("url1", "audio", "mp3")
    assert fresh.id != record.id


def test_mark_failed_sets_fields_and_releases_url():
    registry = TaskRegistry()
    record = registry.create("url1", "audio", "mp3")
    registry.mark_failed(record.id, "boom")

    assert record.status is TaskStatus.FAILED
    assert record.error == "boom"
    assert record.finished_at is not None

    fresh = registry.create("url1", "audio", "mp3")
    assert fresh.id != record.id


def test_snapshot_returns_as_dict():
    registry = TaskRegistry()
    record = registry.create("url1", "audio", "mp3")

    snapshot = registry.snapshot()
    assert len(snapshot) == 1
    assert snapshot[0]["id"] == record.id
    assert snapshot[0]["status"] == "queued"


def test_get_unknown_returns_none():
    registry = TaskRegistry()
    assert registry.get("nope") is None


def test_as_dict_excludes_timestamps():
    registry = TaskRegistry()
    record = registry.create("url1", "audio", "mp3")

    data = record.as_dict()
    assert "created_at" not in data
    assert "finished_at" not in data


def test_ttl_cleanup_removes_expired():
    registry = TaskRegistry(ttl_minutes=60)
    record = registry.create("url1", "audio", "mp3")
    registry.mark_completed(record.id)
    record.finished_at = time.time() - 3601

    assert registry.snapshot() == []


def test_ttl_keeps_fresh_completed():
    registry = TaskRegistry(ttl_minutes=60)
    record = registry.create("url1", "audio", "mp3")
    registry.mark_completed(record.id)
    record.finished_at = time.time() - 30 * 60

    assert len(registry.snapshot()) == 1


def test_ttl_zero_never_cleans():
    registry = TaskRegistry(ttl_minutes=0)
    record = registry.create("url1", "audio", "mp3")
    registry.mark_completed(record.id)
    record.finished_at = time.time() - 10 * 24 * 3600

    assert len(registry.snapshot()) == 1


def test_running_task_not_cleaned():
    registry = TaskRegistry(ttl_minutes=60)
    record = registry.create("url1", "audio", "mp3")
    registry.mark_running(record.id)
    record.finished_at = time.time() - 3601  # status guard must win

    assert len(registry.snapshot()) == 1


def test_cleanup_triggers_on_get():
    registry = TaskRegistry(ttl_minutes=60)
    record = registry.create("url1", "audio", "mp3")
    registry.mark_completed(record.id)
    record.finished_at = time.time() - 3601

    assert registry.get(record.id) is None


def test_concurrent_create_distinct_urls():
    registry = TaskRegistry()

    def worker(index: int):
        return registry.create(f"url{index}", "audio", "mp3")

    with ThreadPoolExecutor(max_workers=10) as pool:
        records = list(pool.map(worker, range(10)))

    assert len({record.id for record in records}) == 10
    assert len(registry.snapshot()) == 10


def test_concurrent_create_same_url_dedups():
    registry = TaskRegistry()

    def worker(_index: int):
        return registry.create("same-url", "audio", "mp3")

    with ThreadPoolExecutor(max_workers=10) as pool:
        records = list(pool.map(worker, range(10)))

    assert len({record.id for record in records}) == 1
    assert len(registry.snapshot()) == 1


def test_stale_running_task_marked_failed():
    registry = TaskRegistry(
        ttl_minutes=60, stale_timeout_seconds=4020
    )
    record = registry.create("url1", "audio", "mp3")
    registry.mark_running(record.id)
    record.last_progress_at = time.time() - 5000

    snapshot = registry.snapshot()
    assert len(snapshot) == 1
    assert snapshot[0]["status"] == "failed"
    assert snapshot[0]["error"].startswith("Task stalled")

    fresh = registry.create("url1", "audio", "mp3")
    assert fresh.id != record.id


def test_active_running_task_not_cleaned():
    registry = TaskRegistry(
        ttl_minutes=60, stale_timeout_seconds=4020
    )
    record = registry.create("url1", "audio", "mp3")
    registry.mark_running(record.id)
    record.last_progress_at = time.time() - 10

    snapshot = registry.snapshot()
    assert len(snapshot) == 1
    assert snapshot[0]["status"] == "running"


def test_create_dedups_only_matching_config():
    registry = TaskRegistry()
    audio = registry.create("url1", "audio", "mp3")
    video = registry.create("url1", "video", "BESTp")
    other_audio = registry.create("url1", "audio", "opus")

    assert audio.id != video.id
    assert audio.id != other_audio.id
    assert len(registry.snapshot()) == 3


def test_create_dedups_release_filter_separately():
    registry = TaskRegistry()
    ep = registry.create("url1", "audio", "mp3", release_filter="ep")
    single = registry.create(
        "url1", "audio", "mp3", release_filter="single"
    )
    unfiltered = registry.create("url1", "audio", "mp3")
    again = registry.create("url1", "audio", "mp3", release_filter="ep")

    assert ep.id != single.id
    assert ep.id != unfiltered.id
    assert again.id == ep.id
    assert len(registry.snapshot()) == 3


def test_release_key_released_per_filter():
    registry = TaskRegistry()
    ep = registry.create("url1", "audio", "mp3", release_filter="ep")
    registry.mark_completed(ep.id)
    fresh = registry.create("url1", "audio", "mp3", release_filter="ep")

    assert fresh.id != ep.id


def test_create_dedup_key_is_case_insensitive():
    registry = TaskRegistry()
    first = registry.create("url1", "Audio", "MP3")
    second = registry.create("url1", "audio", "mp3")

    assert first.id == second.id


def test_get_snapshot_returns_detached_copy():
    registry = TaskRegistry()
    record = registry.create("url1", "audio", "mp3")
    registry.add_downloaded(record.id, "/a")

    snapshot = registry.get_snapshot(record.id)
    assert snapshot is not None
    snapshot["downloaded"].append("/mutated")
    snapshot["status"] = "tampered"

    assert record.downloaded == ["/a"]
    assert registry.get(record.id).status is TaskStatus.QUEUED


def test_get_snapshot_unknown_returns_none():
    assert TaskRegistry().get_snapshot("nope") is None


def test_on_task_failed_callback_invoked_on_stale():
    calls = []
    registry = TaskRegistry(
        ttl_minutes=60,
        stale_timeout_seconds=4020,
        on_task_failed=calls.append,
    )
    record = registry.create("url1", "audio", "mp3")
    registry.mark_running(record.id)
    record.last_progress_at = time.time() - 5000

    registry.snapshot()

    assert calls == [record.id]


def test_on_task_failed_callback_not_invoked_for_active():
    calls = []
    registry = TaskRegistry(
        ttl_minutes=60,
        stale_timeout_seconds=4020,
        on_task_failed=calls.append,
    )
    record = registry.create("url1", "audio", "mp3")
    registry.mark_running(record.id)
    record.last_progress_at = time.time() - 10

    registry.snapshot()

    assert calls == []


def test_on_task_failed_callback_not_invoked_for_finished():
    calls = []
    registry = TaskRegistry(on_task_failed=calls.append)
    done = registry.create("url1", "audio", "mp3")
    registry.mark_completed(done.id)
    failed = registry.create("url2", "audio", "mp3")
    registry.mark_failed(failed.id, "boom")

    registry.snapshot()

    assert calls == []


def test_on_task_failed_callback_exception_is_swallowed(caplog):
    calls = []

    def boom(task_id):
        calls.append(task_id)
        raise RuntimeError("callback boom")

    registry = TaskRegistry(
        ttl_minutes=60,
        stale_timeout_seconds=4020,
        on_task_failed=boom,
    )
    record = registry.create("url1", "audio", "mp3")
    registry.mark_running(record.id)
    record.last_progress_at = time.time() - 5000

    with caplog.at_level("WARNING", logger="server.task_registry"):
        snapshot = registry.snapshot()

    assert calls == [record.id]
    assert snapshot[0]["status"] == "failed"
    assert "callback failed" in caplog.text


def test_active_count_counts_queued_and_running():
    registry = TaskRegistry()
    registry.create("url1", "audio", "mp3")
    running = registry.create("url2", "audio", "mp3")
    registry.mark_running(running.id)

    assert registry.active_count() == 2


def test_active_count_excludes_completed_failed():
    registry = TaskRegistry()
    queued = registry.create("url1", "audio", "mp3")
    done = registry.create("url2", "audio", "mp3")
    bad = registry.create("url3", "audio", "mp3")
    registry.mark_completed(done.id)
    registry.mark_failed(bad.id, "boom")

    assert queued.status is TaskStatus.QUEUED
    assert registry.active_count() == 1


def test_active_count_triggers_stale_cleanup():
    calls = []
    registry = TaskRegistry(
        ttl_minutes=60,
        stale_timeout_seconds=4020,
        on_task_failed=calls.append,
    )
    record = registry.create("url1", "audio", "mp3")
    registry.mark_running(record.id)
    record.last_progress_at = time.time() - 5000

    assert registry.active_count() == 0
    assert calls == [record.id]


def test_notify_stale_called_outside_lock():
    state = {}

    def callback(task_id):
        state["task_id"] = task_id
        state["lock_held"] = state["registry"]._lock.locked()

    registry = TaskRegistry(
        ttl_minutes=60,
        stale_timeout_seconds=4020,
        on_task_failed=callback,
    )
    state["registry"] = registry
    record = registry.create("url1", "audio", "mp3")
    registry.mark_running(record.id)
    record.last_progress_at = time.time() - 5000

    registry.snapshot()

    assert state["task_id"] == record.id
    assert state["lock_held"] is False
