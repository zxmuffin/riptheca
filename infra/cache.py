"""Generic namespace-based JSON disk cache with TTL."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

logger = logging.getLogger(__name__)


class DiskCache:
    """Persist JSON values under ``base_dir/namespace`` with a TTL.

    Each key maps to ``<base_dir>/<namespace>/<key>.json`` whose
    payload is ``{"ts": <unix float>, "value": <data>}``.
    ``ttl_seconds`` semantics: ``None`` — never expires (internal
    sentinel), ``0`` — disabled (reads return ``None``, writes are
    no-ops), ``> 0`` — lifetime in seconds.
    """

    def __init__(
        self,
        base_dir: Path,
        namespace: str,
        ttl_seconds: int | None = None,
    ) -> None:
        self.base_dir = Path(base_dir)
        self.namespace = namespace
        self.ttl_seconds = (
            None if ttl_seconds is None else int(ttl_seconds)
        )
        self._dir = self.base_dir / namespace

    @property
    def disabled(self) -> bool:
        """Return True when the cache is disabled (``ttl_seconds <= 0``)."""
        return self.ttl_seconds is not None and self.ttl_seconds <= 0

    def _path(self, key: str) -> Path:
        # Percent-encode anything outside the filename-safe set so
        # distinct keys (e.g. "a/b" vs "a_b") never collide.
        safe = quote(str(key), safe="")
        return self._dir / f"{safe}.json"

    def get(self, key: str) -> Any | None:
        """Return cached value; None on miss/expiry/corruption.

        A read ``OSError`` (transient lock, antivirus, sync client)
        is a plain miss: the file is left in place so a lock cannot
        delete a valid entry. Only unparsable content is
        invalidated. A disabled cache (``ttl_seconds <= 0``) never
        returns a value.
        """
        if self.disabled:
            return None
        path = self._path(key)
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError:
            return None
        try:
            payload = json.loads(raw)
            ts = float(payload["ts"])
            value = payload["value"]
        except (ValueError, KeyError, TypeError):
            self.invalidate(key)
            return None
        if self.ttl_seconds is not None:
            if time.time() - ts > self.ttl_seconds:
                self.invalidate(key)
                return None
        return value

    def set(self, key: str, value: Any) -> None:
        """Atomically write ``value`` under ``key`` (fail-loud).

        A disabled cache (``ttl_seconds <= 0``) ignores writes.
        """
        if self.disabled:
            return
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

    def cleanup(self, max_age_days: float | None = None) -> None:
        """Remove non-recursive ``*.json`` older than the cutoff.

        ``None`` derives the cutoff from this cache's
        ``ttl_seconds``; a disabled or never-expiring cache keeps
        its entries (explicit ``max_age_days`` still applies, except
        for a disabled cache).
        """
        if self.disabled:
            return
        if max_age_days is None:
            if self.ttl_seconds is None:
                return
            days = self.ttl_seconds / 86400.0
        else:
            days = float(max_age_days)
        if days <= 0:
            return
        cutoff = time.time() - days * 86400
        if not self._dir.is_dir():
            return
        for path in self._dir.glob("*.json"):
            try:
                payload = json.loads(
                    path.read_text(encoding="utf-8")
                )
                ts = float(payload.get("ts", 0))
            except OSError:
                continue
            except (ValueError, TypeError):
                path.unlink(missing_ok=True)
                continue
            if ts < cutoff:
                path.unlink(missing_ok=True)


class CacheStats:
    """Thread-safe per-namespace L1/L2/miss counters for cache audits."""

    _OUTCOMES = ("l1", "l2", "miss")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, dict[str, int]] = {}

    def record(self, namespace: str, outcome: str) -> None:
        """Count one lookup outcome: ``l1``, ``l2`` or ``miss``."""
        if outcome not in self._OUTCOMES:
            raise ValueError(
                f"unknown cache outcome: {outcome}"
            )
        with self._lock:
            bucket = self._counters.setdefault(
                namespace,
                {key: 0 for key in self._OUTCOMES},
            )
            bucket[outcome] += 1

    def snapshot(self) -> dict[str, dict[str, int]]:
        """Return a copy of the per-namespace counters."""
        with self._lock:
            return {
                namespace: dict(bucket)
                for namespace, bucket in (
                    self._counters.items()
                )
            }

    def totals(self) -> dict[str, float]:
        """Return summed counters and the overall hit rate."""
        snapshot = self.snapshot()
        l1 = sum(
            bucket["l1"] for bucket in snapshot.values()
        )
        l2 = sum(
            bucket["l2"] for bucket in snapshot.values()
        )
        miss = sum(
            bucket["miss"] for bucket in snapshot.values()
        )
        lookups = l1 + l2 + miss
        return {
            "l1": float(l1),
            "l2": float(l2),
            "miss": float(miss),
            "hit_rate": (
                (l1 + l2) / lookups if lookups else 0.0
            ),
        }
