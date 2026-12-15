"""Single-instance lock with a silent focus handoff.

The first process owns a named mutex and waits on a named
event; a second launch signals that event, grants the owner
foreground rights and exits quietly. Mutex ownership is the
authority - the pid file is only a hint so the newcomer knows
whom to hand the right to.

Every function is best-effort and never raises: a missing
Win32 symbol, a stale pid file or a refused focus degrades to
silence.
"""

from __future__ import annotations

import ctypes
import os
import struct
import sys
import threading
import time

from infra.version import APP_NAME

MUTEX_NAME = "Global\\Riptheca_App_Mutex_v1"
EVENT_NAME = "Local\\Riptheca_Focus_Event_v1"
SHARED_MEMORY_NAME = "Local\\Riptheca_Instance_v1"
WINDOW_TITLE_PREFIX = APP_NAME

_SHM_SIZE = 8
_SHM_SCHEMA = 1
_FILE_MAP_WRITE = 0x0002
_FILE_MAP_READ = 0x0004
_ERROR_ALREADY_EXISTS = 183
_SW_RESTORE = 9
_WAIT_OBJECT_0 = 0
_EVENT_MODIFY_STATE = 0x0002
_SIGNAL_ATTEMPTS = 3
_SIGNAL_INTERVAL = 0.1

_mutex_handle = None
_event_handle = None
_mapping_handle = None
_mapping_view = None
_watch_thread: threading.Thread | None = None


def acquire() -> bool:
    """Claim the instance lock; False when another owns it."""
    global _mutex_handle, _event_handle
    if sys.platform != "win32":
        return True
    try:
        kernel32 = ctypes.WinDLL(
            "kernel32", use_last_error=True
        )
        handle = kernel32.CreateMutexW(
            None, True, MUTEX_NAME
        )
        if not handle:
            return False
        if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        _mutex_handle = handle
        _event_handle = kernel32.CreateEventW(
            None, False, False, EVENT_NAME
        )
        _write_pid(os.getpid())
        return True
    except Exception:  # noqa: BLE001 - lock is best effort
        return True


def request_focus() -> bool:
    """Ask the running instance to come forward."""
    if sys.platform != "win32":
        return False
    pid = _read_pid()
    if pid is not None:
        try:
            ctypes.windll.user32.AllowSetForegroundWindow(pid)
        except Exception:  # noqa: BLE001
            pass
    for _ in range(_SIGNAL_ATTEMPTS):
        if _signal():
            return True
        time.sleep(_SIGNAL_INTERVAL)
    return focus_window_by_title()


def focus_own_window() -> bool:
    """Restore and foreground this process's console window."""
    if sys.platform != "win32":
        return False
    try:
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if not hwnd:
            return False
        user32 = ctypes.windll.user32
        user32.ShowWindow(hwnd, _SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
        return True
    except Exception:  # noqa: BLE001
        return False


def focus_window_by_title(
    prefix: str = WINDOW_TITLE_PREFIX,
) -> bool:
    """Fallback: foreground the window titled with prefix."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        found: list[int] = []

        def _visit(hwnd, _lparam):
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            if buffer.value.startswith(prefix):
                found.append(hwnd)
                return False
            return True

        callback = ctypes.WINFUNCTYPE(
            ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p
        )(_visit)
        user32.EnumWindows(callback, 0)
        if not found:
            return False
        hwnd = found[0]
        user32.ShowWindow(hwnd, _SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:  # noqa: BLE001
        return False


def start_focus_watcher(
    on_focus=None,
    stop_event: threading.Event | None = None,
) -> None:
    """Bring this window forward when a second launch signals."""
    global _watch_thread
    if sys.platform != "win32" or _event_handle is None:
        return
    if _watch_thread is not None and _watch_thread.is_alive():
        return
    handler = on_focus or focus_own_window

    def _loop() -> None:
        kernel32 = ctypes.windll.kernel32
        while stop_event is None or not stop_event.is_set():
            try:
                result = kernel32.WaitForSingleObject(
                    _event_handle, 500
                )
            except Exception:  # noqa: BLE001
                return
            if result == _WAIT_OBJECT_0:
                handler()

    _watch_thread = threading.Thread(
        target=_loop, name="riptheca-focus", daemon=True
    )
    _watch_thread.start()


def _signal() -> bool:
    if sys.platform != "win32":
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenEventW(
            _EVENT_MODIFY_STATE, False, EVENT_NAME
        )
        if not handle:
            return False
        try:
            return bool(kernel32.SetEvent(handle))
        finally:
            kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        return False


def _kernel32():
    """kernel32 with pointer prototypes fixed for 64-bit builds."""
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateFileMappingW.restype = ctypes.c_void_p
    kernel32.OpenFileMappingW.restype = ctypes.c_void_p
    kernel32.MapViewOfFile.restype = ctypes.c_void_p
    return kernel32


def _write_pid(pid: int) -> None:
    """Publish pid + schema into shared memory (best effort)."""
    global _mapping_handle, _mapping_view
    if sys.platform != "win32":
        return
    try:
        kernel32 = _kernel32()
        handle = kernel32.CreateFileMappingW(
            ctypes.c_void_p(-1),
            None,
            _FILE_MAP_WRITE,
            0,
            _SHM_SIZE,
            SHARED_MEMORY_NAME,
        )
        if not handle:
            return
        view = kernel32.MapViewOfFile(
            handle, _FILE_MAP_WRITE, 0, 0, _SHM_SIZE
        )
        if not view:
            kernel32.CloseHandle(handle)
            return
        payload = struct.pack("<II", pid, _SHM_SCHEMA)
        ctypes.memmove(view, payload, _SHM_SIZE)
        _mapping_handle = handle
        _mapping_view = view
    except Exception:  # noqa: BLE001 - handshake is best effort
        pass


def _read_pid() -> int | None:
    """Read the owner pid from shared memory, None when absent."""
    if sys.platform != "win32":
        return None
    try:
        kernel32 = _kernel32()
        handle = kernel32.OpenFileMappingW(
            _FILE_MAP_READ, False, SHARED_MEMORY_NAME
        )
        if not handle:
            return None
        try:
            view = kernel32.MapViewOfFile(
                handle, _FILE_MAP_READ, 0, 0, _SHM_SIZE
            )
            if not view:
                return None
            try:
                raw = ctypes.string_at(view, _SHM_SIZE)
            finally:
                kernel32.UnmapViewOfFile(view)
        finally:
            kernel32.CloseHandle(handle)
        pid, schema = struct.unpack("<II", raw)
        if schema != _SHM_SCHEMA or pid <= 0:
            return None
        return pid
    except Exception:  # noqa: BLE001
        return None
