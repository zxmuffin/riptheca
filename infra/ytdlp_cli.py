"""Shared yt-dlp CLI argument builders and env helper."""

from __future__ import annotations

import locale
import logging
import os
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from core.interfaces import IConfig
from core.models import DownloadMode
from infra.binaries import binary_name
from infra.config import DEFAULTS, read_int

logger = logging.getLogger(__name__)


def node_available(bin_dir: Path) -> bool:
    """True when the platform ``node`` binary exists in bin_dir."""
    return (bin_dir / binary_name("node")).exists()


def env(bin_dir: Path, *, utf8: bool = True) -> dict:
    """Environment for yt-dlp subprocesses.

    Always puts ``bin/`` first on PATH. ``utf8=True`` additionally sets
    ``PYTHONIOENCODING``/``PYTHONUTF8``. The frozen ``yt-dlp.exe``
    ignores them and writes its ANSI code page instead, so this is not
    a decoder contract: the parent reads raw bytes and detects the
    codec (``decode_child_output`` / ``iter_child_lines``).
    """
    result = os.environ.copy()
    result["PATH"] = (
        str(bin_dir) + os.pathsep + result.get("PATH", "")
    )
    if utf8:
        result["PYTHONIOENCODING"] = "utf-8"
        result["PYTHONUTF8"] = "1"
    return result


# The frozen yt-dlp.exe ignores PYTHONIOENCODING and writes the
# Windows ANSI code page; a real Python runtime writes UTF-8.
ANSI_FALLBACK_CODEC = locale.getpreferredencoding(False)


def decode_child_output(raw: bytes | str) -> str:
    """Decode a whole child stream, whatever codec the child picked.

    UTF-8 is tried first: a cp1251/cp1252 stream is almost never
    valid UTF-8, so the attempt fails instead of passing wrong text
    through. On failure the ANSI code page of the system is used,
    with ``errors="replace"`` only as the last resort.
    """
    if isinstance(raw, str):
        return raw
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode(ANSI_FALLBACK_CODEC, errors="replace")


def iter_child_lines(stream: Iterable[bytes | str]) -> Iterator[str]:
    """Yield decoded lines from a child pipe, one codec per stream.

    The codec is decided by the first non-ASCII line and then kept
    for the rest of the stream, so a cp1251 pair that happens to be
    valid UTF-8 cannot flip the decoder mid-stream. ``str`` items
    pass through for test stubs that feed a text pipe.
    """
    codec = "utf-8"
    for raw_line in stream:
        if isinstance(raw_line, str):
            yield raw_line
            continue
        try:
            yield raw_line.decode(codec)
        except UnicodeDecodeError:
            codec = ANSI_FALLBACK_CODEC
            yield raw_line.decode(codec, errors="replace")


# yt-dlp's own retry counts come from config (ADR 0017): the shipped
# defaults are 2 (extractor) < 3 (file) = 3 (fragment) — the dearest
# attempt gets the smallest limit, because an extractor retry
# re-fetches the webpage/player chain and burns quota while a fragment
# retry is one CDN request.
def retry_args(config: IConfig | None = None) -> list[str]:
    """Return the shared --retries/--fragment-retries/--extractor-retries trio.

    yt-dlp defaults are 10/10/3; the downloader and the resolver both
    pass this trio so a dead CDN edge or a 403-heavy manifest cannot
    spin ten retries per request or per fragment. The counts read
    ``ytdlp_retries`` / ``ytdlp_fragment_retries`` /
    ``ytdlp_extractor_retries`` (ADR 0017).
    """
    return [
        "--retries",
        str(
            read_int(
                config,
                "ytdlp_retries",
                int(DEFAULTS["ytdlp_retries"]),
                minimum=0,
                maximum=10,
            )
        ),
        "--fragment-retries",
        str(
            read_int(
                config,
                "ytdlp_fragment_retries",
                int(DEFAULTS["ytdlp_fragment_retries"]),
                minimum=0,
                maximum=10,
            )
        ),
        "--extractor-retries",
        str(
            read_int(
                config,
                "ytdlp_extractor_retries",
                int(DEFAULTS["ytdlp_extractor_retries"]),
                minimum=0,
                maximum=10,
            )
        ),
    ]


def base_args(
    bin_dir: Path,
    *,
    node_available: Callable[[], bool] | None = None,
) -> list[str]:
    """Return ``--cache-dir`` + ``--remote-components ejs:npm`` (+ node).

    The cache dir is ``<bin_dir.parent>/.cache/ytdlp``, shared by
    the downloader, resolvers and the channelId fallback.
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
    cache_dir = bin_dir.resolve().parent / ".cache" / "ytdlp"
    args: list[str] = [
        "--cache-dir",
        str(cache_dir),
        "--remote-components",
        "ejs:npm",
    ]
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
    if "web_embedded" in client:
        logger.warning(
            "youtube player_client %r contains 'web_embedded' "
            "(SABR-only, m3u8 fragments return 403); using %r",
            client,
            default,
        )
        client = default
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
