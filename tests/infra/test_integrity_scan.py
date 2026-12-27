"""Tests for infra.integrity run_scan and the ScanLog writer."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from infra import integrity
from infra.integrity import (
    BrokenFile,
    IntegrityIndex,
    IntegrityProblem,
    ScanLog,
    ScanReport,
    run_scan,
)


def _files(tmp_path: Path, names: list[str]) -> list[Path]:
    root = tmp_path / "downloads"
    root.mkdir()
    created = []
    for name in names:
        path = root / name
        path.write_bytes(b"x" * 16)
        created.append(path)
    return created


def test_run_scan_collects_broken_and_calls_hooks(
    tmp_path, monkeypatch
):
    files = _files(tmp_path, ["ok.opus", "bad.opus"])
    root = tmp_path / "downloads"
    monkeypatch.setattr(
        integrity,
        "check_file",
        lambda path, bin_dir, **kwargs: (
            [IntegrityProblem("L1", "ffprobe: bad")]
            if path.name == "bad.opus"
            else []
        ),
    )
    progress: list[tuple[int, int]] = []
    broken: list[BrokenFile] = []
    report = run_scan(
        files,
        root,
        tmp_path / "bin",
        "audio",
        index=IntegrityIndex(tmp_path / "index.json"),
        on_progress=(
            lambda checked, total: progress.append(
                (checked, total)
            )
        ),
        on_broken=broken.append,
    )
    assert report.total == 2
    assert report.checked == 2
    assert len(report.broken) == 1
    assert report.broken[0].rel_path == "bad.opus"
    assert report.broken[0].reason == "L1: ffprobe: bad"
    assert broken == report.broken
    assert progress[-1] == (2, 2)
    assert report.interrupted is False


def test_run_scan_counts_index_references(tmp_path, monkeypatch):
    files = _files(tmp_path, ["ref.opus", "bare.opus"])
    root = tmp_path / "downloads"
    index = IntegrityIndex(tmp_path / "index.json")
    index.record("ref.opus", duration=12.0, size=16)
    seen = {}

    def fake_check(path, bin_dir, **kwargs):
        seen[path.name] = kwargs.get("expected")
        return []

    monkeypatch.setattr(integrity, "check_file", fake_check)
    report = run_scan(
        files, root, tmp_path / "bin", "audio", index=index
    )
    assert seen["ref.opus"] == {
        "size": 16,
        "duration": 12.0,
    }
    assert seen["bare.opus"] is None
    assert report.referenced == 1


def test_run_scan_stops_when_cancelled(tmp_path, monkeypatch):
    files = _files(
        tmp_path, [f"f{i}.opus" for i in range(8)]
    )
    root = tmp_path / "downloads"
    cancel = threading.Event()
    cancel.set()
    monkeypatch.setattr(
        integrity, "check_file", lambda *a, **k: []
    )
    report = run_scan(
        files, root, tmp_path / "bin", "audio", cancel=cancel
    )
    assert report.interrupted is True
    assert report.checked == 0
    assert report.total == 8


def test_scan_log_writes_header_broken_and_summary(tmp_path):
    log_path = tmp_path / "logs" / integrity.SCAN_LOG_NAME
    log = ScanLog(log_path)
    entry = BrokenFile(
        "opus/Artist/Album/01 - Track.opus",
        (IntegrityProblem("L2", "decode error: boom"),),
    )
    log.open(
        kind="audio",
        root=tmp_path / "downloads",
        total=3,
        deep=True,
        ffprobe_version="ffprobe version 7.0",
    )
    log.add_broken(entry)
    report = ScanReport(
        kind="audio",
        root=tmp_path / "downloads",
        total=3,
        checked=3,
        broken=[entry],
        referenced=2,
        interrupted=False,
        elapsed=4.26,
    )
    log.close(report)
    text = log_path.read_text(encoding="utf-8")
    assert "# kind: audio" in text
    assert "# levels: L1+L2+L3" in text
    assert "# ffprobe: ffprobe version 7.0" in text
    assert (
        "BROKEN | opus/Artist/Album/01 - Track.opus | "
        "L2: decode error: boom"
    ) in text
    assert (
        "checked=3 broken=1 ok=2 total=3 L3=2 "
        "elapsed=4.3s status=OK"
    ) in text


def test_scan_log_marks_interrupted(tmp_path):
    log_path = tmp_path / "logs" / integrity.SCAN_LOG_NAME
    log = ScanLog(log_path)
    log.open(
        kind="video",
        root=tmp_path / "downloads",
        total=5,
        deep=True,
        ffprobe_version="v",
    )
    report = ScanReport(
        kind="video",
        root=tmp_path / "downloads",
        total=5,
        checked=2,
        broken=[],
        referenced=0,
        interrupted=True,
        elapsed=0.5,
    )
    log.close(report)
    text = log_path.read_text(encoding="utf-8")
    assert "status=INTERRUPTED" in text


def test_scan_log_truncates_on_reopen(tmp_path):
    log_path = tmp_path / "logs" / integrity.SCAN_LOG_NAME
    first = ScanLog(log_path)
    first.open(
        kind="audio",
        root=tmp_path,
        total=1,
        deep=True,
        ffprobe_version="v1",
    )
    first.add_broken(
        BrokenFile("old.opus", (IntegrityProblem("L1", "old"),))
    )
    first.abort()
    second = ScanLog(log_path)
    second.open(
        kind="audio",
        root=tmp_path,
        total=1,
        deep=True,
        ffprobe_version="v2",
    )
    second.close(
        ScanReport(
            kind="audio",
            root=tmp_path,
            total=1,
            checked=1,
            broken=[],
            referenced=0,
            interrupted=False,
            elapsed=0.1,
        )
    )
    text = log_path.read_text(encoding="utf-8")
    assert "old.opus" not in text
    assert "# ffprobe: v2" in text


def test_tool_version_missing_binary(tmp_path):
    assert integrity.tool_version(tmp_path) == "missing"


@pytest.mark.parametrize(
    ("kind", "cores", "expected"),
    [
        ("audio", 1, (1, 0)),
        ("audio", 2, (1, 0)),
        ("audio", 4, (1, 0)),
        ("audio", 6, (1, 0)),
        ("audio", 8, (2, 0)),
        ("audio", 10, (2, 0)),
        ("audio", 12, (3, 0)),
        ("audio", 16, (4, 0)),
        ("audio", 20, (5, 0)),
        ("audio", 32, (8, 0)),
        ("audio", 48, (12, 0)),
        ("audio", 64, (12, 0)),
        ("video", 1, (1, 1)),
        ("video", 2, (1, 1)),
        ("video", 3, (1, 1)),
        ("video", 4, (1, 2)),
        ("video", 6, (1, 3)),
        ("video", 8, (1, 4)),
        ("video", 10, (2, 4)),
        ("video", 12, (2, 4)),
        ("video", 16, (3, 4)),
        ("video", 20, (4, 4)),
        ("video", 32, (4, 4)),
        ("video", 64, (4, 4)),
    ],
)
def test_scan_concurrency_ladder(kind, cores, expected):
    assert integrity.scan_concurrency(kind, cores=cores) == expected


def test_scan_concurrency_never_exceeds_cores():
    for kind in ("audio", "video"):
        for cores in range(1, 65):
            workers, threads = integrity.scan_concurrency(
                kind, cores=cores
            )
            assert workers >= 1
            assert workers * max(threads, 1) <= cores


def test_scan_concurrency_reads_cpu_count(monkeypatch):
    monkeypatch.setattr(integrity.os, "cpu_count", lambda: 20)
    assert integrity.scan_concurrency("audio") == (5, 0)
    monkeypatch.setattr(integrity.os, "cpu_count", lambda: None)
    assert integrity.scan_concurrency("audio") == (1, 0)


def test_governor_steps_down_when_busy_and_up_when_idle():
    governor = integrity._ScanGovernor(4, high=8)
    assert governor.observe(0.60, now=10.0) == 4
    assert governor.observe(0.90, now=20.0) == 3
    assert governor.observe(0.10, now=30.0) == 4
    for step in range(6):
        governor.observe(0.10, now=40.0 + step * 10)
    assert governor.limit() == 8


def test_governor_holds_inside_the_band_and_respects_delay():
    governor = integrity._ScanGovernor(4, high=8)
    assert governor.observe(0.90, now=11.0) == 3
    assert governor.observe(0.90, now=11.5) == 3
    assert governor.observe(0.90, now=13.5) == 2
    floor_governor = integrity._ScanGovernor(1, high=1)
    assert floor_governor.observe(0.99, now=10.0) == 1


def test_machine_load_skips_the_first_window(monkeypatch):
    samples = iter([(5.0, 10.0), (9.0, 20.0), (12.0, 30.0)])
    monkeypatch.setattr(
        integrity, "_os_busy_seconds", lambda: next(samples)
    )
    load = integrity._MachineLoad(interval=1.0)
    assert load.sample(now=1.0) is None
    assert load.sample(now=2.0) == 0.3
    assert load.due(now=2.5) is False
    assert load.due(now=3.5) is True


def test_machine_load_returns_none_without_a_source(monkeypatch):
    monkeypatch.setattr(integrity, "_os_busy_seconds", lambda: None)
    load = integrity._MachineLoad(interval=1.0)
    assert load.sample(now=1.0) is None
    assert load.sample(now=2.0) is None


def test_run_scan_auto_starts_at_the_ladder_and_grows(
    tmp_path, monkeypatch
):
    files = _files(tmp_path, [f"f{i}.opus" for i in range(6)])
    root = tmp_path / "downloads"
    monkeypatch.setattr(
        integrity, "scan_concurrency", lambda kind, **kw: (1, 2)
    )
    monkeypatch.setattr(
        integrity, "_SCAN_MAX_WORKERS", {"audio": 3, "video": 1}
    )
    loads = [0.10] * 40

    class _FakeLoad:
        def __init__(self, *args, **kwargs):
            pass

        def due(self, now=None):
            return bool(loads)

        def sample(self, now=None):
            return loads.pop(0) if loads else None

    monkeypatch.setattr(integrity, "_MachineLoad", _FakeLoad)
    seen: list[int] = []

    def fake_check(path, bin_dir, **kwargs):
        seen.append(kwargs.get("decode_threads"))
        time.sleep(0.01)
        return []

    monkeypatch.setattr(integrity, "check_file", fake_check)
    report = run_scan(files, root, tmp_path / "bin", "audio")
    assert report.workers_start == 1
    assert report.workers_peak == 2
    assert report.decode_threads == 2
    assert set(seen) == {2}


def test_run_scan_explicit_workers_disables_the_governor(
    tmp_path, monkeypatch
):
    files = _files(tmp_path, ["a.opus", "b.opus"])
    root = tmp_path / "downloads"

    def _no_sampler(*args, **kwargs):
        raise AssertionError("governor must be off")

    monkeypatch.setattr(integrity, "_MachineLoad", _no_sampler)
    monkeypatch.setattr(
        integrity, "check_file", lambda path, bin_dir, **kw: []
    )
    report = run_scan(
        files, root, tmp_path / "bin", "audio", workers=2
    )
    assert report.workers_start == 2
    assert report.workers_peak == 2


def test_scan_log_summary_reports_concurrency(tmp_path):
    log_path = tmp_path / "logs" / integrity.SCAN_LOG_NAME
    log = ScanLog(log_path)
    log.open(
        kind="video",
        root=tmp_path,
        total=4,
        deep=True,
        ffprobe_version="v",
    )
    log.close(
        ScanReport(
            kind="video",
            root=tmp_path,
            total=4,
            checked=4,
            broken=[],
            referenced=0,
            interrupted=False,
            elapsed=2.0,
            workers_start=3,
            workers_peak=5,
            decode_threads=4,
        )
    )
    text = log_path.read_text(encoding="utf-8")
    assert "workers=3-5 threads=4" in text
