"""Exception hierarchy for Riptheca."""

from __future__ import annotations


class RipthecaError(Exception):
    """Base for all Riptheca errors."""


class ThumbnailProcessingError(RipthecaError):
    """Raised when an image cannot be decoded, converted or cropped."""
