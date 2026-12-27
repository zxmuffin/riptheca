"""Hourly download budget (token bucket) and YouTube rate-limit cooldown."""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Optional

from core.failures import FailureCategory
from infra.atomic import write_bytes_atomic

logger = logging.getLogger(__name__)


class RateLimitError(RuntimeError):
    """YouTube announced an account rate limit; retrying will not help."""

    category = FailureCategory.RATE_LIMIT


class PacingBudget:
    """Token bucket for downloads/hour plus a wall-clock cooldown.

    ``set_budget(0)`` disables the bucket; the cooldown still applies.
    ``allow()`` is the single decision point called from DownloadGate.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rate_per_second = 0.0
        self._capacity = 0.0
        self._tokens = 0.0
        self._last_refill = time.monotonic()
        self._block_until = 0.0
        # One-shot manual probe: allows a single start while blocked.
        self._probe_ready = False

    def set_budget(
        self, downloads_per_hour: int, burst_minutes: float = 10.0
    ) -> None:
        """Set the hourly rate and the burst as minutes of that budget."""
        with self._lock:
            if downloads_per_hour <= 0:
                self._rate_per_second = 0.0
                self._capacity = 0.0
                self._tokens = 0.0
            else:
                self._rate_per_second = downloads_per_hour / 3600.0
                self._capacity = max(
                    1.0, downloads_per_hour * burst_minutes / 60.0
                )
                self._tokens = self._capacity
            self._last_refill = time.monotonic()

    def restore(
        self, tokens: float, elapsed: float, block_until: float
    ) -> None:
        """Seed from a persisted snapshot: elapsed seconds since its ts."""
        with self._lock:
            self._block_until = max(self._block_until, block_until)
            if self._rate_per_second <= 0.0:
                return
            self._tokens = min(
                self._capacity,
                max(0.0, tokens)
                + max(0.0, elapsed) * self._rate_per_second,
            )
            self._last_refill = time.monotonic()

    def allow(self) -> bool:
        """True and consume a token when a start is allowed right now."""
        with self._lock:
            now = time.monotonic()
            elapsed = max(0.0, now - self._last_refill)
            self._last_refill = now
            if self._rate_per_second > 0.0:
                self._tokens = min(
                    self._capacity,
                    self._tokens + elapsed * self._rate_per_second,
                )
            if time.time() < self._block_until:
                if self._probe_ready:
                    self._probe_ready = False
                    return True
                return False
            if self._rate_per_second > 0.0:
                if self._tokens < 1.0:
                    return False
                self._tokens -= 1.0
            return True

    def rate_limit_hit(self, cooldown_seconds: float) -> float:
        """Drain the bucket and block new starts; return the deadline."""
        with self._lock:
            self._tokens = 0.0
            self._last_refill = time.monotonic()
            deadline = time.time() + cooldown_seconds
            self._block_until = max(self._block_until, deadline)
            return self._block_until

    def soft_block(self, cooldown_seconds: float) -> float:
        """Block new starts for a short period without draining tokens."""
        with self._lock:
            deadline = time.time() + cooldown_seconds
            self._block_until = max(self._block_until, deadline)
            return self._block_until

    def is_blocked(self) -> bool:
        with self._lock:
            return time.time() < self._block_until

    def block_until(self) -> float:
        with self._lock:
            return self._block_until

    def tokens(self) -> float:
        with self._lock:
            return self._tokens

    def capacity(self) -> float:
        with self._lock:
            return self._capacity

    def arm_probe(self) -> bool:
        """Allow exactly one start while blocked; False if nothing to probe."""
        with self._lock:
            if time.time() >= self._block_until or self._probe_ready:
                return False
            self._probe_ready = True
            return True

    def clear_block(self) -> None:
        """Lift the cooldown (a successful download resets the breaker)."""
        with self._lock:
            self._block_until = 0.0
            self._probe_ready = False


def save_state(path: Path, tokens: float, block_until: float) -> None:
    """Persist the bucket and the cooldown; I/O errors only log."""
    payload = json.dumps(
        {
            "tokens": round(tokens, 3),
            "ts": time.time(),
            "block_until": block_until,
        }
    ).encode("utf-8")
    try:
        write_bytes_atomic(path, payload)
    except OSError as exc:  # noqa: BLE001
        logger.warning("pacing state not saved: %s", exc)


def load_state(path: Path) -> Optional[tuple[float, float, float]]:
    """Return (tokens, elapsed_since_ts, block_until) or None."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        tokens = float(data["tokens"])
        elapsed = max(0.0, time.time() - float(data["ts"]))
        block_until = float(data.get("block_until", 0.0))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return tokens, elapsed, block_until
