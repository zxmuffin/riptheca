"""Typed failure categories shared by downloader and server."""

from __future__ import annotations

from enum import Enum


class FailureCategory(str, Enum):
    """Coarse failure taxonomy shared across layers."""

    BOT = "bot"
    HTTP_403 = "http403"
    HTTP_429 = "http429"
    RATE_LIMIT = "rate_limit"
    TIMEOUT = "timeout"
    FORMAT_UNAVAILABLE = "format_unavailable"
    CONVERSION = "conversion"
    POSTPROCESS = "postprocess"
    JS_RUNTIME = "js_runtime"
    BROKEN_FILE = "broken_file"
    NETWORK = "network"
    GEO_BLOCKED = "geo_blocked"
    UNKNOWN = "unknown"
    RESOLVE = "resolve"
