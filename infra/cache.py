"""Generic namespace-based JSON disk cache with TTL."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

logger = logging.getLogger(__name__)


class DiskCache:
    """Persist JSON values under ``base_dir/namespace`` with a TTL.

    Each key maps to ``<base_dir>/<namespace>/<key>.json`` whose
    payload is ``{"ts": <unix float>, "value": <data>}``.
    ``ttl_seconds <= 0`` means "never expires".
    """

    def __init__(
        self,
        base_dir: Path,
        namespace: str,
        ttl_seconds: int = 0,
    ) -> None:
        self.base_dir = Path(base_dir)
        self.namespace = namespace
        self.ttl_seconds = int(ttl_seconds)
        self._dir = self.base_dir / namespace

    def _path(self, key: str) -> Path:
        # Percent-encode anything outside the filename-safe set so
        # distinct keys (e.g. "a/b" vs "a_b") never collide.
        safe = quote(str(key), safe="")
        return self._dir / f"{safe}.json"

    def get(self, key: str) -> Any | None:
        """Return cached value; None on miss/expiry/corruption."""
        path = self._path(key)
        try:
            raw = path.read_text(encoding="utf-8")
            payload = json.loads(raw)
            ts = float(payload["ts"])
            value = payload["value"]
        except (OSError, ValueError, KeyError, TypeError):
            self.invalidate(key)
            return None
        if self.ttl_seconds > 0:
            if time.time() - ts > self.ttl_seconds:
                self.invalidate(key)
                return None
        return value

    def set(self, key: str, value: Any) -> None:
        """Atomically write ``value`` under ``key`` (fail-loud)."""
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(
                fd, "w", encoding="utf-8", newline="\n"
            ) as handle:
                json.dump(
                    {"ts": time.time(), "value": value}, handle
                )
            os.replace(tmp_name, path)
        except OSError:
            Path(tmp_name).unlink(missing_ok=True)
            raise

    def invalidate(self, key: str) -> None:
        """Drop a single key; missing file is not an error."""
        self._path(key).unlink(missing_ok=True)

    def cleanup(self, max_age_days: int = 30) -> None:
        """Remove non-recursive ``*.json`` older than the cutoff."""
        if max_age_days <= 0:
            return
        cutoff = time.time() - max_age_days * 86400
        if not self._dir.is_dir():
            return
        for path in self._dir.glob("*.json"):
            try:
                payload = json.loads(
                    path.read_text(encoding="utf-8")
                )
                ts = float(payload.get("ts", 0))
            except (OSError, ValueError, TypeError):
                path.unlink(missing_ok=True)
                continue
            if ts < cutoff:
                path.unlink(missing_ok=True)
