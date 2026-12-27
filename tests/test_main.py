"""Tests for the Riptheca entry point (main.py)."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from unittest import mock

import pytest

import main as main_module
from main import (
    APP_NAME,
    _EXTENDED_FLAGS,
    _INSERT_MODE,
    _QUICK_EDIT_MODE,
    _VT_PROCESSING,
    _console_mode_flags,
    _install_signal_handlers,
    _setup_console,
    check_single_instance,
    confirm_cli,
    open_download_folder,
    prepare_download_folder,
    show_error_message,
)


# ---------------------------------------------------------- console flags
def test_console_mode_flags_clear_quick_edit():
    result = _console_mode_flags(0x0000, allow_quick_edit=False)
    assert result & _QUICK_EDIT_MODE == 0
    assert result & _INSERT_MODE == 0
    assert result & _EXTENDED_FLAGS == _EXTENDED_FLAGS


def test_console_mode_flags_keep_quick_edit():
    result = _console_mode_flags(0x0060, allow_quick_edit=True)
    assert result & _QUICK_EDIT_MODE == _QUICK_EDIT_MODE
    assert result & _INSERT_MODE == _INSERT_MODE
    assert result & _EXTENDED_FLAGS == _EXTENDED_FLAGS


def test_console_mode_flags_strip_bits():
    result = _console_mode_flags(0x0060, allow_quick_edit=False)
    assert result & _QUICK_EDIT_MODE == 0
    assert result & _INSERT_MODE == 0
    assert result & _EXTENDED_FLAGS == _EXTENDED_FLAGS


# --------------------------------------------------------- setup console
def test_setup_console_non_windows_is_noop(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    _setup_console(False)  # must not raise


def test_setup_console_win32_sets_modes(monkeypatch):
    fake_kernel32 = mock.MagicMock()
    fake_kernel32.GetConsoleMode.return_value = 1
    fake_windll = mock.MagicMock()
    fake_windll.kernel32 = fake_kernel32
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        main_module.ctypes, "windll", fake_windll, raising=False
    )
    _setup_console(False)
    assert fake_kernel32.SetConsoleMode.call_count == 2
    stdout_mode = fake_kernel32.SetConsoleMode.call_args_list[1][0][1]
    assert stdout_mode & _VT_PROCESSING


def test_setup_console_swallows_errors(monkeypatch):
    class _Boom:
        @property
        def kernel32(self):
            raise AttributeError("boom")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        main_module.ctypes, "windll", _Boom(), raising=False
    )
    _setup_console(False)  # must not raise


# -------------------------------------------------------- single instance
def test_check_single_instance_delegates(monkeypatch):
    acquire = mock.Mock(return_value=False)
    monkeypatch.setattr(
        main_module.single_instance, "acquire", acquire
    )

    assert check_single_instance() is False

    acquire.assert_called_once_with()


# ----------------------------------------------------------- error dialog
def test_show_error_message_win32(monkeypatch):
    fake_windll = mock.MagicMock()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        main_module.ctypes, "windll", fake_windll, raising=False
    )
    show_error_message("boom", "Title")
    fake_windll.user32.MessageBoxW.assert_called_once_with(
        0, "boom", "Title", 16
    )


def test_show_error_message_non_windows(monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "linux")
    show_error_message("boom")
    captured = capsys.readouterr()
    assert "[ERROR] boom" in captured.err


# ------------------------------------------------------------ confirm cli
def test_confirm_cli_win32_yes(monkeypatch):
    fake_windll = mock.MagicMock()
    fake_windll.user32.MessageBoxW.return_value = 6
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        main_module.ctypes, "windll", fake_windll, raising=False
    )
    assert confirm_cli("ok?") is True
    fake_windll.user32.MessageBoxW.assert_called_once_with(
        0, "ok?", APP_NAME, 36
    )


def test_confirm_cli_win32_no(monkeypatch):
    fake_windll = mock.MagicMock()
    fake_windll.user32.MessageBoxW.return_value = 7
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        main_module.ctypes, "windll", fake_windll, raising=False
    )
    assert confirm_cli("ok?") is False


@pytest.mark.parametrize(
    "answer,expected",
    [
        ("y", True),
        ("yes", True),
        ("YES", True),
        ("ja", False),
        ("oui", False),
        ("n", False),
        ("", False),
    ],
)
def test_confirm_cli_non_windows(monkeypatch, answer, expected):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("builtins.input", lambda prompt="": answer)
    assert confirm_cli("ok?") is expected


def test_confirm_cli_non_windows_eof(monkeypatch):
    def _raise(prompt=""):
        raise EOFError

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("builtins.input", _raise)
    assert confirm_cli("ok?") is False


# --------------------------------------------------------- signal handlers
def test_install_signal_handlers(monkeypatch):
    registered = mock.Mock()
    monkeypatch.setattr(main_module.signal, "signal", registered)
    shutdown = mock.Mock()
    _install_signal_handlers(shutdown)
    assert registered.call_count == 2
    handler = registered.call_args_list[0][0][1]
    with pytest.raises(SystemExit) as exc:
        handler(2, None)
    assert exc.value.code == 0
    shutdown.assert_called_once()


# ---------------------------------------------------------------- wiring
@pytest.fixture
def wired(monkeypatch, tmp_path):
    mocks = {}

    chdir = mock.Mock()
    monkeypatch.setattr(main_module.os, "chdir", chdir)
    mocks["chdir"] = chdir

    cfg = mock.MagicMock()
    cfg.get.side_effect = lambda key, default=None: {
        "debug": False,
        "console_quick_edit": False,
    }.get(key, default)
    mocks["config"] = cfg

    def _patch(name, obj):
        monkeypatch.setattr(main_module, name, obj)
        mocks[name] = obj
        return obj

    _patch("ConfigManager", mock.Mock(return_value=cfg))
    _patch(
        "peek_flags",
        mock.Mock(
            return_value={
                "debug": False,
                "clean_logs_on_start": False,
                "extend_config": False,
            }
        ),
    )
    _patch("clear_logs", mock.Mock())
    _patch("setup_logging", mock.Mock(return_value="riptheca.log"))
    _patch("_setup_console", mock.Mock())
    _patch("Console", mock.Mock(return_value=mock.Mock(width=80)))
    _patch("check_single_instance", mock.Mock(return_value=True))
    _patch("single_instance", mock.MagicMock())
    _patch("show_error_message", mock.Mock())
    _patch("logger", mock.MagicMock())

    updater = mock.MagicMock()
    updater.ensure_components.return_value = True
    _patch("Updater", mock.Mock(return_value=updater))
    mocks["updater"] = updater

    _patch(
        "prepare_download_folder",
        mock.Mock(return_value=(str(tmp_path), None)),
    )

    _patch("RichReporter", mock.Mock())
    _patch("YTDLPResolver", mock.Mock())
    ytmusic_client = mock.Mock()
    _patch("create_ytmusic_client", mock.Mock(return_value=ytmusic_client))
    mocks["ytmusic_client"] = ytmusic_client
    _patch("YTMusicResolver", mock.Mock())
    _patch("Router", mock.Mock())
    _patch("Sorter", mock.Mock())
    _patch("YTDLPDownloader", mock.Mock())
    _patch("MetadataInjector", mock.Mock())
    _patch("ThumbnailManager", mock.Mock())
    _patch("PostProcessor", mock.Mock())

    server = mock.MagicMock()
    _patch("RipthecaServer", mock.Mock(return_value=server))
    mocks["server"] = server

    _patch("_install_signal_handlers", mock.Mock())
    return mocks


def test_main_success(wired):
    assert main_module.main() == 0
    wired["server"].run.assert_called_once_with(
        host="127.0.0.1", port=5000
    )
    wired["server"].shutdown.assert_called_once()
    wired["logger"].info.assert_any_call("Riptheca stopped")


def test_main_prompts_retry_before_session(wired):
    server = wired["server"]
    order = []
    server.collect_startup_retry.side_effect = (
        lambda: order.append("retry") or []
    )
    server.collect_startup_session.side_effect = (
        lambda: order.append("session") or []
    )

    assert main_module.main() == 0

    assert order == ["retry", "session"]


def test_main_defers_session_until_retry_batch(wired):
    server = wired["server"]
    server.collect_startup_retry.return_value = ["job"]
    server.collect_startup_session.return_value = [{"id": "t1"}]

    assert main_module.main() == 0

    server.resume_from_retry.assert_called_once_with(["job"])
    server.defer_session_resume.assert_called_once_with(
        [{"id": "t1"}]
    )
    server.resume_from_session.assert_not_called()


def test_main_resumes_session_without_retry(wired):
    server = wired["server"]
    server.collect_startup_retry.return_value = []
    server.collect_startup_session.return_value = [{"id": "t1"}]

    assert main_module.main() == 0

    server.resume_from_session.assert_called_once_with(
        [{"id": "t1"}]
    )
    server.defer_session_resume.assert_not_called()


def test_main_cookies_warning_first_line(wired):
    assert main_module.main() == 0
    log = wired["RichReporter"].return_value.log
    assert log.call_args_list[0] == mock.call(
        "warning", main_module.COOKIES_WARNING
    )
    assert log.call_count == 1


def test_main_cookies_warning_before_validation_issues(wired):
    wired["config"].get_validation_issues.return_value = ["issue one"]
    assert main_module.main() == 0
    log = wired["RichReporter"].return_value.log
    assert [c.args for c in log.call_args_list] == [
        ("warning", main_module.COOKIES_WARNING),
        ("warning", "issue one"),
    ]


def test_main_cookies_warning_skipped_when_source_set(wired):
    wired["config"].get.side_effect = lambda key, default=None: (
        "browser"
        if key == "ytdlp_cookies_source"
        else {"debug": False, "console_quick_edit": False}.get(
            key, default
        )
    )
    assert main_module.main() == 0
    assert wired["RichReporter"].return_value.log.call_count == 0


def test_main_chdir_to_module_dir(wired):
    main_module.main()
    wired["chdir"].assert_called_once()
    arg = wired["chdir"].call_args[0][0]
    assert arg == Path(main_module.__file__).resolve().parent


def test_main_single_instance_false(wired, monkeypatch):
    monkeypatch.setattr(
        main_module,
        "check_single_instance",
        mock.Mock(return_value=False),
    )
    instance = wired["single_instance"]

    assert main_module.main() == 0
    instance.request_focus.assert_called_once()
    instance.start_focus_watcher.assert_not_called()
    wired["show_error_message"].assert_not_called()
    wired["updater"].ensure_components.assert_not_called()
    wired["RipthecaServer"].assert_not_called()


def test_main_missing_components(wired):
    wired["updater"].ensure_components.return_value = False
    wired["updater"].last_failure_message = (
        "Failed to download ffmpeg+ffprobe.\n"
        "Place ffmpeg.exe, ffprobe.exe into bin/ manually."
    )
    assert main_module.main() == 1
    wired["show_error_message"].assert_called()
    text = wired["show_error_message"].call_args[0][0]
    assert "ffmpeg+ffprobe" in text
    wired["RipthecaServer"].assert_not_called()


def test_main_update_check_failure_is_non_fatal(wired):
    wired["updater"].check_ytdlp_update.side_effect = Exception("net")
    assert main_module.main() == 0


def test_main_server_crash(wired):
    wired["server"].run.side_effect = Exception("boom")
    assert main_module.main() == 1
    wired["server"].shutdown.assert_called()
    wired["logger"].error.assert_called()


def test_main_keyboard_interrupt(wired):
    wired["server"].run.side_effect = KeyboardInterrupt
    assert main_module.main() == 0
    wired["server"].shutdown.assert_called()


def test_main_debug_log_level(wired):
    wired["peek_flags"].return_value = {
        "debug": True,
        "clean_logs_on_start": False,
        "extend_config": False,
    }
    wired["config"].get.side_effect = (
        lambda key, default=None: True if key == "debug" else default
    )
    main_module.main()
    _, kwargs = wired["setup_logging"].call_args
    assert kwargs["level"] == logging.DEBUG


def test_main_info_log_level(wired):
    main_module.main()
    _, kwargs = wired["setup_logging"].call_args
    assert kwargs["level"] == logging.INFO


def test_logging_setup_runs_before_config_load(wired, monkeypatch):
    order: list[str] = []

    def _setup(**kwargs):
        order.append("logging")
        return "riptheca.log"

    def _load_config():
        order.append("config")
        return wired["config"]

    monkeypatch.setattr(
        main_module, "setup_logging", mock.Mock(side_effect=_setup)
    )
    monkeypatch.setattr(
        main_module, "ConfigManager", mock.Mock(side_effect=_load_config)
    )
    main_module.main()
    assert order[:2] == ["logging", "config"]


def test_main_wiring(wired):
    main_module.main()
    assert wired["YTDLPResolver"].call_args.kwargs["bin_dir"] == "bin"
    assert wired["YTDLPDownloader"].call_args.kwargs["bin_dir"] == "bin"
    assert wired["YTMusicResolver"].call_args.kwargs["bin_dir"] == "bin"
    assert (
        wired["YTMusicResolver"].call_args.kwargs["client"]
        is wired["ytmusic_client"]
    )
    router_kwargs = wired["Router"].call_args.kwargs
    assert "ytmusic_resolver" in router_kwargs
    assert "ytdlp_resolver" in router_kwargs
    pp_kwargs = wired["PostProcessor"].call_args.kwargs
    assert {"injector", "thumbnails", "config"} <= set(pp_kwargs)
    server_kwargs = wired["RipthecaServer"].call_args.kwargs
    assert {
        "resolver",
        "downloader",
        "sorter",
        "config",
        "progress",
        "post_processor",
    } <= set(server_kwargs)


def test_main_wires_resolve_cache_ttl(wired):
    wired["config"].get.side_effect = (
        lambda key, default=None: 5
        if key == "cache_resolve_ttl_minutes"
        else default
    )
    assert main_module.main() == 0
    router_kwargs = wired["Router"].call_args.kwargs
    assert router_kwargs["cache_ttl_seconds"] == 300


def test_main_call_order(wired, monkeypatch):
    order = []

    def _record(name, ret=None, fn=None):
        def _call(*a, **k):
            order.append(name)
            if fn is not None:
                return fn(*a, **k)
            return ret

        return _call

    cfg = wired["config"]
    monkeypatch.setattr(main_module.os, "chdir", _record("chdir"))
    monkeypatch.setattr(
        main_module,
        "ConfigManager",
        _record("config", fn=lambda *a, **k: cfg),
    )
    monkeypatch.setattr(
        main_module,
        "setup_logging",
        _record("logging", fn=lambda *a, **k: "riptheca.log"),
    )
    monkeypatch.setattr(
        main_module, "_setup_console", _record("console")
    )
    monkeypatch.setattr(
        main_module, "check_single_instance", _record("mutex", ret=True)
    )
    monkeypatch.setattr(
        wired["updater"],
        "ensure_components",
        _record("ensure", ret=True),
    )

    main_module.main()
    assert order[:6] == [
        "chdir",
        "logging",
        "config",
        "console",
        "mutex",
        "ensure",
    ]


def test_main_prints_preparing_and_ready(wired):
    from rich.padding import Padding

    assert main_module.main() == 0
    printed = []
    for call in wired["Console"].return_value.print.call_args_list:
        if not call.args:
            continue
        renderable = call.args[0]
        if isinstance(renderable, Padding):
            renderable = renderable.renderable
        printed.append(str(renderable))
    assert any("Preparing components" in line for line in printed)
    assert any("Components ready" in line for line in printed)


def test_main_preparing_padding(wired):
    from rich.padding import Padding

    from infra import themes

    assert main_module.main() == 0
    matches = [
        call.args[0]
        for call in wired["Console"].return_value.print.call_args_list
        if call.args
        and isinstance(call.args[0], Padding)
        and "Preparing components" in call.args[0].renderable.plain
    ]
    assert matches
    padding = matches[0]
    assert padding.style == themes.PANEL_BG_STYLE
    assert padding.renderable.style == themes.LOG_LEVEL_STYLES["info"]


def test_main_components_ready_padding(wired):
    from rich.padding import Padding

    from infra import themes

    assert main_module.main() == 0
    matches = [
        call.args[0]
        for call in wired["Console"].return_value.print.call_args_list
        if call.args
        and isinstance(call.args[0], Padding)
        and call.args[0].renderable.plain == "Components ready."
    ]
    assert matches
    padding = matches[0]
    assert padding.style == themes.PANEL_BG_STYLE
    assert padding.renderable.style == themes.INIT_LINE3_STYLE


def test_main_sets_session_path(wired):
    assert main_module.main() == 0
    assert wired["server"]._session_path.endswith(
        "session_state.json"
    )


def test_open_download_folder_opens_existing(monkeypatch, tmp_path):
    folder = tmp_path / "downloads"
    folder.mkdir()
    config = mock.MagicMock()
    config.get.side_effect = lambda key, default=None: str(folder)
    progress = mock.Mock()
    opener = mock.Mock()
    monkeypatch.setattr(
        main_module.os, "startfile", opener, raising=False
    )

    assert main_module.open_download_folder(
        config, progress
    ) is True
    opener.assert_called_once_with(str(folder))
    progress.log.assert_not_called()


def test_open_download_folder_missing_logs_warning(
    monkeypatch, tmp_path
):
    missing = tmp_path / "missing"
    config = mock.MagicMock()
    config.get.side_effect = lambda key, default=None: str(missing)
    progress = mock.Mock()
    opener = mock.Mock()
    monkeypatch.setattr(
        main_module.os, "startfile", opener, raising=False
    )

    assert main_module.open_download_folder(
        config, progress
    ) is False
    progress.log.assert_called_once_with(
        "warning",
        f"The download folder doesn't exist: {missing}",
    )
    opener.assert_not_called()


def test_open_download_folder_without_startfile(
    monkeypatch, tmp_path
):
    folder = tmp_path / "downloads"
    folder.mkdir()
    config = mock.MagicMock()
    config.get.side_effect = lambda key, default=None: str(folder)
    progress = mock.Mock()
    monkeypatch.delattr(
        main_module.os, "startfile", raising=False
    )

    assert main_module.open_download_folder(
        config, progress
    ) is False
    progress.log.assert_called_once_with(
        "warning",
        "Opening the download folder only works on Windows",
    )


# ------------------------------------------------- client folder prep
def test_prepare_download_folder_existing_is_silent(tmp_path):
    folder = tmp_path / "downloads"
    folder.mkdir()
    config = mock.MagicMock()
    config.get.side_effect = lambda key, default=None: str(folder)

    assert main_module.prepare_download_folder(config) == (
        str(folder),
        None,
    )
    config.set.assert_not_called()


def test_prepare_download_folder_creates_missing(tmp_path):
    folder = tmp_path / "new" / "downloads"
    config = mock.MagicMock()
    config.get.side_effect = lambda key, default=None: str(folder)

    result = main_module.prepare_download_folder(config)

    assert result == (
        str(folder),
        ("info", f"Created download folder: {folder}"),
    )
    assert folder.is_dir()
    config.set.assert_not_called()


def test_prepare_download_folder_normalizes_separators(tmp_path):
    folder = tmp_path / "norm"
    raw = str(folder) + "/"
    config = mock.MagicMock()
    config.get.side_effect = lambda key, default=None: raw

    result = main_module.prepare_download_folder(config)

    expected = main_module.os.path.normpath(raw)
    assert result == (
        expected,
        ("info", f"Created download folder: {expected}"),
    )
    assert folder.is_dir()


def test_prepare_download_folder_falls_back_on_oserror(
    monkeypatch, tmp_path
):
    blocked = tmp_path / "blocked"
    fallback = tmp_path / "fallback"
    monkeypatch.setattr(
        main_module, "DEFAULT_DOWNLOAD_FOLDER", str(fallback)
    )
    config = mock.MagicMock()
    config.get.side_effect = lambda key, default=None: str(blocked)
    real_makedirs = main_module.os.makedirs

    def fake_makedirs(path, exist_ok=False):
        if str(path) == str(blocked):
            raise PermissionError("access denied")
        real_makedirs(path, exist_ok=exist_ok)

    monkeypatch.setattr(main_module.os, "makedirs", fake_makedirs)

    folder, notice = main_module.prepare_download_folder(config)

    assert folder == str(fallback)
    assert fallback.is_dir()
    assert notice is not None and notice[0] == "warning"
    assert "Using" in notice[1] and "instead" in notice[1]
    config.set.assert_called_once_with(
        "download_folder", str(fallback), save=False
    )


def test_main_logs_folder_notice(wired):
    wired["prepare_download_folder"].return_value = (
        "/downloads",
        ("info", "Created download folder: /downloads"),
    )

    assert main_module.main() == 0

    log = wired["RichReporter"].return_value.log
    assert (
        mock.call("info", "Created download folder: /downloads")
        in log.call_args_list
    )


def test_main_registers_folder_hotkey(wired):
    assert main_module.main() == 0
    reporter = wired["RichReporter"].return_value
    by_key = {
        call.args[0]: call
        for call in reporter.register_hotkey.call_args_list
    }
    call = by_key["f2"]
    assert call.args[1] == "F2 Open Folder"
    assert callable(call.args[2])
    reporter.start_listener.assert_called_once()


def test_main_registers_pause_hotkey(wired):
    downloader = wired["YTDLPDownloader"].return_value
    downloader.is_paused.return_value = False
    downloader.is_rate_limited.return_value = False
    assert main_module.main() == 0
    reporter = wired["RichReporter"].return_value
    by_key = {
        call.args[0]: call
        for call in reporter.register_hotkey.call_args_list
    }
    assert "f3" in by_key
    toggle = by_key["f3"].args[2]

    toggle()
    downloader.pause.assert_called_once()
    reporter.set_paused.assert_called_with(True)
    reporter.set_hotkey_hint.assert_called_with(
        "f3", "F3 Resume", alert=True
    )

    downloader.is_paused.return_value = True
    toggle()
    downloader.resume.assert_called_once()
    reporter.set_paused.assert_called_with(False)
    reporter.set_hotkey_hint.assert_called_with(
        "f3", "F3 Pause"
    )


def test_main_f3_probes_during_rate_limit_pause(wired):
    downloader = wired["YTDLPDownloader"].return_value
    downloader.is_paused.return_value = False
    downloader.is_rate_limited.return_value = True
    downloader.force_resume.return_value = True
    assert main_module.main() == 0
    reporter = wired["RichReporter"].return_value
    by_key = {
        call.args[0]: call
        for call in reporter.register_hotkey.call_args_list
    }
    toggle = by_key["f3"].args[2]

    toggle()

    downloader.force_resume.assert_called_once()
    downloader.pause.assert_not_called()
    reporter.set_paused.assert_not_called()
    reporter.set_hotkey_hint.assert_called_with("f3", "F3 Pause")
    assert (
        mock.call("milestone", "Trying one download now.")
        in reporter.log.call_args_list
    )


def test_main_pacing_hotkeys_cycle_profiles(wired):
    downloader = wired["YTDLPDownloader"].return_value
    assert main_module.main() == 0
    reporter = wired["RichReporter"].return_value
    by_key = {
        call.args[0]: call
        for call in reporter.register_hotkey.call_args_list
    }
    assert by_key["f4"].args[1] == "F4/F5 Pacing [low]"
    assert by_key["f5"].args[1] == ""
    config = wired["config"]
    forward = by_key["f5"].args[2]
    backward = by_key["f4"].args[2]

    config.set_session_overrides.assert_called_once_with(
        main_module.pacing.PROFILES["low"]
    )
    downloader.refresh_pacing.assert_called_once()

    forward()

    config.set_session_overrides.assert_called_with(
        main_module.pacing.PROFILES["medium"]
    )
    config.flush.assert_not_called()
    reporter.set_hotkey_hint.assert_called_with(
        "f4", "F4/F5 Pacing [medium]"
    )
    reporter.log.assert_any_call(
        "milestone", "Pacing profile: medium"
    )

    backward()
    backward()

    config.clear_session_overrides.assert_called_once()


def test_main_quit_line_reports_clean_exit(wired, monkeypatch):
    kill = mock.Mock()
    monkeypatch.setattr(main_module.os, "kill", kill)
    assert main_module.main() == 0
    reporter = wired["RichReporter"].return_value
    server = wired["server"]
    server.unfinished_session_items.return_value = 0
    by_key = {
        call.args[0]: call
        for call in reporter.register_hotkey.call_args_list
    }
    by_key["f10"].args[2]()
    on_drained = server.safe_quit.call_args.kwargs[
        "on_drained"
    ]

    on_drained()

    reporter.log.assert_any_call(
        "milestone", "Quit: nothing unfinished."
    )
    kill.assert_called_once()


def test_main_registers_safe_quit_hotkey(wired, monkeypatch):
    kill = mock.Mock()
    monkeypatch.setattr(main_module.os, "kill", kill)
    assert main_module.main() == 0
    reporter = wired["RichReporter"].return_value
    server = wired["server"]
    by_key = {
        call.args[0]: call
        for call in reporter.register_hotkey.call_args_list
    }
    assert "f10" in by_key
    assert by_key["f10"].args[1] == "F10 Quit"
    on_f10 = by_key["f10"].args[2]
    server.unfinished_session_items.return_value = 3

    on_f10()

    reporter.set_footer_status.assert_not_called()
    reporter.log.assert_any_call(
        "milestone",
        "Safe quit: finishing active downloads - "
        "press F10 again to quit now.",
    )
    reporter.set_hotkey_hint.assert_any_call(
        "f10", "F10 Quit now"
    )
    server.safe_quit.assert_called_once()
    assert callable(
        server.safe_quit.call_args.kwargs["on_drained"]
    )

    on_f10()

    kill.assert_called_once()
    reporter.log.assert_any_call(
        "milestone",
        "Safe quit: 3 items unfinished - "
        "they will be offered on next start.",
    )
    assert not [
        call
        for call in reporter.log.call_args_list
        if "Interrupting downloads" in str(call)
    ]

    on_f10()

    kill.assert_called_once_with(
        main_module.os.getpid(),
        main_module.signal.SIGTERM,
    )
