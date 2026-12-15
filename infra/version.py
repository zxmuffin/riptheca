"""Application version and build date; bump manually at build time."""

from __future__ import annotations

APP_NAME = "Riptheca"
APP_VERSION = "1.0.0"
APP_BUILD_DATE = "2026-12-13"


def version_parts(version: str = APP_VERSION) -> tuple[int, int, int, int]:
    """Return a version as the four integers a Windows resource needs."""
    try:
        parts = [int(part) for part in version.split(".")]
    except ValueError as exc:
        raise ValueError(f"Invalid version: {version!r}") from exc
    if not 1 <= len(parts) <= 4:
        raise ValueError(
            f"Version must have 1-4 numeric parts: {version!r}"
        )
    padded = parts + [0] * (4 - len(parts))
    return padded[0], padded[1], padded[2], padded[3]
