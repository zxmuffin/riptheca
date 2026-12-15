"""Single-instance lock and silent focus handoff."""

from __future__ import annotations

import ctypes
import struct
import sys
from unittest import mock

import pytest

from infra import single_instance as si


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setattr(si, "_mutex_handle", None)
    monkeypatch.setattr(si, "_event_handle", None)
    monkeypatch.setattr(si, "_watch_thread", None)


def test_acquire_non_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert si.acquire() is True


def test_acquire_without_handle(monkeypatch):
    kernel32 = mock.MagicMock()
    kernel32.CreateMutexW.return_value = None
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        si.ctypes,
        "WinDLL",
        mock.MagicMock(return_value=kernel32),
        raising=False,
    )

    assert si.acquire() is False


def test_acquire_second_instance_closes_handle(monkeypatch):
    kernel32 = mock.MagicMock()
    kernel32.CreateMutexW.return_value = 999
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        si.ctypes,
        "WinDLL",
        mock.MagicMock(return_value=kernel32),
        raising=False,
    )
    monkeypatch.setattr(
        si.ctypes, "get_last_error", lambda: 183, raising=False
    )

    assert si.acquire() is False
    kernel32.CloseHandle.assert_called_once_with(999)
    assert si._mutex_handle is None


def test_acquire_publishes_pid(monkeypatch):
    kernel32 = mock.MagicMock()
    kernel32.CreateMutexW.return_value = 12345
    kernel32.CreateEventW.return_value = 777
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        si.ctypes,
        "WinDLL",
        mock.MagicMock(return_value=kernel32),
        raising=False,
    )
    monkeypatch.setattr(
        si.ctypes, "get_last_error", lambda: 0, raising=False
    )
    published = []
    monkeypatch.setattr(si, "_write_pid", published.append)

    assert si.acquire() is True
    assert si._mutex_handle == 12345
    assert si._event_handle == 777
    assert published == [si.os.getpid()]


def test_request_focus_signals_event(monkeypatch):
    kernel32 = mock.MagicMock()
    kernel32.OpenEventW.return_value = 5
    kernel32.SetEvent.return_value = 1
    windll = mock.MagicMock(kernel32=kernel32)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(si.ctypes, "windll", windll, raising=False)
    monkeypatch.setattr(si, "_read_pid", lambda: 4242)

    assert si.request_focus() is True
    windll.user32.AllowSetForegroundWindow.assert_called_once_with(
        4242
    )
    kernel32.SetEvent.assert_called_once_with(5)
    kernel32.CloseHandle.assert_called_once_with(5)


def test_request_focus_falls_back_to_title(monkeypatch):
    kernel32 = mock.MagicMock()
    kernel32.OpenEventW.return_value = None
    windll = mock.MagicMock(kernel32=kernel32)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(si.ctypes, "windll", windll, raising=False)
    monkeypatch.setattr(si, "_read_pid", lambda: None)
    fallback = mock.Mock(return_value=True)
    monkeypatch.setattr(si, "focus_window_by_title", fallback)
    monkeypatch.setattr(si, "_SIGNAL_ATTEMPTS", 1)
    monkeypatch.setattr(si.time, "sleep", mock.Mock())

    assert si.request_focus() is True
    fallback.assert_called_once_with()


def test_focus_own_window_off_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert si.focus_own_window() is False


def test_watcher_noop_without_event(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")

    si.start_focus_watcher()

    assert si._watch_thread is None


def test_pid_roundtrip_through_shared_memory(monkeypatch):
    buffer = ctypes.create_string_buffer(8)
    view = ctypes.cast(buffer, ctypes.c_void_p).value
    kernel32 = mock.MagicMock()
    kernel32.CreateFileMappingW.return_value = 1
    kernel32.OpenFileMappingW.return_value = 2
    kernel32.MapViewOfFile.return_value = view
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        si.ctypes,
        "windll",
        mock.MagicMock(kernel32=kernel32),
        raising=False,
    )

    si._write_pid(4242)

    assert si._read_pid() == 4242
    assert si._mapping_handle == 1
    kernel32.UnmapViewOfFile.assert_called_once_with(view)


def test_read_pid_rejects_foreign_schema(monkeypatch):
    buffer = ctypes.create_string_buffer(8)
    ctypes.memmove(
        buffer, struct.pack("<II", 4242, 99), 8
    )
    view = ctypes.cast(buffer, ctypes.c_void_p).value
    kernel32 = mock.MagicMock()
    kernel32.OpenFileMappingW.return_value = 2
    kernel32.MapViewOfFile.return_value = view
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        si.ctypes,
        "windll",
        mock.MagicMock(kernel32=kernel32),
        raising=False,
    )

    assert si._read_pid() is None
