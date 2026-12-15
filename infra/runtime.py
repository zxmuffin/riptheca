"""Runtime paths for frozen (PyInstaller onefile) and dev execution."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path


def app_dir() -> Path:
    """Directory next to the exe (frozen) or project root (dev)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


def bundle_dir() -> Path:
    """Directory with bundled resources (onefile: _MEIPASS)."""
    return Path(getattr(sys, "_MEIPASS", app_dir()))


_EXCLUDE_PATTERNS = (".gitkeep", "*.pyc", "__pycache__", "*.pyo")


def bootstrap_resources() -> None:
    """First-run: copy extensions/ and README.md next to exe if missing."""
    target = app_dir()
    source = bundle_dir()
    src_ext = source / "extensions"
    dst_ext = target / "extensions"
    if src_ext.exists() and not dst_ext.exists():
        shutil.copytree(
            src_ext,
            dst_ext,
            ignore=shutil.ignore_patterns(*_EXCLUDE_PATTERNS),
        )
    src_readme = source / "README.md"
    dst_readme = target / "README.md"
    if src_readme.exists() and not dst_readme.exists():
        shutil.copy2(src_readme, dst_readme)
