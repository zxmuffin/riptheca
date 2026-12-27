from __future__ import annotations

import hashlib
import io
import logging
import subprocess
import threading
import urllib.error
from pathlib import Path

import pytest
from rich.console import Console

import infra.updater as updater
from infra.updater import Updater, _version_tuple, ytdlp_url


class _StubConfig:
    """Minimal IConfig stand-in backed by a dict."""

    def __init__(self, **data):
        self.data = dict(data)
        self.saved: dict[str, object] = {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value
        self.saved[key] = value


class _FakeResponse:
    """Context-manager fake for ``urlopen`` responses."""

    def __init__(self, data: bytes, content_length: int | None = None):
        self._data = data
        self._pos = 0
        length = len(data) if content_length is None else content_length
        self.headers = {"Content-Length": str(length)}

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            chunk = self._data[self._pos :]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos : self._pos + size]
        self._pos += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _make_updater(tmp_path: Path, config=None, confirm=None) -> Updater:
    return Updater(
        bin_dir=str(tmp_path / "bin"),
        console=Console(file=io.StringIO()),
        confirm=confirm,
        config=config,
    )


def test_styled_updater_bar_column_fetch_uses_foreground_style(mocker):
    from rich.progress import BarColumn
    from rich.text import Text
    from infra.updater import _StyledUpdaterBarColumn
    from infra import themes

    captured = {}

    def fake_render(self, task):
        captured["style"] = self.style
        return Text("")

    mocker.patch.object(
        BarColumn, "render", side_effect=fake_render, autospec=True
    )
    col = _StyledUpdaterBarColumn(
        style=themes.PROGRESS_BAR_BG_ACTIVE_STYLE
    )
    col.render(mocker.Mock(total=None))  # fetch (indeterminate)
    bg = themes.PROGRESS_BAR_BG_FETCH_STYLE
    stripped = bg.replace("on ", "")
    assert captured["style"] == stripped
    assert not captured["style"].startswith("on ")
    # style restored after render
    assert col.style == themes.PROGRESS_BAR_BG_ACTIVE_STYLE


def _patch_binary_names(monkeypatch) -> None:
    monkeypatch.setattr(updater, "binary_name", lambda base: f"{base}.bin")


# -- _version_tuple -------------------------------------------------
def test_version_tuple_semantics():
    assert _version_tuple("2024.10.1") > _version_tuple("2024.9.30")


def test_version_tuple_empty():
    assert _version_tuple("") == ()


def test_version_tuple_non_numeric_fallback():
    # Non-numeric segments contribute leading digits, else 0.
    assert _version_tuple("nightly") == (0,)


def test_version_tuple_returns_ints_only():
    for raw in ("2026.10.26", "2026.10.26rc1", "stable", "", None):
        result = _version_tuple(raw)
        assert isinstance(result, tuple)
        assert all(isinstance(part, int) for part in result)


def test_version_tuple_rc_suffix():
    # "26rc1" -> leading digits "26", so no extra segment is added.
    assert _version_tuple("2026.10.26rc1") == (2026, 10, 26)


def test_version_tuple_compare_no_typeerror():
    newer = _version_tuple("2026.10.26")
    older = _version_tuple("2025.01.01")
    assert older <= newer
    assert _version_tuple("garbage") <= newer
    assert _version_tuple(None) <= newer


# -- ytdlp_url ------------------------------------------------------
@pytest.mark.parametrize(
    "platform,expected",
    [
        ("win32", "yt-dlp.exe"),
        ("darwin", "yt-dlp_macos"),
        ("linux", "yt-dlp_linux"),
    ],
)
def test_ytdlp_url_platform(monkeypatch, platform, expected):
    monkeypatch.setattr(updater.sys, "platform", platform)
    assert ytdlp_url().endswith(expected)


# -- _parse_sums ----------------------------------------------------
def test_parse_sums():
    text = "abc123  yt-dlp.exe\ndef456 *yt-dlp_linux\n"
    assert Updater._parse_sums(text) == {
        "yt-dlp.exe": "abc123",
        "yt-dlp_linux": "def456",
    }


# -- ensure_components ---------------------------------------------
def test_ensure_components_all_present(tmp_path, monkeypatch):
    _patch_binary_names(monkeypatch)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("yt-dlp.bin", "ffmpeg.bin", "ffprobe.bin", "node.bin"):
        (bin_dir / name).write_bytes(b"x")
    u = _make_updater(tmp_path)
    monkeypatch.setattr(
        u, "_ask", lambda prompt: pytest.fail("_ask should not be called")
    )
    assert u.ensure_components() is True


def test_ensure_components_missing_confirm_yes(tmp_path, monkeypatch):
    _patch_binary_names(monkeypatch)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("ffmpeg.bin", "ffprobe.bin", "node.bin"):
        (bin_dir / name).write_bytes(b"x")
    u = _make_updater(tmp_path, confirm=lambda prompt: True)
    downloads: list[str] = []
    monkeypatch.setattr(
        u,
        "_download_verified_ytdlp",
        lambda dest, label: downloads.append(label),
    )
    assert u.ensure_components() is True
    assert downloads == ["yt-dlp"]


def test_ensure_components_missing_confirm_no(tmp_path, monkeypatch):
    _patch_binary_names(monkeypatch)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("ffmpeg.bin", "ffprobe.bin", "node.bin"):
        (bin_dir / name).write_bytes(b"x")
    u = _make_updater(tmp_path, confirm=lambda prompt: False)
    downloads: list[str] = []
    monkeypatch.setattr(
        u,
        "_download_verified_ytdlp",
        lambda dest, label: downloads.append(label),
    )
    assert u.ensure_components() is False
    assert downloads == []


def test_ensure_components_removes_stale_staging(tmp_path, monkeypatch):
    _patch_binary_names(monkeypatch)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("yt-dlp.bin", "ffmpeg.bin", "ffprobe.bin", "node.bin"):
        (bin_dir / name).write_bytes(b"x")
    stale_tmp = bin_dir / ".ffmpeg.bin.123-deadbeef.tmp"
    stale_tmp.write_bytes(b"partial")
    stale_update = bin_dir / "yt-dlp.bin.update.bin"
    stale_update.write_bytes(b"partial")
    u = _make_updater(tmp_path)
    assert u.ensure_components() is True
    assert not stale_tmp.exists()
    assert not stale_update.exists()
    assert (bin_dir / "yt-dlp.bin").exists()


def test_ensure_components_installs_missing_in_parallel(
    tmp_path, monkeypatch
):
    _patch_binary_names(monkeypatch)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    u = _make_updater(tmp_path, confirm=lambda prompt: True)
    barrier = threading.Barrier(3, timeout=5)
    seen: list[tuple[str, str]] = []

    def _worker(component):
        def _run(*args, **kwargs):
            seen.append(
                (component, threading.current_thread().name)
            )
            barrier.wait()

        return _run

    monkeypatch.setattr(
        u, "_download_verified_ytdlp", _worker("yt-dlp")
    )
    monkeypatch.setattr(
        u, "_install_ffmpeg", _worker("ffmpeg+ffprobe")
    )
    monkeypatch.setattr(u, "_install_node", _worker("node.js"))

    assert u.ensure_components() is True

    names = {name for name, _ in seen}
    assert names == {"yt-dlp", "ffmpeg+ffprobe", "node.js"}
    assert len({thread for _, thread in seen}) == 3


# -- _download_file -------------------------------------------------
def test_download_file_atomic_success(tmp_path, monkeypatch):
    payload = b"hello-world"
    monkeypatch.setattr(
        updater, "urlopen", lambda req, timeout=None: _FakeResponse(payload)
    )
    replaced = []
    real_replace = updater.os.replace

    def _rec(src, dst):
        replaced.append((str(src), str(dst)))
        return real_replace(src, dst)

    monkeypatch.setattr(updater.os, "replace", _rec)
    u = _make_updater(tmp_path)
    dest = tmp_path / "data.bin"
    u._download_file("http://example/x", dest, label="data")
    assert dest.read_bytes() == payload
    assert not (tmp_path / "data.bin.tmp").exists()
    assert replaced


def test_download_file_incomplete(tmp_path, monkeypatch):
    monkeypatch.setattr(
        updater,
        "urlopen",
        lambda req, timeout=None: _FakeResponse(b"x" * 50, content_length=100),
    )
    u = _make_updater(tmp_path)
    dest = tmp_path / "data.bin"
    with pytest.raises(RuntimeError, match="Incomplete download"):
        u._download_file("http://example/x", dest, label="data")
    assert not (tmp_path / "data.bin.tmp").exists()
    assert not dest.exists()


def test_download_file_oserror_cleans_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(
        updater,
        "urlopen",
        lambda req, timeout=None: _FakeResponse(b"abc", content_length=3),
    )

    def _boom(src, dst):
        raise OSError("replace failed")

    monkeypatch.setattr(updater.os, "replace", _boom)
    u = _make_updater(tmp_path)
    dest = tmp_path / "data.bin"
    with pytest.raises(OSError, match="replace failed"):
        u._download_file("http://example/x", dest, label="data")
    assert not (tmp_path / "data.bin.tmp").exists()


# -- _verify_sha256 -------------------------------------------------
def test_verify_sha256_mismatch(tmp_path):
    path = tmp_path / "file.bin"
    path.write_bytes(b"data")
    with pytest.raises(RuntimeError, match="Checksum mismatch"):
        Updater._verify_sha256(path, "deadbeef", label="file")
    assert not path.exists()


def test_verify_sha256_match(tmp_path):
    path = tmp_path / "file.bin"
    path.write_bytes(b"data")
    expected = hashlib.sha256(b"data").hexdigest()
    Updater._verify_sha256(path, expected, label="file")
    assert path.exists()


# -- _validate_ytdlp ------------------------------------------------
def test_validate_ytdlp_returncode_zero(monkeypatch):
    monkeypatch.setattr(
        updater.subprocess,
        "run",
        lambda *a, **k: type("R", (), {"returncode": 0})(),
    )
    u = _make_updater(Path("."))
    assert u._validate_ytdlp(Path("yt-dlp")) is True


def test_validate_ytdlp_returncode_nonzero(monkeypatch):
    monkeypatch.setattr(
        updater.subprocess,
        "run",
        lambda *a, **k: type("R", (), {"returncode": 1})(),
    )
    u = _make_updater(Path("."))
    assert u._validate_ytdlp(Path("yt-dlp")) is False


def test_validate_ytdlp_exception(monkeypatch):
    def _raise(*a, **k):
        raise OSError("exec failed")

    monkeypatch.setattr(updater.subprocess, "run", _raise)
    u = _make_updater(Path("."))
    assert u._validate_ytdlp(Path("yt-dlp")) is False


def test_validate_ytdlp_uses_shared_base_args(monkeypatch):
    """B-21: canary must use ytdlp_cli.base_args, not a literal copy."""
    captured = {}

    def fake_run(args, **kwargs):
        captured["args"] = list(args)
        return type("R", (), {"returncode": 0})()

    monkeypatch.setattr(updater.subprocess, "run", fake_run)
    u = _make_updater(Path("."))
    assert u._validate_ytdlp(Path("yt-dlp")) is True

    args = captured["args"]
    assert args[0] == "yt-dlp"
    assert "--remote-components" in args
    assert args[args.index("--remote-components") + 1] == "ejs:npm"
    assert args[-1] == "--version"


# -- _version_of / _latest_ytdlp_tag --------------------------------
def test_version_of_warns_on_failure(monkeypatch, caplog):
    def _raise(*a, **k):
        raise subprocess.CalledProcessError(1, "yt-dlp")

    monkeypatch.setattr(updater.subprocess, "run", _raise)
    with caplog.at_level(logging.WARNING):
        result = Updater._version_of(Path("yt-dlp"))
    assert result == ""
    assert "yt-dlp --version failed" in caplog.text


def test_latest_ytdlp_tag_warns_on_network_error(monkeypatch, caplog):
    def _raise(*a, **k):
        raise OSError("no network")

    monkeypatch.setattr(updater, "urlopen", _raise)
    with caplog.at_level(logging.WARNING):
        result = Updater._latest_ytdlp_tag()
    assert result == ""
    assert "Failed to fetch yt-dlp latest tag" in caplog.text


# -- check_ytdlp_update --------------------------------------------
def test_check_ytdlp_update_recently_checked(tmp_path, monkeypatch):
    from datetime import datetime

    config = _StubConfig(
        ytdlp_check_for_updates=True,
        ytdlp_last_check=datetime.now().isoformat(),
        update_interval_hours=24,
    )

    def _fail(*a, **k):
        raise AssertionError("urlopen should not be called")

    monkeypatch.setattr(updater, "urlopen", _fail)
    u = _make_updater(tmp_path, config=config)
    assert u.check_ytdlp_update() is False


def test_check_ytdlp_update_disabled_in_config(tmp_path, monkeypatch):
    config = _StubConfig(ytdlp_check_for_updates=False)

    def _fail(*a, **k):
        raise AssertionError("urlopen should not be called")

    monkeypatch.setattr(updater, "urlopen", _fail)
    u = _make_updater(tmp_path, config=config)
    assert u.check_ytdlp_update() is False


def _prepare_update_case(tmp_path, monkeypatch, local_v, remote_v, confirm=None):
    _patch_binary_names(monkeypatch)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "yt-dlp.bin").write_bytes(b"old")
    config = _StubConfig(
        ytdlp_check_for_updates=True,
        ytdlp_last_check="",
        update_interval_hours=24,
    )
    monkeypatch.setattr(Updater, "_version_of", staticmethod(lambda exe: local_v))
    monkeypatch.setattr(
        Updater, "_latest_ytdlp_tag", staticmethod(lambda: remote_v)
    )
    u = _make_updater(tmp_path, config=config, confirm=confirm)
    saved: list[int] = []
    downloads: list[str] = []
    monkeypatch.setattr(u, "_save_last_check", lambda: saved.append(1))
    monkeypatch.setattr(
        u,
        "_download_verified_ytdlp",
        lambda dest, label: downloads.append(label),
    )
    return u, saved, downloads


def test_check_ytdlp_update_local_older_remote_newer(tmp_path, monkeypatch):
    u, saved, downloads = _prepare_update_case(
        tmp_path,
        monkeypatch,
        "2024.9.30",
        "2024.10.1",
        confirm=lambda p: False,
    )
    assert u.check_ytdlp_update() is False
    assert saved == [1]
    assert downloads == []


def test_check_ytdlp_update_semantic_version_ordering(tmp_path, monkeypatch):
    u, saved, downloads = _prepare_update_case(
        tmp_path,
        monkeypatch,
        "2024.10.1",
        "2024.9.30",
        confirm=lambda p: True,
    )
    monkeypatch.setattr(
        u, "_ask", lambda prompt: pytest.fail("_ask should not be called")
    )
    assert u.check_ytdlp_update() is False
    assert saved == [1]
    assert downloads == []


def test_check_ytdlp_update_remote_empty(tmp_path, monkeypatch):
    u, saved, downloads = _prepare_update_case(
        tmp_path,
        monkeypatch,
        "2024.10.1",
        "",
        confirm=lambda p: True,
    )
    monkeypatch.setattr(
        u, "_ask", lambda prompt: pytest.fail("_ask should not be called")
    )
    assert u.check_ytdlp_update() is False
    assert downloads == []


# -- _cached_version_of / version cache -----------------------------
def test_cached_version_of_hits_cache(tmp_path, monkeypatch):
    u = _make_updater(tmp_path)
    calls = []
    monkeypatch.setattr(
        Updater,
        "_version_of",
        staticmethod(lambda exe: calls.append(exe) or "2024.10.1"),
    )
    assert u._cached_version_of(Path("x")) == "2024.10.1"
    assert u._cached_version_of(Path("x")) == "2024.10.1"
    assert len(calls) == 1


def test_cached_version_of_miss_after_manual_invalidate(tmp_path, monkeypatch):
    u = _make_updater(tmp_path)
    calls = []
    monkeypatch.setattr(
        Updater,
        "_version_of",
        staticmethod(lambda exe: calls.append(exe) or "2024.10.1"),
    )
    u._cached_version_of(Path("x"))
    u._version_cache = None
    u._cached_version_of(Path("x"))
    assert len(calls) == 2


def test_check_ytdlp_update_invalidates_cache(tmp_path, monkeypatch):
    _patch_binary_names(monkeypatch)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "yt-dlp.bin").write_bytes(b"old")
    config = _StubConfig(
        ytdlp_check_for_updates=True,
        ytdlp_last_check="",
        update_interval_hours=24,
    )
    monkeypatch.setattr(
        Updater, "_version_of", staticmethod(lambda exe: "2024.10.1")
    )
    monkeypatch.setattr(
        Updater, "_latest_ytdlp_tag", staticmethod(lambda: "2025.01.01")
    )
    u = _make_updater(tmp_path, config=config, confirm=lambda prompt: True)
    u._version_cache = "2024.10.1"

    def _fake_download(dest, label):
        Path(dest).write_bytes(b"new")

    monkeypatch.setattr(u, "_download_verified_ytdlp", _fake_download)
    monkeypatch.setattr(u, "_validate_ytdlp", lambda exe: True)
    monkeypatch.setattr(u, "_save_last_check", lambda: None)

    assert u.check_ytdlp_update() is True
    assert u._version_cache is None


def test_check_ytdlp_update_screen_header_shows_app_version(
    tmp_path, monkeypatch
):
    from infra.version import APP_VERSION

    _patch_binary_names(monkeypatch)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "yt-dlp.bin").write_bytes(b"old")
    config = _StubConfig(
        ytdlp_check_for_updates=True,
        ytdlp_last_check="",
        update_interval_hours=24,
    )
    monkeypatch.setattr(
        Updater, "_version_of", staticmethod(lambda exe: "2024.10.1")
    )
    monkeypatch.setattr(
        Updater,
        "_latest_ytdlp_tag",
        staticmethod(lambda: "2025.01.01"),
    )
    opened: list[tuple[list[str], str]] = []

    class _FakeScreen:
        def __init__(self, console, labels, *, header):
            opened.append((list(labels), header))

        def set_phase(self, label, phase):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(updater, "SetupScreen", _FakeScreen)
    u = _make_updater(
        tmp_path, config=config, confirm=lambda prompt: True
    )
    monkeypatch.setattr(
        u, "_download_verified_ytdlp", lambda dest, label: None
    )
    monkeypatch.setattr(
        Updater, "_validate_ytdlp", staticmethod(lambda exe: True)
    )
    monkeypatch.setattr(
        Updater, "_atomic_replace", staticmethod(lambda src, dst: None)
    )
    monkeypatch.setattr(u, "_save_last_check", lambda: None)

    assert u.check_ytdlp_update() is True
    assert opened, "setup screen was not opened"
    labels, header = opened[0]
    assert labels == ["yt-dlp update"]
    assert header == (
        f"Riptheca v{APP_VERSION} | Preparing components…"
    )


# -- _download_verified_ytdlp (checksum-first) ----------------------
def test_download_verified_checksum_unavailable(tmp_path, monkeypatch):
    u = _make_updater(tmp_path)
    monkeypatch.setattr(
        u, "_fetch_expected_sha256_retry", lambda name: None
    )
    called = []
    monkeypatch.setattr(
        u,
        "_download_with_retry",
        lambda url, dest, label: called.append(label),
    )
    with pytest.raises(RuntimeError, match="Checksum list unavailable"):
        u._download_verified_ytdlp(
            tmp_path / "yt-dlp.bin", label="yt-dlp"
        )
    assert called == []


def test_download_verified_checksum_then_download(tmp_path, monkeypatch):
    u = _make_updater(tmp_path)
    monkeypatch.setattr(
        u, "_fetch_expected_sha256_retry", lambda name: "abc123"
    )
    download_calls = []
    monkeypatch.setattr(
        u,
        "_download_with_retry",
        lambda url, dest, label: download_calls.append(label),
    )
    verify_calls = []
    monkeypatch.setattr(
        u,
        "_verify_sha256",
        lambda path, expected, label="file": verify_calls.append(
            (str(path), expected, label)
        ),
    )
    dest = tmp_path / "yt-dlp.bin"
    u._download_verified_ytdlp(dest, label="yt-dlp")
    assert download_calls == ["yt-dlp"]
    assert verify_calls == [(str(dest), "abc123", "yt-dlp")]


# -- _atomic_replace -------------------------------------------------
def test_atomic_replace_retries_permission_error(tmp_path, mocker):
    u = _make_updater(tmp_path)
    replace = mocker.patch(
        "infra.atomic.os.replace",
        side_effect=[PermissionError, PermissionError, None],
    )
    u._atomic_replace(Path("a"), Path("b"), sleep=lambda _: None)
    assert replace.call_count == 3


def test_atomic_replace_raises_after_attempts(tmp_path, mocker):
    u = _make_updater(tmp_path)
    replace = mocker.patch(
        "infra.atomic.os.replace",
        side_effect=PermissionError,
    )
    with pytest.raises(PermissionError):
        u._atomic_replace(Path("a"), Path("b"), sleep=lambda _: None)
    assert replace.call_count == 4


# -- _download_with_retry -------------------------------------------
def test_download_with_retry_retries_transient(tmp_path, monkeypatch, mocker):
    mocker.patch("infra.retry.time.sleep")
    u = _make_updater(tmp_path, config=_StubConfig())
    calls = []

    def _flaky(url, dest, label):
        calls.append(1)
        if len(calls) < 2:
            raise urllib.error.HTTPError("u", 504, "msg", None, None)

    monkeypatch.setattr(u, "_download_file", _flaky)
    u._download_with_retry("http://x/y", tmp_path / "d.bin", "d")
    assert len(calls) == 2


def test_download_with_retry_no_retry_on_404(tmp_path, monkeypatch):
    u = _make_updater(tmp_path, config=_StubConfig())
    calls = []

    def _always_404(url, dest, label):
        calls.append(1)
        raise urllib.error.HTTPError("u", 404, "msg", None, None)

    monkeypatch.setattr(u, "_download_file", _always_404)
    with pytest.raises(urllib.error.HTTPError):
        u._download_with_retry("http://x/y", tmp_path / "d.bin", "d")
    assert len(calls) == 1


# -- progress columns: panel bg ---------------------------------
def test_updater_progress_column_active_has_bg():
    from rich.progress import Progress

    from infra import themes
    from infra.updater import _StyledUpdaterProgressColumn

    progress = Progress()
    column = _StyledUpdaterProgressColumn()
    task_id = progress.add_task("x", total=100)
    progress.update(task_id, completed=50)
    task = progress.tasks[task_id]
    assert task.finished is False
    styles = [str(span.style) for span in column.render(task).spans]
    assert any(themes.PROGRESS_VALUE_ACTIVE_STYLE in s for s in styles)
    assert any(themes.PANEL_BG_STYLE in s for s in styles)


def test_updater_progress_column_finished_has_bg():
    from rich.progress import Progress

    from infra import themes
    from infra.updater import _StyledUpdaterProgressColumn

    progress = Progress()
    column = _StyledUpdaterProgressColumn()
    task_id = progress.add_task("x", total=100)
    progress.update(task_id, completed=100)
    task = progress.tasks[task_id]
    assert task.finished is True
    styles = [str(span.style) for span in column.render(task).spans]
    assert any(themes.PROGRESS_VALUE_FINISHED_STYLE in s for s in styles)
    assert any(themes.PANEL_BG_STYLE in s for s in styles)


def test_updater_time_column_has_bg():
    from rich.progress import Progress

    from infra import themes
    from infra.updater import _UpdaterTimeColumn

    clock = [0.0]
    progress = Progress(get_time=lambda: clock[0])
    column = _UpdaterTimeColumn()
    task_id = progress.add_task("x", total=100)
    clock[0] = 5.0
    progress.update(task_id, completed=10)
    task = progress.tasks[task_id]
    styles = [str(span.style) for span in column.render(task).spans]
    assert any(themes.TIME_ACTIVE_STYLE in s for s in styles)
    assert any(themes.PANEL_BG_STYLE in s for s in styles)


def test_download_file_reports_progress_to_screen(tmp_path, monkeypatch):
    from infra.setup_screen import SetupScreen

    console = Console(file=io.StringIO(), width=80, height=24)
    u = Updater(bin_dir=str(tmp_path / "bin"), console=console)
    screen = SetupScreen(console, ["data"], header="H")
    calls: list = []
    monkeypatch.setattr(
        screen,
        "set_total",
        lambda label, total: calls.append(("total", label, total)),
    )
    monkeypatch.setattr(
        screen,
        "advance",
        lambda label, amount: calls.append(("advance", label, amount)),
    )
    monkeypatch.setattr(
        screen,
        "set_phase",
        lambda label, phase: calls.append(("phase", label, phase)),
    )
    u._screen = screen
    monkeypatch.setattr(
        updater,
        "urlopen",
        lambda req, timeout=None: _FakeResponse(b"payload"),
    )

    dest = tmp_path / "data.bin"
    u._download_file("http://example/x", dest, label="data")

    assert dest.read_bytes() == b"payload"
    assert calls == [
        ("total", "data", len(b"payload")),
        ("advance", "data", len(b"payload")),
        ("phase", "data", "installing"),
    ]


# -- ffmpeg fallback chain -----------------------------------------
def _ffmpeg_zip_bytes(names: list[str]) -> bytes:
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name in names:
            zf.writestr(name, b"MZ")
    return buf.getvalue()


def _two_sources():
    return [
        ("primary", lambda: "http://primary"),
        ("mirror", lambda: "http://mirror"),
    ]


def test_install_ffmpeg_falls_back_to_next_source(
    tmp_path, monkeypatch
):
    _patch_binary_names(monkeypatch)
    u = _make_updater(tmp_path)
    u.bin_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(updater.sys, "platform", "win32")
    payload = _ffmpeg_zip_bytes(
        ["ffmpeg-9.1/bin/ffmpeg.bin", "ffmpeg-9.1/bin/ffprobe.bin"]
    )
    calls: list[str] = []

    def _flaky(url, dest, label):
        calls.append(url)
        if url == "http://primary":
            raise urllib.error.HTTPError("u", 503, "down", None, None)
        Path(dest).write_bytes(payload)

    monkeypatch.setattr(u, "_download_with_retry", _flaky)
    monkeypatch.setattr(u, "_ffmpeg_sources", _two_sources)
    monkeypatch.setattr(u, "_validate_ffmpeg_binary", lambda exe: True)
    u._install_ffmpeg()
    assert calls == ["http://primary", "http://mirror"]
    assert (u.bin_dir / "ffmpeg.bin").exists()
    assert (u.bin_dir / "ffprobe.bin").exists()
    assert not (u.bin_dir / "_ffmpeg.zip").exists()


def test_install_ffmpeg_reports_all_sources_failed(
    tmp_path, monkeypatch
):
    _patch_binary_names(monkeypatch)
    u = _make_updater(tmp_path)
    u.bin_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(updater.sys, "platform", "win32")

    def _boom(url, dest, label):
        raise urllib.error.HTTPError("u", 503, "down", None, None)

    monkeypatch.setattr(u, "_download_with_retry", _boom)
    monkeypatch.setattr(u, "_ffmpeg_sources", _two_sources)
    with pytest.raises(RuntimeError, match="all sources failed") as exc:
        u._install_ffmpeg()
    assert "primary" in str(exc.value)
    assert "mirror" in str(exc.value)


def test_extract_ffmpeg_zip_requires_both_binaries(
    tmp_path, monkeypatch
):
    _patch_binary_names(monkeypatch)
    u = _make_updater(tmp_path)
    u.bin_dir.mkdir(parents=True, exist_ok=True)
    zip_path = u.bin_dir / "_bad.zip"
    zip_path.write_bytes(
        _ffmpeg_zip_bytes(["ffmpeg-9.1/bin/ffmpeg.bin"])
    )
    with pytest.raises(RuntimeError, match="missing"):
        u._extract_ffmpeg_zip(zip_path)
    assert not (u.bin_dir / "ffmpeg.bin").exists()
    assert not list(u.bin_dir.glob("*.tmp"))


def test_resolve_gyand_ffmpeg_url_picks_essentials_asset(monkeypatch):
    import json

    payload = {
        "tag_name": "9.1",
        "assets": [
            {
                "name": "ffmpeg-9.1-essentials_build.7z",
                "browser_download_url": "http://7z",
            },
            {
                "name": "ffmpeg-9.1-essentials_build.zip",
                "browser_download_url": "http://zip",
            },
        ],
    }
    monkeypatch.setattr(
        updater,
        "urlopen",
        lambda req, timeout=None: _FakeResponse(
            json.dumps(payload).encode()
        ),
    )
    assert Updater._resolve_gyand_ffmpeg_url() == "http://zip"


def test_ensure_components_failure_prints_manual_hint(
    tmp_path, monkeypatch
):
    _patch_binary_names(monkeypatch)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    console = Console(file=io.StringIO(), width=200)
    u = Updater(
        bin_dir=str(bin_dir),
        console=console,
        confirm=lambda prompt: True,
    )

    def _fail(*args, **kwargs):
        raise RuntimeError("all sources failed (gyan.dev: 503)")

    monkeypatch.setattr(u, "_install_component", _fail)
    assert u.ensure_components() is False
    out = console.file.getvalue()
    assert "Failed to download ffmpeg+ffprobe" in out
    assert "Place ffmpeg.bin, ffprobe.bin into" in out
    assert "manually" in out
    assert "ffmpeg+ffprobe" in u.last_failure_message


# -- B4: component install hardening --------------------------------
def test_cleanup_stale_staging_removes_tmp_exe(tmp_path):
    u = _make_updater(tmp_path)
    u.bin_dir.mkdir(parents=True, exist_ok=True)
    stale = u.bin_dir / ".node.exe.deadbeef.tmp.exe"
    stale.write_bytes(b"x")
    u._cleanup_stale_staging()
    assert not stale.exists()


def test_validate_node_returncode(monkeypatch):
    monkeypatch.setattr(
        updater.subprocess,
        "run",
        lambda *a, **k: type("R", (), {"returncode": 0})(),
    )
    assert Updater._validate_node(Path("node.exe")) is True
    monkeypatch.setattr(
        updater.subprocess,
        "run",
        lambda *a, **k: type("R", (), {"returncode": 1})(),
    )
    assert Updater._validate_node(Path("node.exe")) is False


def test_validate_ffmpeg_binary_exception(monkeypatch):
    def _raise(*a, **k):
        raise OSError("exec failed")

    monkeypatch.setattr(updater.subprocess, "run", _raise)
    assert Updater._validate_ffmpeg_binary(Path("ffmpeg.exe")) is False


def test_install_node_verifies_checksum_and_replaces_atomically(
    tmp_path, monkeypatch
):
    _patch_binary_names(monkeypatch)
    u = _make_updater(tmp_path)
    u.bin_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(updater.sys, "platform", "win32")
    payload = _ffmpeg_zip_bytes(["node-v22.11.0-win-x64/node.exe"])
    expected = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(
        updater,
        "urlopen",
        lambda req, timeout=None: _FakeResponse(
            b'[{"version": "v22.11.0", "lts": "Jod"}]'
        ),
    )
    monkeypatch.setattr(
        u, "_fetch_node_sums_retry", lambda lts, asset: expected
    )
    monkeypatch.setattr(
        u,
        "_download_with_retry",
        lambda url, dest, label: Path(dest).write_bytes(payload),
    )
    monkeypatch.setattr(u, "_validate_node", lambda exe: True)
    replaced = []
    real_replace = updater.os.replace

    def _rec(src, dst):
        replaced.append((str(src), str(dst)))
        return real_replace(src, dst)

    monkeypatch.setattr(updater.os, "replace", _rec)
    u._install_node()
    assert (u.bin_dir / "node.bin").read_bytes() == b"MZ"
    assert replaced and replaced[-1][1].endswith("node.bin")
    assert not list(u.bin_dir.glob(".*.tmp.exe"))


def test_install_node_rejects_checksum_mismatch(tmp_path, monkeypatch):
    _patch_binary_names(monkeypatch)
    u = _make_updater(tmp_path)
    u.bin_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(updater.sys, "platform", "win32")
    payload = _ffmpeg_zip_bytes(["node-v22.11.0-win-x64/node.exe"])
    monkeypatch.setattr(
        updater,
        "urlopen",
        lambda req, timeout=None: _FakeResponse(
            b'[{"version": "v22.11.0", "lts": "Jod"}]'
        ),
    )
    monkeypatch.setattr(
        u, "_fetch_node_sums_retry", lambda lts, asset: "0" * 64
    )
    monkeypatch.setattr(
        u,
        "_download_with_retry",
        lambda url, dest, label: Path(dest).write_bytes(payload),
    )
    with pytest.raises(RuntimeError, match="Checksum mismatch"):
        u._install_node()
    assert not (u.bin_dir / "node.bin").exists()


def test_install_node_rejects_invalid_binary(tmp_path, monkeypatch):
    _patch_binary_names(monkeypatch)
    u = _make_updater(tmp_path)
    u.bin_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(updater.sys, "platform", "win32")
    payload = _ffmpeg_zip_bytes(["node-v22.11.0-win-x64/node.exe"])
    expected = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(
        updater,
        "urlopen",
        lambda req, timeout=None: _FakeResponse(
            b'[{"version": "v22.11.0", "lts": "Jod"}]'
        ),
    )
    monkeypatch.setattr(
        u, "_fetch_node_sums_retry", lambda lts, asset: expected
    )
    monkeypatch.setattr(
        u,
        "_download_with_retry",
        lambda url, dest, label: Path(dest).write_bytes(payload),
    )
    monkeypatch.setattr(u, "_validate_node", lambda exe: False)
    with pytest.raises(RuntimeError, match="failed validation"):
        u._install_node()
    assert not (u.bin_dir / "node.bin").exists()
    assert not list(u.bin_dir.glob(".*.tmp.exe"))


def test_extract_ffmpeg_zip_rejects_invalid_binary(tmp_path, monkeypatch):
    _patch_binary_names(monkeypatch)
    u = _make_updater(tmp_path)
    u.bin_dir.mkdir(parents=True, exist_ok=True)
    zip_path = u.bin_dir / "_bad.zip"
    zip_path.write_bytes(
        _ffmpeg_zip_bytes(
            ["ffmpeg-9.1/bin/ffmpeg.bin", "ffmpeg-9.1/bin/ffprobe.bin"]
        )
    )
    monkeypatch.setattr(u, "_validate_ffmpeg_binary", lambda exe: False)
    with pytest.raises(RuntimeError, match="failed validation"):
        u._extract_ffmpeg_zip(zip_path)
    assert not (u.bin_dir / "ffmpeg.bin").exists()
    assert not list(u.bin_dir.glob(".*.tmp.exe"))
