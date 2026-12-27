"""Tests for infra.integrity: media walk, L0-L3 checks and the reference index."""

from __future__ import annotations

import json
import time
from pathlib import Path

from infra import integrity
from infra.binaries import binary_name


class _Result:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = ""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _bin_dir(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / binary_name("ffprobe")).write_text("", encoding="utf-8")
    (bin_dir / binary_name("ffmpeg")).write_text("", encoding="utf-8")
    return bin_dir


def _media(tmp_path: Path, name: str, size: int = 16) -> Path:
    path = tmp_path / "downloads" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def _install_run(monkeypatch, handler):
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return handler(cmd)

    monkeypatch.setattr(integrity.subprocess, "run", fake_run)
    return calls


def _probe_json(duration: str = "10.0", codec_type: str = "audio") -> str:
    return json.dumps(
        {
            "streams": [{"codec_type": codec_type}],
            "format": {"duration": duration},
        }
    )


def test_iter_media_files_filters_by_kind(tmp_path):
    _media(tmp_path, "a.opus")
    _media(tmp_path, "b.mp3")
    _media(tmp_path, "c.webm")
    _media(tmp_path, "d.opus.part")
    _media(tmp_path, ".hidden.opus")
    root = tmp_path / "downloads"
    audio = integrity.iter_media_files(root, "audio")
    video = integrity.iter_media_files(root, "video")
    assert [p.name for p in audio] == ["a.opus", "b.mp3"]
    assert [p.name for p in video] == ["c.webm"]


def test_iter_media_files_prunes_hidden_directories(tmp_path):
    _media(tmp_path, "Artist/Album/01.opus")
    _media(tmp_path, ".cache/02.opus")
    _media(tmp_path, ".hidden/03.opus")
    root = tmp_path / "downloads"
    audio = integrity.iter_media_files(root, "audio")
    assert [p.relative_to(root).as_posix() for p in audio] == [
        "Artist/Album/01.opus"
    ]


def test_relative_key_is_posix(tmp_path):
    path = _media(tmp_path, "Artist/Album/01.opus")
    root = tmp_path / "downloads"
    assert integrity.relative_key(root, path) == "Artist/Album/01.opus"


def test_missing_binaries_reports_absent_files(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    assert integrity.missing_binaries(bin_dir) == [binary_name("ffprobe")]
    assert integrity.missing_binaries(bin_dir, deep=True) == [
        binary_name("ffprobe"),
        binary_name("ffmpeg"),
    ]


def test_check_file_l0_empty_file(tmp_path):
    path = _media(tmp_path, "empty.opus", size=0)
    problems = integrity.check_file(path, _bin_dir(tmp_path), kind="audio")
    assert [(p.level, p.reason) for p in problems] == [("L0", "empty file")]


def test_check_file_healthy_audio(tmp_path, monkeypatch):
    path = _media(tmp_path, "ok.opus")
    _install_run(monkeypatch, lambda cmd: _Result(stdout=_probe_json()))
    problems = integrity.check_file(
        path,
        _bin_dir(tmp_path),
        kind="audio",
        expected={"duration": 10.2},
    )
    assert problems == []


def test_check_file_probe_failure_is_l1(tmp_path, monkeypatch):
    path = _media(tmp_path, "bad.opus")
    _install_run(
        monkeypatch,
        lambda cmd: _Result(
            returncode=1,
            stderr="Invalid data found when processing input\n",
        ),
    )
    problems = integrity.check_file(
        path, _bin_dir(tmp_path), kind="audio"
    )
    assert problems == [
        integrity.IntegrityProblem(
            "L1", "ffprobe: Invalid data found when processing input"
        )
    ]


def test_check_file_missing_stream_is_l1(tmp_path, monkeypatch):
    path = _media(tmp_path, "video-in-audio.opus")
    _install_run(
        monkeypatch,
        lambda cmd: _Result(stdout=_probe_json(codec_type="video")),
    )
    problems = integrity.check_file(
        path, _bin_dir(tmp_path), kind="audio"
    )
    assert problems == [integrity.IntegrityProblem("L1", "no audio stream")]


def test_check_file_l3_duration_mismatch(tmp_path, monkeypatch):
    path = _media(tmp_path, "cut.opus")
    _install_run(
        monkeypatch,
        lambda cmd: _Result(stdout=_probe_json(duration="10.0")),
    )
    problems = integrity.check_file(
        path,
        _bin_dir(tmp_path),
        kind="audio",
        expected={"duration": 20.0},
    )
    assert problems == [
        integrity.IntegrityProblem(
            "L3", "duration 10.0s, expected 20.0s"
        )
    ]


def test_check_file_deep_decode_error_is_l2(tmp_path, monkeypatch):
    path = _media(tmp_path, "damaged.opus")
    results = iter(
        [
            _Result(stdout=_probe_json()),
            _Result(stderr="Error opening input\n"),
        ]
    )
    _install_run(monkeypatch, lambda cmd: next(results))
    problems = integrity.check_file(
        path, _bin_dir(tmp_path), kind="audio", deep=True
    )
    assert problems == [
        integrity.IntegrityProblem("L2", "decode error: Error opening input")
    ]


def test_check_file_deep_ignores_null_muxer_timestamps(tmp_path, monkeypatch):
    path = _media(tmp_path, "clean.opus")
    stderr = (
        "[null @ 0x55d0c2a5e6c0] Application provided invalid, non "
        "monotonically increasing dts to muxer in stream 0: 1000 >= 1000\n"
    ) * 3
    results = iter(
        [
            _Result(stdout=_probe_json()),
            _Result(
                stdout="out_time_us=10000000\nprogress=end\n",
                stderr=stderr,
            ),
        ]
    )
    _install_run(monkeypatch, lambda cmd: next(results))
    problems = integrity.check_file(
        path, _bin_dir(tmp_path), kind="audio", deep=True
    )
    assert problems == []


def test_check_file_deep_null_muxer_noise_keeps_real_error(
    tmp_path, monkeypatch
):
    path = _media(tmp_path, "damaged.opus")
    stderr = (
        "[null @ 0x55d0c2a5e6c0] Application provided invalid, non "
        "monotonically increasing dts to muxer in stream 0: 1000 >= 1000\n"
        "Error while decoding stream #0:0: Invalid data found\n"
    )
    results = iter(
        [
            _Result(stdout=_probe_json()),
            _Result(stdout="out_time_us=1000000\n", stderr=stderr),
        ]
    )
    _install_run(monkeypatch, lambda cmd: next(results))
    problems = integrity.check_file(
        path, _bin_dir(tmp_path), kind="audio", deep=True
    )
    assert problems == [
        integrity.IntegrityProblem(
            "L2",
            "decode error: Error while decoding stream #0:0: Invalid data found",
        )
    ]


def test_check_file_deep_nonzero_exit_with_null_noise_is_l2(
    tmp_path, monkeypatch
):
    path = _media(tmp_path, "cut.opus")
    results = iter(
        [
            _Result(stdout=_probe_json()),
            _Result(
                returncode=1,
                stderr=(
                    "[null @ 0x55d0c2a5e6c0] Application provided "
                    "invalid, non monotonically increasing dts to "
                    "muxer in stream 0: 1000 >= 1000\n"
                ),
            ),
        ]
    )
    _install_run(monkeypatch, lambda cmd: next(results))
    problems = integrity.check_file(
        path, _bin_dir(tmp_path), kind="audio", deep=True
    )
    assert problems == [
        integrity.IntegrityProblem("L2", "decode error: exit 1")
    ]


def test_check_file_video_decoded_vs_declared(tmp_path, monkeypatch):
    path = _media(tmp_path, "truncated.mkv")
    results = iter(
        [
            _Result(
                stdout=_probe_json(
                    duration="120.0", codec_type="video"
                )
            ),
            _Result(stdout="out_time_us=60000000\nprogress=end\n"),
        ]
    )
    _install_run(monkeypatch, lambda cmd: next(results))
    problems = integrity.check_file(
        path, _bin_dir(tmp_path), kind="video", deep=True
    )
    assert problems == [
        integrity.IntegrityProblem(
            "L3", "decoded 60.0s, declared 120.0s"
        )
    ]


def test_index_records_and_reloads(tmp_path):
    index_path = tmp_path / "integrity_index.json"
    index = integrity.IntegrityIndex(index_path, flush_delay=10.0)
    index.record("Artist/Album/01.opus", duration=245.0, size=4200)
    index.flush()
    reloaded = integrity.IntegrityIndex(index_path, flush_delay=10.0)
    assert reloaded.get("Artist/Album/01.opus") == {
        "size": 4200,
        "duration": 245.0,
    }


def test_index_corrupt_file_starts_empty(tmp_path):
    index_path = tmp_path / "integrity_index.json"
    index_path.write_text("{not json", encoding="utf-8")
    index = integrity.IntegrityIndex(index_path, flush_delay=10.0)
    assert index.get("anything") is None


def test_index_debounced_flush_writes_file(tmp_path):
    index_path = tmp_path / "integrity_index.json"
    index = integrity.IntegrityIndex(index_path, flush_delay=0.01)
    index.record("a.opus", duration=12.0, size=10)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not index_path.exists():
        time.sleep(0.01)
    assert index_path.exists()
    data = json.loads(index_path.read_text(encoding="utf-8"))
    assert data["a.opus"]["duration"] == 12.0


def test_index_refresh_merges_records_from_disk(tmp_path):
    index_path = tmp_path / "integrity_index.json"
    stale = integrity.IntegrityIndex(index_path, flush_delay=10.0)
    writer = integrity.IntegrityIndex(
        index_path, flush_delay=10.0
    )
    writer.record("A/x.opus", duration=10.0, size=1)
    writer.flush()
    assert stale.get("A/x.opus") is None
    stale.refresh()
    assert stale.get("A/x.opus") == {"size": 1, "duration": 10.0}


def test_index_refresh_keeps_memory_records_and_survives_corrupt(
    tmp_path,
):
    index_path = tmp_path / "integrity_index.json"
    index = integrity.IntegrityIndex(index_path, flush_delay=10.0)
    index.record("B/y.opus", duration=5.0, size=2)
    index_path.write_text("{not json", encoding="utf-8")
    index.refresh()
    assert index.get("B/y.opus") == {"size": 2, "duration": 5.0}
    index.flush()


def test_index_rename_moves_record(tmp_path):
    index_path = tmp_path / "integrity_index.json"
    index = integrity.IntegrityIndex(index_path, flush_delay=10.0)
    index.record("a/old.opus", duration=12.0, size=10)
    index.flush()
    assert index.rename("a/old.opus", "a/new.opus") is True
    assert index.get("a/old.opus") is None
    assert index.get("a/new.opus") == {"size": 10, "duration": 12.0}
    index.flush()
    data = json.loads(index_path.read_text(encoding="utf-8"))
    assert "a/old.opus" not in data
    assert data["a/new.opus"]["duration"] == 12.0


def test_index_rename_missing_key_is_noop(tmp_path):
    index_path = tmp_path / "integrity_index.json"
    index = integrity.IntegrityIndex(index_path, flush_delay=10.0)
    assert index.rename("a/none.opus", "a/other.opus") is False
    assert index.rename("a/same.opus", "a/same.opus") is False


def test_index_rename_sees_record_from_another_instance(tmp_path):
    index_path = tmp_path / "integrity_index.json"
    stale = integrity.IntegrityIndex(index_path, flush_delay=10.0)
    writer = integrity.IntegrityIndex(index_path, flush_delay=10.0)
    writer.record("a/old.opus", duration=9.0, size=5)
    writer.flush()
    assert stale.rename("a/old.opus", "a/new.opus") is True
    stale.flush()
    data = json.loads(index_path.read_text(encoding="utf-8"))
    assert "a/old.opus" not in data
    assert data["a/new.opus"] == {"size": 5, "duration": 9.0}


def test_index_flush_keeps_record_written_by_another_instance(tmp_path):
    index_path = tmp_path / "integrity_index.json"
    first = integrity.IntegrityIndex(index_path, flush_delay=10.0)
    second = integrity.IntegrityIndex(index_path, flush_delay=10.0)
    second.record("b/one.opus", duration=1.0, size=1)
    second.flush()
    first.record("b/two.opus", duration=2.0, size=2)
    first.flush()
    data = json.loads(index_path.read_text(encoding="utf-8"))
    assert set(data) == {"b/one.opus", "b/two.opus"}


def test_index_prune_missing_removes_deleted_records(tmp_path):
    index_path = tmp_path / "integrity_index.json"
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / "a.opus").write_bytes(b"x")
    index = integrity.IntegrityIndex(
        index_path, flush_delay=10.0
    )
    index.record("a.opus", duration=10.0, size=1)
    index.record("gone.opus", duration=20.0, size=2)
    index.flush()

    removed = index.prune_missing(downloads)
    index.flush()

    assert removed == 1
    assert index.get("a.opus") == {"size": 1, "duration": 10.0}
    assert index.get("gone.opus") is None
    data = json.loads(index_path.read_text(encoding="utf-8"))
    assert set(data) == {"a.opus"}


def test_index_prune_missing_skips_absent_root(tmp_path):
    index_path = tmp_path / "integrity_index.json"
    index = integrity.IntegrityIndex(
        index_path, flush_delay=10.0
    )
    index.record("a.opus", duration=10.0, size=1)
    index.flush()

    assert index.prune_missing(tmp_path / "missing") == 0
    assert index.get("a.opus") is not None


def test_decode_file_passes_threads_before_the_input(tmp_path, monkeypatch):
    path = _media(tmp_path, "clip.mkv")
    bin_dir = _bin_dir(tmp_path)
    calls = _install_run(monkeypatch, lambda cmd: _Result())
    integrity._decode_file(path, bin_dir, 4)
    cut = calls[-1].index("-i")
    assert calls[-1][cut - 2 : cut] == ["-threads", "4"]
    assert integrity._decode_file(path, bin_dir) == (None, None)
    assert "-threads" not in calls[-1]


def test_run_media_tool_uses_utf8_env(mocker, tmp_path):
    run = mocker.patch("infra.integrity.subprocess.run")
    run.return_value.returncode = 0
    run.return_value.stdout = ""
    run.return_value.stderr = ""
    integrity._run_media_tool(["ffprobe"], tmp_path, 1.0)
    env = run.call_args.kwargs["env"]
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["PYTHONUTF8"] == "1"
