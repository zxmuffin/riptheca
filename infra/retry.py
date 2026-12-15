"""Retry helpers: transient HTTP error detection and exponential-backoff retry_call."""

from __future__ import annotations

import socket
import time
import urllib.error
from typing import Callable, TypeVar

try:  # pragma: no cover - requests is a declared dependency
    import requests
except ImportError:  # pragma: no cover - defensive
    requests = None  # type: ignore[assignment]

T = TypeVar("T")

_TRANSIENT_HTTP_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})


def is_transient_http(exc: BaseException) -> bool:
    """Return True for HTTP/network errors worth retrying.

    Deterministic failures (e.g. HTTP 404) return False so callers do
    not waste retries on them.
    """
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in _TRANSIENT_HTTP_STATUSES
    if isinstance(exc, urllib.error.URLError):
        return True
    if isinstance(exc, (socket.timeout, TimeoutError, ConnectionError)):
        return True
    if requests is not None:
        if isinstance(
            exc,
            (
                requests.exceptions.Timeout,
                requests.exceptions.ConnectionError,
            ),
        ):
            return True
        if isinstance(exc, requests.exceptions.HTTPError):
            response = getattr(exc, "response", None)
            if response is not None:
                return response.status_code in _TRANSIENT_HTTP_STATUSES
    return False


def retry_call(
    func: Callable[[], T],
    *,
    attempts: int = 3,
    base_delay: float = 0.5,
    sleep: Callable[[float], None] | None = None,
    retry_if: Callable[[BaseException], bool] | None = None,
) -> T:
    """Call ``func`` and retry on exceptions with exponential backoff.

    When ``retry_if`` is provided, only exceptions for which
    ``retry_if(exc)`` returns True are retried; others propagate
    immediately.
    """
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    sleeper = sleep if sleep is not None else time.sleep
    predicate = retry_if if retry_if is not None else is_transient_http
    last_exc: BaseException | None = None
    for attempt in range(attempts):
        try:
            return func()
        except Exception as exc:  # noqa: BLE001
            if not predicate(exc):
                raise
            last_exc = exc
            if attempt == attempts - 1:
                raise
            sleeper(base_delay * (2 ** attempt))
    raise last_exc  # pragma: no cover
