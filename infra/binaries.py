"""Platform-aware executable name helper; the single source of `.exe` suffixes."""

from __future__ import annotations

import sys


def binary_name(base: str) -> str:
    """Return the platform-specific executable file name."""
    return f"{base}.exe" if sys.platform == "win32" else base
