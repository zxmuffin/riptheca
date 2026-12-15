"""Windows-only attention helpers: taskbar flash, title, sound.

Every function is best-effort: it returns False instead of
raising when the platform, console handle, winsound module or
sound file is unavailable, so callers never crash.
"""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

FLASHW_STOP = 0x00000000
FLASHW_CAPTION = 0x00000001
FLASHW_TRAY = 0x00000002
FLASHW_TIMERNOFG = 0x0000000C

_SUCCESS_SOUND_CANDIDATES = (
    "tada.wav",
    "Windows Notify Calendar.wav",
    "Windows Notify System Generic.wav",
    "Windows Ding.wav",
)


class _FLASHWINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("hwnd", ctypes.c_void_p),
        ("dwFlags", ctypes.c_uint),
        ("uCount", ctypes.c_uint),
        ("dwTimeout", ctypes.c_uint),
    ]


def set_console_title(title: str) -> bool:
    """Set the console window caption; False when unavailable."""
    if sys.platform != "win32":
        return False
    try:
        return bool(
            ctypes.windll.kernel32.SetConsoleTitleW(title)
        )
    except Exception:  # noqa: BLE001 - best effort
        return False


def _flash(flags: int) -> bool:
    if sys.platform != "win32":
        return False
    try:
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if not hwnd:
            return False
        info = _FLASHWINFO(
            ctypes.sizeof(_FLASHWINFO), hwnd, flags, 0, 0
        )
        ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))
        return True
    except Exception:  # noqa: BLE001 - best effort
        return False


def flash_taskbar() -> bool:
    """Flash the taskbar button until the window gains focus."""
    return _flash(FLASHW_CAPTION | FLASHW_TRAY | FLASHW_TIMERNOFG)


def stop_flashing() -> bool:
    """Stop an ongoing taskbar flash."""
    return _flash(FLASHW_STOP)


def play_success_sound() -> bool:
    """Play a TADA-family sound, then a system beep, then silence."""
    if sys.platform != "win32":
        return False
    try:
        import winsound
    except Exception:  # noqa: BLE001 - no audio backend
        return False
    media = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Media"
    for name in _SUCCESS_SOUND_CANDIDATES:
        try:
            path = media / name
            if path.is_file():
                winsound.PlaySound(
                    str(path),
                    winsound.SND_FILENAME | winsound.SND_ASYNC,
                )
                return True
        except Exception:  # noqa: BLE001 - try next candidate
            continue
    try:
        winsound.MessageBeep(winsound.MB_ICONASTERISK)
        return True
    except Exception:  # noqa: BLE001 - silent fallback
        return False


def play_attention_sound() -> bool:
    """Play the system Question sound (never the success TADA)."""
    if sys.platform != "win32":
        return False
    try:
        import winsound

        winsound.MessageBeep(winsound.MB_ICONQUESTION)
        return True
    except Exception:  # noqa: BLE001 - silent fallback
        return False
