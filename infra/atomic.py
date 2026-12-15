"""Atomic file writes shared by queue, cache and updater writers."""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
from typing import Callable

_REPLACE_ATTEMPTS = 4


def replace_with_retry(
    src: str,
    dst: Path,
    attempts: int = _REPLACE_ATTEMPTS,
    sleep: Callable[[float], None] | None = None,
) -> None:
    """os.replace with backoff on Windows PermissionError (locked file)."""
    sleeper = sleep if sleep is not None else time.sleep
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            sleeper(0.1 * (2 ** attempt))


def write_bytes_atomic(
    path: Path,
    data: bytes,
    attempts: int = _REPLACE_ATTEMPTS,
    sleep: Callable[[float], None] | None = None,
) -> None:
    """Write data to path atomically: unique tmp file + os.replace.

    A unique tmp name keeps concurrent writers (threads or a
    second process) from clobbering each other's staging file;
    the replace is retried because Windows raises
    PermissionError while antivirus or a sync client still
    holds the destination open.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        replace_with_retry(
            tmp_name, path, attempts=attempts, sleep=sleep
        )
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
