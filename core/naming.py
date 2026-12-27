"""Shared naming helpers for sorter and downloader."""

from __future__ import annotations

import hashlib
import re
import unicodedata

DATE_PLACEHOLDER = "0000.00.00"
DATE_PREFIX_PLACEHOLDER = DATE_PLACEHOLDER + " - "

# Win32 caps a full path at 259 characters (MAX_PATH minus the
# terminating NUL). Above that limit a non-long-path-aware process —
# our own Python side and most media players — cannot open the file
# even though it exists on disk.
MAX_PATH_CHARS = 259

# Room kept free for an overwrite suffix such as "_1" ... "_999".
_OVERWRITE_RESERVE = 4

# Highest numeric no_overwrite suffix before switching to a hash tail.
OVERWRITE_INDEX_MAX = 999

# Leading track number or date prefix that must survive truncation.
_KEPT_PREFIX_RE = re.compile(
    r"^(?:\d{2,}\s*-\s*|\d{4}\.\d{2}\.\d{2}\s*-\s*)"
)


def format_date(value: object) -> str:
    """Normalize a raw date value to ``YYYY.MM.DD`` or DATE_PLACEHOLDER.

    Accepts ``None``, 8-digit strings (``"20210810"``), or strings with
    separators (``"2021-10-05"``). Values with fewer than 8 digits yield
    DATE_PLACEHOLDER.
    """
    if not value:
        return DATE_PLACEHOLDER
    text = str(value)
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}.{text[4:6]}.{text[6:8]}"
    digits = re.sub(r"\D", "", text)
    if len(digits) >= 8:
        digits = digits[:8]
        return f"{digits[:4]}.{digits[4:6]}.{digits[6:8]}"
    return DATE_PLACEHOLDER


def date_prefix(value: object) -> str:
    """Return ``"<formatted_date> - "`` ready for a filename prefix."""
    return f"{format_date(value)} - "


def strip_name_prefix(name: object) -> str:
    """Drop a leading track-number or date prefix from a name or stem."""
    return _KEPT_PREFIX_RE.sub("", str(name or ""), count=1)


def match_key(name: object) -> str:
    """Normalize a name or stem for case-insensitive same-tail matching."""
    text = unicodedata.normalize("NFKC", str(name or ""))
    return " ".join(text.casefold().split())


# Leading article moved to the end of a name so that alphabetical
# sorting (Explorer) files "The Toasters" under T instead of under
# "The".
_LEADING_ARTICLES = ("the",)


def move_leading_article_to_end(name: object) -> str:
    """Return ``name`` with a leading English article moved to the end.

    ``"The Toasters"`` -> ``"Toasters, The"``. Only a whole leading
    word followed by a space is moved and the match is
    case-insensitive. A name with no leading article, an already
    moved name, and a name whose remainder is itself an article
    (``"The The"``) are returned unchanged, so the function is
    idempotent.
    """
    text = str(name or "").strip()
    head, sep, tail = text.partition(" ")
    if not sep or not tail:
        return text
    if head.casefold() not in _LEADING_ARTICLES:
        return text
    if tail.casefold() in _LEADING_ARTICLES:
        return text
    return f"{tail}, {head.capitalize()}"


def fit_filename(
    folder, name: str, *, limit: int = MAX_PATH_CHARS
) -> str:
    """Shorten ``name`` so that ``folder/name`` fits ``limit`` chars.

    Keeps the extension and a leading track or date prefix intact and
    trims only the descriptive part, so ``13 - Long Title.opus`` stays
    recognisable. Trailing dots and spaces are stripped because Windows
    silently drops them. Returns ``name`` unchanged when it already
    fits, which makes the function idempotent.
    """
    budget = limit - len(str(folder)) - 1 - _OVERWRITE_RESERVE
    if len(name) <= budget:
        return name
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    suffix = f".{ext}" if dot else ""
    match = _KEPT_PREFIX_RE.match(stem)
    prefix = match.group(0) if match else ""
    body = stem[len(prefix):]
    room = budget - len(prefix) - len(suffix)
    if room >= 1:
        trimmed = body[:room].rstrip(" .")
        return f"{prefix}{trimmed or body[:room]}{suffix}"
    # Not even prefix plus extension fits: keep the extension, trim
    # the prefix when that helps, and drop the descriptive part.
    keep = budget - len(suffix)
    if keep >= 1:
        head = prefix[:keep].rstrip(" .") or prefix[:keep]
        return f"{head}{suffix}"
    digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
    return f"track-{digest}{suffix}"


def titles_differ(resolved: object, actual: object) -> bool:
    """Return True when an actual title contradicts a resolved one.

    Comparison is case-insensitive and containment-based:
    decorations such as "(Official Video)" or a truncated
    suffix must not look like a mismatch, while a genuinely
    different title must. An empty actual title is never a
    mismatch.
    """
    left = str(resolved or "").strip().casefold()
    right = str(actual or "").strip().casefold()
    if not right:
        return False
    return left not in right and right not in left
