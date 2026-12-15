"""Shared yt-dlp CLI argument builders and env helper."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from core.interfaces import IConfig
from core.models import DownloadMode
from infra.binaries import binary_name


def node_available(bin_dir: Path) -> bool:
    """True when the platform ``node`` binary exists in bin_dir."""
    return (bin_dir / binary_name("node")).exists()


def env(bin_dir: Path, *, utf8: bool = True) -> dict:
    """Environment for yt-dlp subprocesses.

    Always puts ``bin/`` first on PATH. ``utf8=True`` additionally
    forces UTF-8 stdio (downloader prints non-ASCII titles);
    resolvers pass ``utf8=False`` to keep the PATH-only contract.
    """
    result = os.environ.copy()
    result["PATH"] = (
        str(bin_dir) + os.pathsep + result.get("PATH", "")
    )
    if utf8:
        result["PYTHONIOENCODING"] = "utf-8"
        result["PYTHONUTF8"] = "1"
    return result


def base_args(
    bin_dir: Path,
    *,
    node_available: Callable[[], bool] | None = None,
) -> list[str]:
    """Return ``--remote-components ejs:npm`` (+ ``--js-runtime node``).

    ``node_available`` lets callers override the existence probe
    (the downloader passes its instance method so tests can patch
    it). ``--no-warnings`` is intentionally NOT included: the
    downloader dropped it because its SABR/PO-token/JS warnings
    are the only trail explaining an empty format list; resolvers
    still add the flag themselves.
    """
    if node_available is not None:
        has_node = node_available()
    else:
        has_node = (bin_dir / binary_name("node")).exists()
    args: list[str] = ["--remote-components", "ejs:npm"]
    if has_node:
        args += ["--js-runtime", "node"]
    return args


def client_args(
    config: IConfig | None,
    mode: DownloadMode | None = None,
    *,
    default: str = "default",
) -> list[str]:
    """Return ``--extractor-args youtube:player_client=...``.

    ``config=None`` falls back to ``default``, which mirrors
    ``DEFAULTS["youtube_client"]`` = ``"default"``: web_embedded is
    served SABR-only and visionos is skipped whenever cookies are on.
    ``mode`` picks ``youtube_audio_client`` / ``youtube_video_client``
    when set, otherwise falls back to ``youtube_client``.
    """
    if config is None:
        client = default
    else:
        client = config.get("youtube_client") or default
        if mode == DownloadMode.AUDIO:
            client = config.get("youtube_audio_client") or client
        elif mode == DownloadMode.VIDEO:
            client = config.get("youtube_video_client") or client
    return ["--extractor-args", f"youtube:player_client={client}"]


def cookie_args(config: IConfig | None) -> list[str]:
    """Return ``--cookies-from-browser`` or ``--cookies`` flags."""
    if config is None:
        return []
    source = config.get("ytdlp_cookies_source")
    if source == "browser":
        browser = config.get("ytdlp_cookies_browser")
        if browser:
            return ["--cookies-from-browser", str(browser)]
    elif source == "file":
        cookies_file = config.get("ytdlp_cookies_file")
        if cookies_file:
            return ["--cookies", str(cookies_file)]
    return []


def cookies_source_missing(config: IConfig | None) -> bool:
    """True when config selects no cookie source at all.

    Misconfiguration — source set but its companion field empty or the
    value invalid — is reported by ``ConfigManager._validate_semantics``.
    """
    if config is None:
        return False
    return not str(config.get("ytdlp_cookies_source") or "").strip()
