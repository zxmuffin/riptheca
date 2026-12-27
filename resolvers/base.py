"""Shared helpers for URL resolvers."""

from __future__ import annotations

import re
from typing import Optional, Tuple

from core.models import AudioFormat, DownloadMode, VideoQuality

# Matches a trailing music-video suffix such as "(Official Video)", "[Official Music
# Video]", "- Remastered". Applied repeatedly until the title stabilises.
_SUFFIX_RE = re.compile(
    r"\s*[\(\[\-]\s*"
    r"(?:official|music|lyric|lyrics|video|audio|hd|hq|4k|full|remaster(?:ed)?|explicit)"
    r"(?:\s+(?:video|audio|music|lyric|lyrics))*"
    r"\s*[\)\]]?\s*$",
    re.IGNORECASE,
)


def make_quality(
    mode: DownloadMode, quality: str
) -> Tuple[Optional[AudioFormat], Optional[VideoQuality]]:
    """Map a requested quality string to (audio_format, video_quality).

    Invalid values fall back to MP3 for audio and BEST for video.
    """
    if mode == DownloadMode.AUDIO:
        try:
            return AudioFormat(quality), None
        except ValueError:
            return AudioFormat.MP3, None
    try:
        return None, VideoQuality(quality)
    except ValueError:
        return None, VideoQuality.BEST


def clean_music_title(title: str) -> str:
    """Strip trailing music-video suffixes from a title.

    Pure transformation: gating by videoType (OMV/UGC) is the caller's
    responsibility (YTMusicResolver), not this function's.
    """
    if not title:
        return title
    original = title
    prev = None
    while prev != title:
        prev = title
        title = _SUFFIX_RE.sub("", title).strip()
    return title or original
