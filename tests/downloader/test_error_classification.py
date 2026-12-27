"""Classification of yt-dlp failure tails (403 vs delivery errors)."""

from __future__ import annotations

from core.failures import FailureCategory
from downloader.ytdlp_downloader import (
    YTDLPDownloader,
    _FormatUnavailableError,
    _RetryableDownloadError,
)

PO_TOKEN_WARNING = (
    "WARNING: [youtube] aqO7h9ciAX0: web_music client https formats "
    "require a GVS PO Token which was not provided. They will be "
    "skipped as they may yield HTTP Error 403."
)
ZERO_BYTES_TAIL = (
    PO_TOKEN_WARNING
    + "\n[download] Got error: 0 bytes read, 10169409 more "
    "expected. Giving up after 3 retries\n"
    + "ERROR: [download] Got error: 0 bytes read, 10169409 more "
    "expected"
)


def test_po_token_warning_tail_is_network_not_403():
    downloader = YTDLPDownloader()
    exc = downloader._classify_error(
        ZERO_BYTES_TAIL.lower(),
        "ERROR: [download] Got error: 0 bytes read",
        1,
        "https://music.youtube.com/watch?v=aqO7h9ciAX0",
    )
    assert isinstance(exc, _RetryableDownloadError)
    assert exc.category is FailureCategory.NETWORK


def test_po_token_warning_alone_is_not_retryable_403():
    downloader = YTDLPDownloader()
    exc = downloader._classify_error(
        PO_TOKEN_WARNING.lower(), PO_TOKEN_WARNING, 1, "https://x"
    )
    assert not isinstance(exc, _RetryableDownloadError)


def test_bare_403_number_is_not_http_403():
    downloader = YTDLPDownloader()
    exc = downloader._classify_error(
        "error: [download] got error: 0 bytes read, 4031234 more "
        "expected",
        "ERROR: [download] Got error: 0 bytes read",
        1,
        "https://x",
    )
    assert exc.category is not FailureCategory.HTTP_403


def test_real_http_403_is_still_classified():
    downloader = YTDLPDownloader()
    exc = downloader._classify_error(
        "error: unable to download video data: "
        "http error 403: forbidden",
        "ERROR: unable to download video data: HTTP Error 403: "
        "Forbidden",
        1,
        "https://x",
    )
    assert isinstance(exc, _RetryableDownloadError)
    assert exc.category is FailureCategory.HTTP_403


def test_missing_fragment_is_network():
    downloader = YTDLPDownloader()
    stderr = (
        "error: did not get any data blocks\n"
        "[download] fragment not found; Skipping fragment 63 ..."
    )
    exc = downloader._classify_error(stderr, "last", 1, "https://x")
    assert isinstance(exc, _RetryableDownloadError)
    assert exc.category is FailureCategory.NETWORK


def test_final_error_line_wins_over_internal_retry():
    downloader = YTDLPDownloader()
    stderr = (
        "error: did not get any data blocks\n"
        "error: requested format is not available"
    )
    exc = downloader._classify_error(stderr, "last", 1, "https://x")
    assert isinstance(exc, _FormatUnavailableError)


def test_rate_limit_marker_on_non_error_line_survives():
    downloader = YTDLPDownloader()
    stderr = "error: read timed out\nrate-limited by youtube"
    exc = downloader._classify_error(stderr, stderr, 1, "https://x")
    assert exc.category is FailureCategory.RATE_LIMIT
