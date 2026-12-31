"""Tests for the manual integrity scan controller and server hooks."""

from __future__ import annotations

import time
from pathlib import Path

from core.models import DownloadMode
from infra import integrity
from infra.binaries import binary_name
from server.app import RipthecaServer
from server.scan_controller import ScanController


class _FakeProgress:
    def __init__(self):
        self.logs = []
        self.events = []
        self.badge = []

    def log(self, level, message):
        self.logs.append((level, message))

    def begin_scope(self, scope_id, label, total=None):
        self.events.append(("begin", scope_id, label, total))

    def update_scope(
        self,
        scope_id,
        *,
        label=None,
        total=None,
        done=None,
        failed=None,
        phase=None,
    ):
        self.events.append(("update", done, failed, phase))

    def end_scope(self, scope_id, *, failed=None, phase="done"):
        self.events.append(("end", failed, phase))

    def set_scanning(self, active):
        self.badge.append(bool(active))

    def retire_finished(self):
        self.events.append(("retire",))

    def set_hotkey_hint(self, key, hint, *, alert=False, dim=False):
        pass


class _FakeServer:
    def __init__(self, base: Path, *, allowed: bool = True):
        self.base = str(base)
        self.allowed = allowed
        self.progress = _FakeProgress()
        self.flushed = 0
        self.syncs = 0

    def _download_base(self) -> str:
        return self.base

    def _scan_allowed(self) -> bool:
        return self.allowed

    def _sync_scan_hint(self) -> None:
        self.syncs += 1

    def flush_pending_tasks(self) -> None:
        self.flushed += 1


def _bin_dir(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / binary_name("ffprobe")).write_text(
        "", encoding="utf-8"
    )
    (bin_dir / binary_name("ffmpeg")).write_text(
        "", encoding="utf-8"
    )
    return bin_dir


def _downloads(tmp_path: Path, names: list[str]) -> Path:
    root = tmp_path / "downloads"
    root.mkdir()
    for name in names:
        (root / name).write_bytes(b"x" * 16)
    return root


def _controller(
    tmp_path: Path, server: _FakeServer
) -> ScanController:
    return ScanController(
        server,
        bin_dir=_bin_dir(tmp_path),
        log_dir=tmp_path / "logs",
        index_path=tmp_path / "integrity_index.json",
        workers=2,
    )


def _wait_done(server: _FakeServer, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and server.flushed == 0:
        time.sleep(0.01)
    assert server.flushed >= 1


def test_controller_defaults_to_auto_concurrency(tmp_path, monkeypatch):
    root = _downloads(tmp_path, ["a.opus"])
    server = _FakeServer(root)
    controller = ScanController(
        server,
        bin_dir=_bin_dir(tmp_path),
        log_dir=tmp_path / "logs",
        index_path=tmp_path / "integrity_index.json",
    )
    seen = {}

    def fake_check(path, bin_dir, **kwargs):
        seen["threads"] = kwargs.get("decode_threads")
        return []

    monkeypatch.setattr(integrity, "check_file", fake_check)
    monkeypatch.setattr(
        integrity, "scan_concurrency", lambda kind, **kw: (7, 0)
    )
    assert controller.start("audio") is True
    _wait_done(server)
    assert seen["threads"] == 0
    log_text = (
        tmp_path / "logs" / integrity.SCAN_LOG_NAME
    ).read_text(encoding="utf-8")
    assert "workers=7-7 threads=0" in log_text


def test_start_refuses_when_not_idle(tmp_path):
    server = _FakeServer(tmp_path, allowed=False)
    controller = _controller(tmp_path, server)
    assert controller.start("audio") is False
    assert controller.is_scanning() is False
    assert server.progress.badge == []
    assert server.progress.logs == []


def test_scan_reports_broken_file_and_writes_log(
    tmp_path, monkeypatch
):
    root = _downloads(tmp_path, ["ok.opus", "bad.opus"])
    server = _FakeServer(root)
    controller = _controller(tmp_path, server)
    monkeypatch.setattr(
        integrity,
        "check_file",
        lambda path, bin_dir, **kwargs: (
            [integrity.IntegrityProblem("L1", "ffprobe: bad")]
            if path.name == "bad.opus"
            else []
        ),
    )
    assert controller.start("audio") is True
    _wait_done(server)
    assert controller.is_scanning() is False
    assert any(
        level == "error"
        and "Broken file: bad.opus — L1: ffprobe: bad" in message
        for level, message in server.progress.logs
    )
    assert any(
        "1 broken / 1 ok" in message
        for _level, message in server.progress.logs
    )
    assert server.progress.badge == [True, False]
    assert (
        "begin",
        "integrity-scan",
        "Audio integrity scan",
        2,
    ) in server.progress.events
    assert ("update", 0, None, "scanning") in server.progress.events
    assert ("end", 1, "done") in server.progress.events
    log_text = (
        tmp_path / "logs" / integrity.SCAN_LOG_NAME
    ).read_text(encoding="utf-8")
    assert "BROKEN | bad.opus | L1: ffprobe: bad" in log_text
    assert "checked=2 broken=1 ok=1 total=2" in log_text


def test_scan_without_ffprobe_reports_error(tmp_path):
    root = _downloads(tmp_path, ["a.opus"])
    server = _FakeServer(root)
    controller = ScanController(
        server,
        bin_dir=tmp_path / "empty_bin",
        log_dir=tmp_path / "logs",
        index_path=tmp_path / "integrity_index.json",
    )
    assert controller.start("audio") is True
    _wait_done(server)
    assert any(
        level == "error" and "Can't run the integrity scan" in message
        for level, message in server.progress.logs
    )
    assert not (
        tmp_path / "logs" / integrity.SCAN_LOG_NAME
    ).exists()
    assert server.progress.events == []


def test_scan_empty_folder_logs_milestone(tmp_path):
    root = _downloads(tmp_path, [])
    server = _FakeServer(root)
    controller = _controller(tmp_path, server)
    assert controller.start("video") is True
    _wait_done(server)
    assert any(
        "no video files" in message
        for _level, message in server.progress.logs
    )


def test_abort_marks_scan_interrupted(tmp_path, monkeypatch):
    root = _downloads(
        tmp_path, [f"f{i}.opus" for i in range(30)]
    )
    server = _FakeServer(root)
    controller = _controller(tmp_path, server)

    def slow_check(path, bin_dir, **kwargs):
        time.sleep(0.01)
        return []

    monkeypatch.setattr(integrity, "check_file", slow_check)
    assert controller.start("audio") is True
    assert controller.abort() is True
    _wait_done(server)
    log_text = (
        tmp_path / "logs" / integrity.SCAN_LOG_NAME
    ).read_text(encoding="utf-8")
    assert "status=INTERRUPTED" in log_text


def test_toggle_aborts_running_scan(tmp_path, monkeypatch):
    root = _downloads(
        tmp_path, [f"f{i}.opus" for i in range(30)]
    )
    server = _FakeServer(root)
    controller = _controller(tmp_path, server)

    def slow_check(path, bin_dir, **kwargs):
        time.sleep(0.01)
        return []

    monkeypatch.setattr(integrity, "check_file", slow_check)
    assert controller.toggle("audio") is True
    assert controller.is_scanning() is True
    assert controller.toggle("video") is True
    _wait_done(server)


def test_scan_drops_scope_row_after_completion(tmp_path, monkeypatch):
    root = _downloads(tmp_path, ["a.opus", "b.opus"])
    server = _FakeServer(root)
    controller = _controller(tmp_path, server)
    monkeypatch.setattr(
        integrity,
        "check_file",
        lambda path, bin_dir, **kwargs: [],
    )
    assert controller.start("audio") is True
    _wait_done(server)
    events = server.progress.events
    assert ("end", 0, "done") in events
    assert events[-1] == ("retire",)


def test_aborted_scan_drops_scope_row(tmp_path, monkeypatch):
    root = _downloads(
        tmp_path, [f"f{i}.opus" for i in range(30)]
    )
    server = _FakeServer(root)
    controller = _controller(tmp_path, server)

    def slow_check(path, bin_dir, **kwargs):
        time.sleep(0.01)
        return []

    monkeypatch.setattr(integrity, "check_file", slow_check)
    assert controller.start("audio") is True
    assert controller.abort() is True
    _wait_done(server)
    events = server.progress.events
    assert ("end", 0, "cancelled") in events
    assert events[-1] == ("retire",)


def _server(tmp_path, mocker):
    config = mocker.Mock()
    config.get.side_effect = lambda key, default=None: {
        "download_folder": str(tmp_path / "downloads"),
    }.get(key, default)
    return RipthecaServer(
        resolver=mocker.Mock(),
        downloader=mocker.Mock(),
        sorter=mocker.Mock(),
        config=config,
        progress=mocker.Mock(),
        post_processor=mocker.Mock(),
    )


def test_scan_allowed_is_idle_only(tmp_path, mocker):
    server = _server(tmp_path, mocker)
    assert server._scan_allowed() is True
    server.tasks.create("u", "audio", "mp3")
    assert server._scan_allowed() is False


def test_scan_allowed_blocked_by_prompt(tmp_path, mocker):
    server = _server(tmp_path, mocker)
    server._enter_prompt("batch")
    assert server._scan_allowed() is False
    server._exit_prompt()
    assert server._scan_allowed() is True


def test_sync_scan_hint_states(tmp_path, mocker):
    server = _server(tmp_path, mocker)
    server.scan = mocker.Mock()
    server.scan.is_scanning.return_value = False
    server._sync_scan_hint()
    server.progress.set_hotkey_hint.assert_called_with(
        "f6", "F6/F7 Audio/Video Scan"
    )
    server.scan.is_scanning.return_value = True
    server._sync_scan_hint()
    server.progress.set_hotkey_hint.assert_called_with(
        "f6", "F6/F7 Abort scan", alert=True
    )
    server.scan.is_scanning.return_value = False
    server.tasks.create("u", "audio", "mp3")
    server._sync_scan_hint()
    server.progress.set_hotkey_hint.assert_called_with(
        "f6", "F6/F7 Audio/Video Scan", dim=True
    )


def _resume_server(tmp_path, mocker):
    server = _server(tmp_path, mocker)
    server._session_path = str(tmp_path / "session.json")
    server._executor = mocker.Mock()
    server._resolve_executor = mocker.Mock()
    server.progress.set_hotkey_hint.reset_mock()
    return server


def test_resume_from_session_dims_scan_hint(tmp_path, mocker):
    server = _resume_server(tmp_path, mocker)
    server.resume_from_session(
        [
            {
                "source_url": "u1",
                "mode": "audio",
                "quality": "mp3",
                "state": "queued",
            }
        ]
    )
    server.progress.set_hotkey_hint.assert_called_with(
        "f6", "F6/F7 Audio/Video Scan", dim=True
    )


def test_resume_from_retry_dims_scan_hint(tmp_path, mocker):
    from core.models import DownloadJob

    server = _resume_server(tmp_path, mocker)
    job = DownloadJob(url="u", mode=DownloadMode.AUDIO, title="t")
    server.resume_from_retry([job])
    server.progress.set_hotkey_hint.assert_called_with(
        "f6", "F6/F7 Audio/Video Scan", dim=True
    )


def test_retry_batch_dims_scan_hint(tmp_path, mocker):
    from core.models import DownloadJob

    server = _resume_server(tmp_path, mocker)
    job = DownloadJob(url="u", mode=DownloadMode.AUDIO, title="t")
    server._submit_retry_batch([(job, "err")])
    server.progress.set_hotkey_hint.assert_called_with(
        "f6", "F6/F7 Audio/Video Scan", dim=True
    )


def test_toggle_scan_warns_when_busy(tmp_path, mocker):
    server = _server(tmp_path, mocker)
    server.scan = mocker.Mock()
    server.scan.toggle.return_value = False
    server.scan.is_scanning.return_value = False
    assert server.toggle_scan("audio") is False
    server.progress.log.assert_called_with(
        "warning",
        "Can't run the integrity scan while a download "
        "or a prompt is in progress",
    )


def test_download_route_queues_during_scan(tmp_path, mocker):
    server = _server(tmp_path, mocker)
    server.scan = mocker.Mock()
    server.scan.is_scanning.return_value = True
    server._submit_download = mocker.Mock()
    response = server.app.test_client().post(
        "/download",
        json={"url": "https://music.youtube.com/watch?v=x"},
    )
    assert response.status_code == 202
    assert response.get_json()["message"] == "Queued pending scan"
    assert server._pending_tasks == [
        (
            "https://music.youtube.com/watch?v=x",
            DownloadMode.AUDIO,
            "mp3",
            None,
            None,
            None,
        )
    ]
    server._submit_download.assert_not_called()


def test_scan_sees_index_written_after_controller_created(
    tmp_path, monkeypatch
):
    root = _downloads(tmp_path, ["a.opus"])
    server = _FakeServer(root)
    controller = _controller(tmp_path, server)
    monkeypatch.setattr(
        integrity,
        "check_file",
        lambda path, bin_dir, **kwargs: [],
    )
    writer = integrity.IntegrityIndex(
        tmp_path / "integrity_index.json", flush_delay=10.0
    )
    writer.record("a.opus", duration=10.0, size=16)
    writer.flush()
    assert controller.start("audio") is True
    _wait_done(server)
    assert any(
        "Integrity scan complete: 0 broken / 1 ok" in message
        and "duration" not in message
        for _level, message in server.progress.logs
    )


def test_scan_reports_missing_duration_reference(tmp_path, monkeypatch):
    root = _downloads(tmp_path, ["a.opus"])
    server = _FakeServer(root)
    controller = _controller(tmp_path, server)
    monkeypatch.setattr(
        integrity,
        "check_file",
        lambda path, bin_dir, **kwargs: [],
    )
    assert controller.start("audio") is True
    _wait_done(server)
    assert any(
        "1 file(s) without a saved duration to compare" in message
        for _level, message in server.progress.logs
    )
