"""Tests for server.retry_queue: integrity, quarantine, dedupe."""

from __future__ import annotations

import json
import logging

import pytest

from core.failures import FailureCategory
from core.models import AudioFormat, DownloadJob, DownloadMode
from server.retry_queue import RetryQueue

LOGGER = "riptheca.console"


def make_job(url="https://example.com/a", title="Song"):
    return DownloadJob(
        url=url,
        mode=DownloadMode.AUDIO,
        title=title,
        artist="Artist",
        audio_format=AudioFormat.MP3,
    )


@pytest.fixture()
def queue_path(tmp_path):
    return tmp_path / "retry_candidates.json"


@pytest.fixture()
def queue(queue_path):
    return RetryQueue(lambda: str(queue_path))


def quarantined(queue_path):
    return sorted(
        queue_path.parent.glob(queue_path.name + ".corrupt-*")
    )


def test_save_creates_missing_file(queue, queue_path):
    assert queue.save([(make_job(), "boom")]) == 1
    records = json.loads(queue_path.read_text(encoding="utf-8"))
    assert len(records) == 1
    assert records[0]["error"] == "boom"


def test_save_dedupes_identical_job(queue, queue_path):
    job = make_job()
    assert queue.save([(job, "boom")]) == 1
    assert queue.save([(job, "boom")]) == 0
    records = json.loads(queue_path.read_text(encoding="utf-8"))
    assert len(records) == 1


def test_save_keeps_records_per_release_filter(queue, queue_path):
    ep = make_job()
    ep.release_filter = "ep"
    single = make_job()
    single.release_filter = "single"
    assert queue.save([(ep, "boom")]) == 1
    assert queue.save([(single, "boom")]) == 1
    records = json.loads(queue_path.read_text(encoding="utf-8"))
    assert len(records) == 2


def test_save_accepts_three_tuples(queue, queue_path):
    failures = [(make_job(), "boom", FailureCategory.BOT)]
    assert queue.save(failures) == 1
    records = json.loads(queue_path.read_text(encoding="utf-8"))
    assert records[0]["error"] == "boom"


def test_load_returns_validated_records(queue):
    queue.save([(make_job(), "boom")])
    loaded = queue.load()
    assert len(loaded) == 1
    assert loaded[0]["error"] == "boom"


def test_corrupt_file_load_returns_empty(queue, queue_path):
    queue_path.write_text("{not json", encoding="utf-8")
    assert queue.load() == []


def test_corrupt_file_is_quarantined_on_save(
    queue, queue_path, caplog
):
    queue_path.write_text("{not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        added = queue.save([(make_job(), "boom")])
    assert added == 1
    moved = quarantined(queue_path)
    assert len(moved) == 1
    assert moved[0].read_text(encoding="utf-8") == "{not json"
    records = json.loads(queue_path.read_text(encoding="utf-8"))
    assert len(records) == 1
    assert any(
        "corrupt" in record.getMessage().lower()
        for record in caplog.records
    )


def test_corrupt_file_remove_quarantines_without_rewriting(
    queue, queue_path
):
    queue_path.write_text("{not json", encoding="utf-8")
    assert queue.remove(make_job()) is False
    assert len(quarantined(queue_path)) == 1
    assert not queue_path.exists()


def test_unavailable_file_save_returns_minus_one(
    queue, queue_path, mocker
):
    queue_path.write_text("[]", encoding="utf-8")
    mocker.patch(
        "builtins.open", side_effect=PermissionError("locked")
    )
    assert queue.save([(make_job(), "boom")]) == -1
    assert queue_path.read_text(encoding="utf-8") == "[]"
    assert quarantined(queue_path) == []


def test_unavailable_file_remove_returns_false(
    queue, queue_path, mocker
):
    queue_path.write_text("[]", encoding="utf-8")
    mocker.patch(
        "builtins.open", side_effect=PermissionError("locked")
    )
    assert queue.remove(make_job()) is False
    assert queue_path.read_text(encoding="utf-8") == "[]"


def test_clear_removes_file(queue, queue_path):
    queue.save([(make_job(), "boom")])
    queue.clear()
    assert not queue_path.exists()


def test_clear_missing_file_is_noop(queue):
    queue.clear()


def test_save_persists_failure_category(queue, queue_path):
    job = make_job()

    queue.save([(job, "boom", FailureCategory.BOT)])

    raw = json.loads(queue_path.read_text(encoding="utf-8"))
    assert raw[0]["category"] == "bot"
    assert queue.load()[0]["category"] is FailureCategory.BOT


def test_load_without_category_falls_back_to_unknown(
    queue, queue_path
):
    job = make_job()

    queue.save([(job, "boom")])

    raw = json.loads(queue_path.read_text(encoding="utf-8"))
    assert "category" not in raw[0]
    assert (
        queue.load()[0]["category"] is FailureCategory.UNKNOWN
    )
