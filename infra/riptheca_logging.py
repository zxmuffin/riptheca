"""Logging setup: rotating file handlers for riptheca.log, yt-dlp.log and the console log."""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

APP_LOG_NAME = "riptheca.log"
YTDLP_LOG_NAME = "yt-dlp.log"
YTDLP_LOGGER_NAME = "ytdlp"
CONSOLE_LOG_NAME = "riptheca_console.log"
CONSOLE_LOGGER_NAME = "riptheca.console"

_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_MAX_BYTES = 1_000_000
_BACKUP_COUNT = 3

logger = logging.getLogger(__name__)


def _make_handler(path: Path, formatter: logging.Formatter) -> RotatingFileHandler:
    handler = RotatingFileHandler(
        path,
        maxBytes=_MAX_BYTES,
        backupCount=_BACKUP_COUNT,
        encoding="utf-8",
    )
    handler.setFormatter(formatter)
    return handler


def _has_file_handler(logger: logging.Logger, path: str | Path) -> bool:
    target = Path(os.path.abspath(str(path)))
    for handler in logger.handlers:
        if isinstance(handler, RotatingFileHandler):
            if Path(handler.baseFilename) == target:
                return True
    return False


def setup_logging(log_dir: str | Path = ".", level: int = logging.INFO) -> Path:
    """Configure root, yt-dlp and console file logging; return riptheca.log path."""
    directory = Path(log_dir)
    directory.mkdir(parents=True, exist_ok=True)
    app_path = directory / APP_LOG_NAME
    ytdlp_path = directory / YTDLP_LOG_NAME
    console_path = directory / CONSOLE_LOG_NAME
    formatter = logging.Formatter(_FORMAT)

    root = logging.getLogger()
    root.setLevel(level)
    if not _has_file_handler(root, app_path):
        root.addHandler(_make_handler(app_path, formatter))
    # Third-party chatter (PIL chunk reads, urllib3 connections) is
    # noise in a download log; keep it at WARNING regardless of debug.
    for noisy in ("PIL", "urllib3", "charset_normalizer"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    ytdlp = logging.getLogger(YTDLP_LOGGER_NAME)
    ytdlp.setLevel(level)
    ytdlp.propagate = False
    if not _has_file_handler(ytdlp, ytdlp_path):
        ytdlp.addHandler(_make_handler(ytdlp_path, formatter))

    console_logger = logging.getLogger(CONSOLE_LOGGER_NAME)
    console_logger.setLevel(level)
    console_logger.propagate = False
    if not _has_file_handler(console_logger, console_path):
        console_logger.addHandler(_make_handler(console_path, formatter))

    return app_path


def clear_logs(log_dir: str | Path = ".") -> None:
    """Truncate current session log files to zero bytes."""
    directory = Path(log_dir)
    if not directory.is_dir():
        return
    for name in (
        APP_LOG_NAME,
        CONSOLE_LOG_NAME,
        YTDLP_LOG_NAME,
    ):
        path = directory / name
        try:
            if path.is_file():
                path.write_text("", encoding="utf-8")
        except OSError as exc:
            logger.warning(
                "Cannot clear log %s: %s", path, exc
            )


def get_logger(name: str) -> logging.Logger:
    """Return a logger with the given name."""
    return logging.getLogger(name)


def get_console_logger() -> logging.Logger:
    """Return the dedicated console logger used by the Rich reporter."""
    return logging.getLogger(CONSOLE_LOGGER_NAME)
