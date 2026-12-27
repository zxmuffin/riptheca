"""Tests for server.task_runner title reconciliation."""

from __future__ import annotations

import threading

from core.failures import FailureCategory
from core.models import (
    DownloadJob,
    DownloadMode,
    ReleaseGroup,
    ReleaseType,
)
from server.task_runner import (
    ReleaseTaskRunner,
    ScopedReporter,
    _ProgressCursor,
)


def make_job(title="Wrong Title"):
    return DownloadJob(
        url="https://example.com/a",
        mode=DownloadMode.AUDIO,
        title=title,
    )


def make_runner(mocker, tmp_path, actual_title):
    server = mocker.Mock()
    server.post_processor.actual_title.return_value = actual_title
    resolved = mocker.Mock()
    resolved.output_dir = str(tmp_path)
    resolved.filename_template = "01 - Real Title.opus"
    server.sorter.resolve.return_value = resolved
    return ReleaseTaskRunner(server), server


def test_reconcile_title_renames_and_retitles(
    mocker, tmp_path, caplog
):
    runner, server = make_runner(mocker, tmp_path, "Real Title")
    source = tmp_path / "01 - Wrong Title.opus"
    source.write_text("x")
    with caplog.at_level("INFO", logger="server.task_runner"):
        path, job = runner._reconcile_title(make_job(), str(source))
    assert path == str(tmp_path / "01 - Real Title.opus")
    assert (tmp_path / "01 - Real Title.opus").exists()
    assert not source.exists()
    assert job.title == "Real Title"
    server.progress.log.assert_not_called()
    assert "title rename" in caplog.text


def test_reconcile_title_keeps_path_when_titles_match(mocker, tmp_path):
    runner, server = make_runner(mocker, tmp_path, "Wrong Title")
    source = tmp_path / "01 - Wrong Title.opus"
    source.write_text("x")
    path, job = runner._reconcile_title(make_job(), str(source))
    assert path == str(source)
    assert job.title == "Wrong Title"
    server.sorter.resolve.assert_not_called()


def test_reconcile_title_keeps_old_name_when_actual_missing(
    mocker, tmp_path
):
    runner, server = make_runner(mocker, tmp_path, None)
    source = tmp_path / "01 - Wrong Title.opus"
    source.write_text("x")
    path, job = runner._reconcile_title(make_job(), str(source))
    assert path == str(source)
    assert job.title == "Wrong Title"


def test_reconcile_title_moves_integrity_index(mocker, tmp_path):
    runner, server = make_runner(mocker, tmp_path, "Real Title")
    source = tmp_path / "01 - Wrong Title.opus"
    source.write_text("x")
    path, _job = runner._reconcile_title(make_job(), str(source))
    assert path == str(tmp_path / "01 - Real Title.opus")
    server.downloader.move_index_entry.assert_called_once_with(
        str(source), str(tmp_path / "01 - Real Title.opus")
    )


def test_reconcile_title_rename_failure_keeps_index(mocker, tmp_path):
    runner, server = make_runner(mocker, tmp_path, "Real Title")
    source = tmp_path / "01 - Wrong Title.opus"
    source.write_text("x")
    (tmp_path / "01 - Real Title.opus").mkdir()
    path, _job = runner._reconcile_title(make_job(), str(source))
    assert path == str(source)
    server.downloader.move_index_entry.assert_not_called()


def test_reconcile_title_no_index_move_when_titles_match(mocker, tmp_path):
    runner, server = make_runner(mocker, tmp_path, "Wrong Title")
    source = tmp_path / "01 - Wrong Title.opus"
    source.write_text("x")
    path, _job = runner._reconcile_title(make_job(), str(source))
    assert path == str(source)
    server.downloader.move_index_entry.assert_not_called()


def test_process_groups_stops_after_current_group_on_drain(
    mocker,
):
    server = mocker.Mock()
    server._shutdown_event.is_set.return_value = False
    server._is_stopped.return_value = False
    server.downloader.is_draining.side_effect = [False, True]
    server.sorter.resolve.side_effect = lambda job: job
    server._group_window.return_value = 1
    runner = ReleaseTaskRunner(server)
    runner._download_group = mocker.Mock(
        return_value=([], [])
    )
    runner._sleep_between_groups = mocker.Mock()
    group = ReleaseGroup(
        type=ReleaseType.ALBUM,
        title="A",
        artist="B",
        jobs=[make_job()],
    )

    failures = runner._process_groups(
        [group, group], mocker.Mock()
    )

    assert failures == []
    runner._download_group.assert_called_once()
    runner._sleep_between_groups.assert_not_called()


def test_finalize_removes_session_task(mocker):
    server = mocker.Mock()
    server.downloader.is_draining.return_value = False
    runner = ReleaseTaskRunner(server)

    runner._finalize_task("t1", [])

    server._session.remove_task.assert_called_once_with(
        "t1"
    )


def test_finalize_marks_cancelled_on_drain(mocker):
    server = mocker.Mock()
    server.downloader.is_draining.return_value = True
    runner = ReleaseTaskRunner(server)

    runner._finalize_task("t1", [])

    server._session.record.assert_called_once_with(
        {"task": "t1", "s": "cancelled"}
    )


def test_finalize_does_not_cleanup_cache(mocker):
    server = mocker.Mock()
    server.downloader.is_draining.return_value = False
    runner = ReleaseTaskRunner(server)

    runner._finalize_task("t1", [])

    server.post_processor.cleanup_cache.assert_not_called()


def test_handle_failed_records_session_event(mocker):
    server = mocker.Mock()
    runner = ReleaseTaskRunner(server)
    cursor = _ProgressCursor(task_id="t1", total=1)
    job = make_job()

    runner._handle_failed(
        job,
        "boom",
        FailureCategory.TIMEOUT,
        cursor,
    )

    server._session.record.assert_called_once_with(
        {
            "task": "t1",
            "url": job.url,
            "s": "failed",
            "cat": "timeout",
        }
    )


def test_process_groups_merges_window(mocker):
    server = mocker.Mock()
    server._shutdown_event.is_set.return_value = False
    server._is_stopped.return_value = False
    server.downloader.is_draining.return_value = False
    server._group_window.return_value = 2
    server.sorter.resolve.side_effect = lambda job: job
    runner = ReleaseTaskRunner(server)
    runner._download_group = mocker.Mock(return_value=([], []))
    runner._sleep_between_groups = mocker.Mock()
    groups = [
        ReleaseGroup(
            type=ReleaseType.ALBUM,
            title=f"a{index}",
            artist="x",
            jobs=[make_job(f"t{index}")],
        )
        for index in range(3)
    ]

    runner._process_groups(groups, mocker.Mock())

    assert runner._download_group.call_count == 2
    first = runner._download_group.call_args_list[0].args[0]
    assert [job.title for job in first.jobs] == ["t0", "t1"]


def test_process_groups_rereads_window_each_pass(mocker):
    """A profile switch mid-task widens the next window (F4/F5)."""
    server = mocker.Mock()
    server._shutdown_event.is_set.return_value = False
    server._is_stopped.return_value = False
    server.downloader.is_draining.return_value = False
    # low (1) on the first pass, medium/high (2) from the next one.
    server._group_window.side_effect = [1, 2, 2]
    server.sorter.resolve.side_effect = lambda job: job
    runner = ReleaseTaskRunner(server)
    runner._download_group = mocker.Mock(return_value=([], []))
    runner._sleep_between_groups = mocker.Mock()
    groups = [
        ReleaseGroup(
            type=ReleaseType.ALBUM,
            title=f"a{index}",
            artist="x",
            jobs=[make_job(f"t{index}")],
        )
        for index in range(4)
    ]

    runner._process_groups(groups, mocker.Mock())

    assert runner._download_group.call_count == 3
    sizes = [
        len(call.args[0].jobs)
        for call in runner._download_group.call_args_list
    ]
    assert sizes == [1, 2, 1]


def test_process_groups_skips_resolved_jobs(mocker):
    server = mocker.Mock()
    server._shutdown_event.is_set.return_value = False
    server._is_stopped.return_value = False
    server.downloader.is_draining.side_effect = [
        False,
        False,
    ]
    server._group_window.return_value = 1
    runner = ReleaseTaskRunner(server)
    runner._download_group = mocker.Mock(
        return_value=([], [])
    )
    job = make_job()
    job.output_dir = "x"
    job.filename_template = "f"
    group = ReleaseGroup(
        type=ReleaseType.ALBUM,
        title="A",
        artist="B",
        jobs=[job],
    )

    runner._process_groups([group], mocker.Mock())

    server.sorter.resolve.assert_not_called()


def test_run_begins_scope_with_group_label(mocker):
    server = mocker.Mock()
    server._shutdown_event.is_set.return_value = False
    runner = ReleaseTaskRunner(server)
    group = ReleaseGroup(
        type=ReleaseType.ALBUM,
        title="Discovery",
        artist="Daft Punk",
        jobs=[make_job()],
    )
    runner._prepare_groups = mocker.Mock(
        return_value=([group], 1)
    )
    runner._process_groups = mocker.Mock(return_value=[])
    runner._run_retry_passes = mocker.Mock(return_value=[])
    runner._finalize_task = mocker.Mock()

    runner.run("t1", "u", DownloadMode.AUDIO, "mp3", None)

    server.progress.begin_scope.assert_called_once_with(
        "t1", "Discovery", 1
    )


def test_finalize_ends_scope(mocker):
    server = mocker.Mock()
    server.downloader.is_draining.return_value = False
    runner = ReleaseTaskRunner(server)

    runner._finalize_task("t1", [])

    server.progress.end_scope.assert_called_once_with(
        "t1", failed=0, phase="done"
    )


def test_handle_failed_updates_scope_counters(mocker):
    server = mocker.Mock()
    runner = ReleaseTaskRunner(server)
    cursor = _ProgressCursor(task_id="t1", total=2)
    job = make_job()

    runner._handle_failed(
        job, "boom", FailureCategory.TIMEOUT, cursor
    )

    assert job.url in cursor.failed_urls
    server.progress.update_scope.assert_called_with(
        "t1", failed=1, done=0
    )


def test_handle_complete_updates_scope_counters(mocker):
    server = mocker.Mock()
    server._download_base.return_value = "/tmp"
    runner = ReleaseTaskRunner(server)
    cursor = _ProgressCursor(task_id="t1", total=2)
    job = make_job()
    runner._reconcile_title = mocker.Mock(
        return_value=("/tmp/x", job)
    )

    runner._handle_complete(
        cursor, job, "/tmp/x", set(), threading.Lock()
    )

    server.progress.update_scope.assert_called_with(
        "t1", done=1, failed=0
    )


def test_handle_complete_prunes_failed_track_by_original_title(mocker):
    server = mocker.Mock()
    server._download_base.return_value = "/tmp"
    runner = ReleaseTaskRunner(server)
    cursor = _ProgressCursor(task_id="t1", total=1)
    job = make_job(title="Old Title")
    reconciled = job.model_copy(update={"title": "New Title"})
    runner._reconcile_title = mocker.Mock(
        return_value=("/tmp/new.opus", reconciled)
    )

    runner._handle_complete(
        cursor, job, "/tmp/new.opus", set(), threading.Lock()
    )

    server.tasks.remove_failed_track.assert_called_once_with(
        job.url, "Old Title"
    )


def test_scoped_reporter_injects_scope(mocker):
    base = mocker.Mock()
    reporter = ScopedReporter(base, "s1")

    reporter.start_task("f1", "Track")
    reporter.finish_task("f1", outcome="failed")

    base.start_task.assert_called_once_with(
        "f1", "Track", scope_id="s1"
    )
    base.finish_task.assert_called_once_with(
        "f1", outcome="failed"
    )


def _cover_job():
    return DownloadJob(
        url="https://music.youtube.com/watch?v=abc",
        mode=DownloadMode.AUDIO,
        title="A",
        output_dir="/mix",
        filename_template="01 - A.mp3",
    )


def _cover_group(thumbnail_url):
    return ReleaseGroup(
        type=ReleaseType.VARIOUS,
        title="Mix",
        artist="Uploader",
        thumbnail_url=thumbnail_url,
        jobs=[_cover_job()],
    )


def _cover_runner(mocker):
    server = mocker.Mock()
    server._shutdown_event.is_set.return_value = False
    server._is_stopped.return_value = False
    server.downloader.is_draining.return_value = False
    server._group_window.return_value = 1
    return server, ReleaseTaskRunner(server)


def test_process_groups_writes_container_cover_before_download(mocker):
    server, runner = _cover_runner(mocker)
    order = []
    claimed_seen = []
    server.post_processor.write_group_cover.side_effect = (
        lambda group, directory: order.append("cover")
    )

    def fake_download(group, cursor, claimed=None):
        order.append("download")
        claimed_seen.append(set(claimed or ()))
        return [], []

    runner._download_group = fake_download
    group = _cover_group("https://x/container.png")

    runner._process_groups([group], mocker.Mock())

    assert order == ["cover", "download"]
    server.post_processor.write_group_cover.assert_called_once_with(
        group, "/mix"
    )
    assert "/mix" in claimed_seen[0]


def test_process_groups_claims_dir_without_container_art(mocker):
    server, runner = _cover_runner(mocker)
    claimed_seen = []

    def fake_download(group, cursor, claimed=None):
        claimed_seen.append(set(claimed or ()))
        return [], []

    runner._download_group = fake_download

    runner._process_groups([_cover_group(None)], mocker.Mock())

    assert claimed_seen == [{"/mix"}]
