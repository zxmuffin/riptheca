from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest

from infra.riptheca_logging import (
    APP_LOG_NAME,
    CONSOLE_LOG_NAME,
    CONSOLE_LOGGER_NAME,
    YTDLP_LOG_NAME,
    clear_logs,
    get_console_logger,
    get_logger,
    setup_logging,
)


@pytest.fixture(autouse=True)
def _cleanup_handlers():
    yield
    for name in ("", "ytdlp", "riptheca.console"):
        logger = logging.getLogger(name)
        for handler in list(logger.handlers):
            if isinstance(handler, RotatingFileHandler):
                logger.removeHandler(handler)
                handler.close()


def test_creates_both_log_files(tmp_path):
    path = setup_logging(tmp_path)
    assert path == tmp_path / APP_LOG_NAME
    assert (tmp_path / APP_LOG_NAME).is_file()
    assert (tmp_path / YTDLP_LOG_NAME).is_file()


def test_second_call_does_not_duplicate_handler(tmp_path):
    setup_logging(tmp_path)
    setup_logging(tmp_path)
    handlers = [
        handler
        for handler in logging.getLogger().handlers
        if isinstance(handler, RotatingFileHandler)
        and Path(handler.baseFilename).name == APP_LOG_NAME
    ]
    assert len(handlers) == 1


def test_second_call_relative_path_does_not_duplicate_handler(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    setup_logging("logs")
    setup_logging("logs")
    handlers = [
        handler
        for handler in logging.getLogger().handlers
        if isinstance(handler, RotatingFileHandler)
        and Path(handler.baseFilename).name == APP_LOG_NAME
    ]
    assert len(handlers) == 1


def test_returns_path(tmp_path):
    assert isinstance(setup_logging(tmp_path), Path)


def test_get_logger_name():
    logger = get_logger("x")
    assert isinstance(logger, logging.Logger)
    assert logger.name == "x"


def test_ytdlp_logger_writes_to_file(tmp_path):
    setup_logging(tmp_path)
    logging.getLogger("ytdlp").info("hello ytdlp")
    for handler in logging.getLogger("ytdlp").handlers:
        handler.flush()
    content = (tmp_path / YTDLP_LOG_NAME).read_text(encoding="utf-8")
    assert "hello ytdlp" in content


def test_console_logger_configured(tmp_path):
    setup_logging(tmp_path)
    logger = get_console_logger()
    assert logger.name == CONSOLE_LOGGER_NAME
    assert logger.propagate is False
    handler_paths = [
        Path(handler.baseFilename).name
        for handler in logger.handlers
        if isinstance(handler, RotatingFileHandler)
    ]
    assert CONSOLE_LOG_NAME in handler_paths


def test_console_logger_isolated_from_root(tmp_path):
    setup_logging(tmp_path)
    get_console_logger().info("console-only-message")
    for handler in get_console_logger().handlers:
        handler.flush()
    for handler in logging.getLogger().handlers:
        handler.flush()
    console_content = (tmp_path / CONSOLE_LOG_NAME).read_text(encoding="utf-8")
    root_content = (tmp_path / APP_LOG_NAME).read_text(encoding="utf-8")
    assert "console-only-message" in console_content
    assert "console-only-message" not in root_content


def test_clear_logs_truncates_existing_files(tmp_path):
    for name in (APP_LOG_NAME, CONSOLE_LOG_NAME, YTDLP_LOG_NAME):
        (tmp_path / name).write_bytes(b"x" * 100)
    clear_logs(tmp_path)
    for name in (APP_LOG_NAME, CONSOLE_LOG_NAME, YTDLP_LOG_NAME):
        assert (tmp_path / name).stat().st_size == 0


def test_clear_logs_missing_dir_noop(tmp_path):
    clear_logs(tmp_path / "nope")


def test_clear_logs_ignores_unrelated_files(tmp_path):
    (tmp_path / "foo.log").write_bytes(b"x" * 100)
    (tmp_path / APP_LOG_NAME).write_bytes(b"x" * 100)
    clear_logs(tmp_path)
    assert (tmp_path / APP_LOG_NAME).stat().st_size == 0
    assert (tmp_path / "foo.log").stat().st_size == 100


def test_clear_logs_handles_oserror(tmp_path, mocker, caplog):
    (tmp_path / APP_LOG_NAME).write_bytes(b"x" * 100)
    mocker.patch.object(Path, "write_text", side_effect=OSError("locked"))
    with caplog.at_level(logging.WARNING, logger="infra.riptheca_logging"):
        clear_logs(tmp_path)
    assert any(
        "Cannot clear log" in record.getMessage() for record in caplog.records
    )
