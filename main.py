"""Riptheca entry point: composition root and Windows UX helpers."""

from __future__ import annotations

import ctypes
import logging
import os
import signal
import sys
import threading
import time
import traceback
from typing import Callable

from rich.console import Console
from rich.padding import Padding
from rich.text import Text

from core.interfaces import IConfig, IProgressReporter
from infra import single_instance
from infra import themes as theme
from infra.config import (
    ConfigManager,
    HARD_MAX_CONCURRENT_DOWNLOADS,
    peek_flags,
    read_int,
)
from infra.updater import Updater
from infra.progress import RichReporter
from infra.ytdlp_cli import cookies_source_missing
from infra.version import APP_BUILD_DATE, APP_NAME, APP_VERSION
from infra.runtime import app_dir, bootstrap_resources
from infra.riptheca_logging import clear_logs, setup_logging
from resolvers.router import Router
from resolvers.ytdlp_resolver import YTDLPResolver
from resolvers.ytmusic_client import create_ytmusic_client
from resolvers.ytmusic_resolver import YTMusicResolver
from sorter.sorter import Sorter
from downloader.ytdlp_downloader import YTDLPDownloader
from postprocessing.metadata_injector import MetadataInjector
from postprocessing.thumbnail_manager import ThumbnailManager
from postprocessing.post_processor import PostProcessor
from server.app import RipthecaServer

logger = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 5000
BIN_DIR = "bin"
DEFAULT_DOWNLOAD_FOLDER = "~/Downloads"
COOKIES_WARNING = (
    "Cookies are not configured: YouTube may refuse downloads."
)

_QUICK_EDIT_MODE = 0x0040
_INSERT_MODE = 0x0020
_EXTENDED_FLAGS = 0x0080
_VT_PROCESSING = 0x0004

_MB_ICONERROR = 16
_MB_YESNO_ICONQUESTION = 36
_MB_IDYES = 6


def show_error_message(text: str, title: str = APP_NAME) -> None:
    """Show a modal error dialog on Windows, else print to stderr."""
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(0, text, title, _MB_ICONERROR)
    else:
        print(f"[ERROR] {text}", file=sys.stderr)


def confirm_cli(prompt: str) -> bool:
    """Ask the user a yes/no question; Windows uses a message box."""
    if sys.platform == "win32":
        result = ctypes.windll.user32.MessageBoxW(
            0, prompt, APP_NAME, _MB_YESNO_ICONQUESTION
        )
        return result == _MB_IDYES
    try:
        answer = input(prompt)
    except (EOFError, KeyboardInterrupt):
        return False
    return answer.strip().lower() in ("y", "yes")


def open_download_folder(
    config: IConfig,
    progress: IProgressReporter,
) -> bool:
    """Open the configured download folder in the file manager."""
    folder = os.path.expanduser(
        str(config.get("download_folder", "~/Downloads"))
    )
    if not folder or not os.path.isdir(folder):
        progress.log(
            "warning", f"Download folder not found: {folder}"
        )
        return False
    opener = getattr(os, "startfile", None)
    if opener is None:
        progress.log(
            "warning",
            "Opening the download folder is only supported "
            "on Windows",
        )
        return False
    try:
        opener(folder)
    except OSError as exc:
        progress.log(
            "warning", f"Could not open download folder: {exc}"
        )
        return False
    return True


def prepare_download_folder(
    config: IConfig,
) -> tuple[str, tuple[str, str] | None]:
    """Create the download folder, falling back to the default one.

    Returns the folder in use and an optional ``(level, message)``
    notice for the info panel.
    """
    default_folder = os.path.expanduser(DEFAULT_DOWNLOAD_FOLDER)
    raw = config.get("download_folder", DEFAULT_DOWNLOAD_FOLDER)
    folder = os.path.expanduser(
        str(raw) if raw else DEFAULT_DOWNLOAD_FOLDER
    )
    existed = os.path.isdir(folder)
    try:
        if not existed:
            os.makedirs(folder, exist_ok=True)
    except OSError as exc:
        logger.warning(
            "Cannot create download folder %s: %s; "
            "falling back to %s",
            folder,
            exc,
            default_folder,
        )
        try:
            os.makedirs(default_folder, exist_ok=True)
        except OSError as fallback_exc:
            logger.warning(
                "Cannot create fallback download folder %s: %s",
                default_folder,
                fallback_exc,
            )
        config.set("download_folder", default_folder, save=False)
        return default_folder, (
            "warning",
            f"Cannot create download folder {folder}: {exc}. "
            f"Falling back to {default_folder}.",
        )
    if existed:
        return folder, None
    logger.info("Created download folder %s", folder)
    return folder, ("info", f"Created download folder: {folder}")


def check_single_instance() -> bool:
    """Return False if another Riptheca instance already owns the mutex."""
    return single_instance.acquire()


def _console_mode_flags(mode: int, allow_quick_edit: bool) -> int:
    """Return the console input mode with the requested flags applied."""
    if not allow_quick_edit:
        mode &= ~_QUICK_EDIT_MODE
        mode &= ~_INSERT_MODE
    mode |= _EXTENDED_FLAGS
    return mode


def _setup_console(allow_quick_edit: bool) -> None:
    """Enable VT processing on stdout and toggle QuickEdit on stdin."""
    if sys.platform != "win32":
        return
    try:
        kernel32 = ctypes.windll.kernel32
        h_in = kernel32.GetStdHandle(-10)
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(h_in, ctypes.byref(mode)):
            new_mode = _console_mode_flags(mode.value, allow_quick_edit)
            kernel32.SetConsoleMode(h_in, new_mode)
        h_out = kernel32.GetStdHandle(-11)
        mode_out = ctypes.c_uint32()
        if kernel32.GetConsoleMode(h_out, ctypes.byref(mode_out)):
            kernel32.SetConsoleMode(
                h_out, mode_out.value | _VT_PROCESSING
            )
    except Exception:  # noqa: BLE001 - console tweaks are best-effort
        pass


def _install_signal_handlers(shutdown_fn: Callable[[], None]) -> None:
    """Register SIGINT/SIGTERM handlers that run shutdown_fn then exit."""
    def _handler(signum, frame):
        logger.info("Signal %s received, shutting down", signum)
        shutdown_fn()
        sys.exit(0)

    signal.signal(signal.SIGINT, _handler)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handler)


def main() -> int:
    """Wire every component together and run the HTTP server."""
    bootstrap_resources()
    os.chdir(app_dir())

    # Silence Flask's startup banner (restored from BP57 / e8d17c8).
    import flask.cli as _flask_cli

    _flask_cli.show_server_banner = lambda *args, **kwargs: None  # noqa: E731

    flags = peek_flags()
    if flags["clean_logs_on_start"]:
        clear_logs(log_dir=".")
    log_level = logging.DEBUG if flags["debug"] else logging.INFO
    log_path = setup_logging(log_dir=".", level=log_level)
    config = ConfigManager()
    if bool(config.get("debug")) != flags["debug"]:
        logging.getLogger().setLevel(
            logging.DEBUG if config.get("debug") else logging.INFO
        )
    logger.info("Riptheca starting, log: %s", log_path)
    _setup_console(config.get("console_quick_edit", False))

    console = Console(
        style=f"on {theme.TERMINAL_BG_STYLE}",
        force_terminal=True,
        color_system="truecolor",
    )
    theme.paint_background()

    if not check_single_instance():
        single_instance.request_focus()
        logger.info("Another instance is running; focus requested")
        return 0
    single_instance.start_focus_watcher()

    updater = Updater(
        bin_dir=BIN_DIR,
        console=console,
        confirm=confirm_cli,
        config=config,
    )
    setup_header = f"{APP_NAME} v{APP_VERSION} | Preparing components…"
    console.print(
        Padding(
            Text(
                setup_header,
                style=theme.LOG_LEVEL_STYLES["info"],
            ),
            (1, 2),
            style=theme.PANEL_BG_STYLE,
        )
    )
    if not updater.ensure_components(header=setup_header):
        logger.error("Missing required components, exiting.")
        detail = getattr(updater, "last_failure_message", "")
        show_error_message(
            detail or "Failed to prepare required components.",
            "Startup error",
        )
        return 1

    try:
        updater.check_ytdlp_update()
    except Exception as exc:  # noqa: BLE001 - network check is optional
        logger.warning("yt-dlp update check failed: %s", exc)

    updater.get_ytdlp_version()
    console.print(
        Padding(
            Text("Components ready.", style=theme.INIT_LINE3_STYLE),
            (1, 2),
            style=theme.PANEL_BG_STYLE,
        )
    )

    download_folder, folder_notice = prepare_download_folder(config)
    initial_info = [
        (
            theme.INIT_LINE1_STYLE,
            f"{APP_NAME} v{APP_VERSION} | build {APP_BUILD_DATE}",
        ),
        (
            theme.INIT_LINE2_STYLE,
            f"yt-dlp {updater.get_ytdlp_version()} | "
            f"{download_folder}",
        ),
        (
            theme.INIT_LINE3_STYLE,
            "Press F10 to quit",
        ),
        Text(""),
    ]
    progress = RichReporter(
        console=console,
        initial_info=initial_info,
    )
    progress.register_hotkey(
        "f2",
        "F2 Open Folder",
        lambda: open_download_folder(config, progress),
        priority=40,
    )
    ytdlp_resolver = YTDLPResolver(bin_dir=BIN_DIR, config=config)
    ytmusic_client = create_ytmusic_client(config)
    ytmusic_resolver = YTMusicResolver(
        client=ytmusic_client, config=config, bin_dir=BIN_DIR
    )
    resolver = Router(
        ytmusic_resolver=ytmusic_resolver,
        ytdlp_resolver=ytdlp_resolver,
    )
    sorter = Sorter(config)
    downloader = YTDLPDownloader(
        bin_dir=BIN_DIR,
        config=config,
        pacing_path=".cache/pacing_state.json",
    )
    progress.set_concurrency_provider(downloader.concurrency)

    def toggle_pause() -> None:
        if downloader.is_paused():
            downloader.resume()
            progress.set_paused(False)
            progress.set_hotkey_hint("f3", "F3 Pause")
            progress.log("milestone", "Downloads resumed.")
            return
        if downloader.is_rate_limited() and downloader.force_resume():
            progress.set_hotkey_hint("f3", "F3 Pause")
            progress.log("milestone", "Trying one download now.")
            return
        downloader.pause()
        progress.set_paused(True)
        progress.set_hotkey_hint("f3", "F3 Resume", alert=True)
        progress.log(
            "milestone",
            "Downloads paused. Active items will finish.",
        )

    progress.register_hotkey(
        "f3", "F3 Pause", toggle_pause, priority=30
    )

    last_change = {"at": 0.0}
    pending_lock = threading.Lock()
    pending = {"value": None, "timer": None}

    def flush_concurrency() -> None:
        with pending_lock:
            value = pending["value"]
            pending["value"] = None
            pending["timer"] = None
        if value is None:
            return
        try:
            config.flush()
        except OSError as exc:
            progress.log(
                "warning",
                "Could not persist "
                f"max_concurrent_downloads: {exc}",
            )
            return
        progress.log(
            "milestone",
            "The number of concurrent downloads is "
            f"set to: {value}",
        )

    def adjust_concurrency(delta: int) -> None:
        now = time.monotonic()
        if now - last_change["at"] < 0.15:
            return
        last_change["at"] = now
        current = read_int(
            config,
            "max_concurrent_downloads",
            4,
            minimum=1,
            maximum=HARD_MAX_CONCURRENT_DOWNLOADS,
        )
        new_value = max(
            1,
            min(
                HARD_MAX_CONCURRENT_DOWNLOADS,
                current + delta,
            ),
        )
        if new_value == current:
            return
        config.set(
            "max_concurrent_downloads", new_value, save=False
        )
        downloader.set_concurrency(new_value)
        progress.set_hotkey_hint(
            "f4", f"F4/F5 Concurrency [{new_value}]"
        )
        with pending_lock:
            pending["value"] = new_value
            if pending["timer"] is not None:
                pending["timer"].cancel()
            timer = threading.Timer(0.4, flush_concurrency)
            timer.daemon = True
            pending["timer"] = timer
        timer.start()

    progress.register_hotkey(
        "f4",
        f"F4/F5 Concurrency [{downloader.concurrency()}]",
        lambda: adjust_concurrency(-1),
        priority=35,
    )
    progress.register_hotkey(
        "f5", "", lambda: adjust_concurrency(1), priority=35
    )
    injector = MetadataInjector(config)
    thumbnails = ThumbnailManager(config)
    post_processor = PostProcessor(
        injector=injector, thumbnails=thumbnails, config=config
    )
    server = RipthecaServer(
        resolver=resolver,
        downloader=downloader,
        sorter=sorter,
        config=config,
        progress=progress,
        post_processor=post_processor,
    )
    server._session_path = str(
        app_dir() / "session_state.json"
    )

    safe_quit_requested = {"value": False}
    quitting = {"value": False}

    def force_quit() -> None:
        os.kill(os.getpid(), signal.SIGTERM)

    def finish_line() -> None:
        if quitting["value"]:
            return
        quitting["value"] = True
        unfinished = server.unfinished_session_items()
        if unfinished:
            noun = "item" if unfinished == 1 else "items"
            pronoun = "it" if unfinished == 1 else "they"
            progress.log(
                "milestone",
                f"Safe quit: {unfinished} {noun} unfinished - "
                f"{pronoun} will be offered on next start.",
            )
            return
        progress.log("milestone", "Quit: nothing unfinished.")

    def quit_now() -> None:
        finish_line()
        force_quit()

    def on_signal() -> None:
        finish_line()
        server.shutdown()

    def on_f10() -> None:
        if safe_quit_requested["value"]:
            if quitting["value"]:
                return
            quit_now()
            return
        safe_quit_requested["value"] = True
        progress.log(
            "milestone",
            "Safe quit: finishing active downloads - "
            "press F10 again to quit now.",
        )
        progress.set_hotkey_hint("f10", "F10 Quit now")
        server.safe_quit(on_drained=quit_now)

    progress.register_hotkey(
        "f10", "F10 Quit", on_f10, priority=20
    )

    _install_signal_handlers(on_signal)
    progress.start()
    progress.start_listener()
    if folder_notice is not None:
        progress.log(*folder_notice)
    if cookies_source_missing(config):
        progress.log("warning", COOKIES_WARNING)
    for issue in config.get_validation_issues():
        progress.log("warning", issue)
    retry_jobs = server.collect_startup_retry()
    session_tasks = server.collect_startup_session()
    if retry_jobs:
        if session_tasks:
            server.defer_session_resume(session_tasks)
        server.resume_from_retry(retry_jobs)
    elif session_tasks:
        server.resume_from_session(session_tasks)

    try:
        server.run(host=DEFAULT_HOST, port=DEFAULT_PORT)
    except KeyboardInterrupt:
        logger.info("Ctrl+C received")
    except Exception as exc:  # noqa: BLE001
        logger.error("Server crashed: %s", exc)
        logger.debug(traceback.format_exc())
        return 1
    finally:
        flush_concurrency()
        server.shutdown()
        progress.stop()
        theme.restore_background()
        logger.info("Riptheca stopped")
        print("Bye.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
