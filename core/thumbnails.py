"""Pure thumbnail URL selection shared by resolvers."""

from __future__ import annotations


def pick_thumbnail(source: dict | None) -> str | None:
    """Return the best thumbnail URL from a yt-dlp/ytmusicapi node.

    Prefers a direct ``thumbnail`` string (yt-dlp); falls back to
    the last (largest) entry of ``thumbnails``. Additive superset:
    ytmusicapi nodes never carry ``thumbnail``, so YTMusic
    behaviour is unchanged.
    """
    if not source:
        return None
    direct = source.get("thumbnail")
    if isinstance(direct, str) and direct:
        return direct
    for thumb in reversed(source.get("thumbnails") or []):
        if isinstance(thumb, dict) and thumb.get("url"):
            return thumb["url"]
    return None
