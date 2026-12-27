"""Thread-safe JSON queue of failed jobs (retry_candidates.json)."""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime as _dt
from pathlib import Path

from core.failures import FailureCategory
from core.models import DownloadJob
from infra.atomic import replace_with_retry, write_bytes_atomic

logger = logging.getLogger("riptheca.console")

# Read states returned by RetryQueue._read_raw().
_QUEUE_OK = "ok"
_QUEUE_MISSING = "missing"
_QUEUE_CORRUPT = "corrupt"
_QUEUE_UNAVAILABLE = "unavailable"

# save() result when the queue could not be written at all.
_WRITE_FAILED = -1


def _category_name(value) -> str:
    """Persist a category as its enum value, tolerating strings."""
    return str(getattr(value, "value", value))


def _load_category(raw) -> FailureCategory:
    """Read a stored category, falling back to UNKNOWN."""
    try:
        return FailureCategory(str(raw))
    except ValueError:
        return FailureCategory.UNKNOWN


def _retry_key(job_dump: dict) -> tuple:
    """Dedup key: url, mode, quality, artist, album, type, filter."""
    quality = (
        job_dump.get("video_quality")
        or job_dump.get("audio_format")
        or ""
    )
    return (
        str(job_dump.get("url", "")),
        str(job_dump.get("mode", "")),
        str(quality),
        str(job_dump.get("context_artist") or ""),
        str(job_dump.get("album") or ""),
        str(job_dump.get("release_type") or ""),
        str(job_dump.get("release_filter") or ""),
    )


def _is_track_url(url: str) -> bool:
    """True unless url is a known non-track channel/playlist/browse."""
    low = url.lower()
    markers = (
        "browse/",
        "/channel/",
        "/playlist?",
        "/user/",
        "/c/",
        "/@",
    )
    return not any(marker in low for marker in markers)


class RetryQueue:
    """Thread-safe JSON queue of failed jobs (retry_candidates.json)."""

    def __init__(self, path_provider) -> None:
        self._path_provider = path_provider
        self._lock = threading.RLock()

    def _path(self) -> Path:
        return Path(self._path_provider())

    def _read_raw(self) -> tuple[str, list]:
        """Read the queue file; return (state, raw records).

        States:
            "missing"     - file does not exist yet (fresh queue)
            "ok"          - parsed into a list (may be empty)
            "corrupt"     - file exists but is not a JSON list
            "unavailable" - file exists but cannot be read (OSError)

        "corrupt" and "unavailable" are kept apart on purpose: a
        transient lock (OneDrive sync, antivirus) must not be
        mistaken for damage, or a healthy queue would be moved
        aside and silently replaced by an empty one.
        """
        path = self._path()
        if not path.exists():
            return _QUEUE_MISSING, []
        with self._lock:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
            except ValueError:
                return _QUEUE_CORRUPT, []
            except OSError:
                return _QUEUE_UNAVAILABLE, []
        if not isinstance(raw, list):
            return _QUEUE_CORRUPT, []
        return _QUEUE_OK, [
            item for item in raw if isinstance(item, dict)
        ]

    def _read_records(self) -> list:
        """Return raw queue records; empty list when missing or corrupt."""
        return self._read_raw()[1]

    def _quarantine(self, path: Path) -> None:
        """Move an unparsable queue aside instead of overwriting it."""
        stamp = _dt.now().strftime("%Y%m%d-%H%M%S")
        target = path.with_name(f"{path.name}.corrupt-{stamp}")
        try:
            replace_with_retry(str(path), target)
        except OSError as exc:  # noqa: BLE001 - best-effort
            logger.warning(
                "Failed to quarantine retry queue: %s", exc
            )
            return
        logger.warning(
            "retry_candidates: corrupt queue moved to %s",
            target.name,
        )

    def load(self, *, suppress_warnings: bool = False) -> list:
        """Validated records; schema-drifted entries dropped.

        A WARNING is logged per dropped entry unless
        suppress_warnings is True.
        """
        loaded = []
        for item in self._read_records():
            payload = item.get("job")
            if not isinstance(payload, dict):
                continue
            try:
                job = DownloadJob.model_validate(payload)
            except Exception as exc:  # noqa: BLE001 - schema drift
                if not suppress_warnings:
                    logger.warning(
                        "retry_candidates: dropped record for %s (%s)",
                        payload.get("url") or "<missing url>",
                        type(exc).__name__,
                    )
                continue
            if not job.resolve_failed and not _is_track_url(job.url):
                if not suppress_warnings:
                    logger.warning(
                        "retry_candidates: dropped non-track URL %s",
                        job.url,
                    )
                continue
            loaded.append(
                {
                    "job": job,
                    "error": str(item.get("error", "")),
                    "failed_at": str(item.get("failed_at", "")),
                    "category": _load_category(
                        item.get(
                            "category",
                            FailureCategory.UNKNOWN.value,
                        )
                    ),
                }
            )
        return loaded

    def save(self, failures) -> int:
        """Atomically merge failed jobs into the queue (deduped).

        Returns the number of newly added records, or -1 when the
        queue could not be read or written. Callers must treat -1
        as "failures were lost", not as "nothing new".

        Failures may be (job, error) or (job, error, category)
        tuples; the category is persisted when present and read back
        as FailureCategory.UNKNOWN when missing.
        """
        path = self._path()
        with self._lock:
            state, records = self._read_raw()
            if state == _QUEUE_UNAVAILABLE:
                logger.warning(
                    "retry_candidates: unreadable, refusing to "
                    "overwrite %s",
                    path,
                )
                return _WRITE_FAILED
            if state == _QUEUE_CORRUPT:
                self._quarantine(path)
                records = []
            seen = {
                _retry_key(r.get("job", {})) for r in records
            }
            added = 0
            for job, error, *_rest in failures:
                dump = job.model_dump(mode="json")
                key = _retry_key(dump)
                if key in seen:
                    continue
                seen.add(key)
                added += 1
                record = {
                    "job": dump,
                    "error": str(error),
                    "failed_at": _dt.now().isoformat(
                        timespec="seconds"
                    ),
                }
                if _rest:
                    record["category"] = _category_name(_rest[0])
                records.append(record)
            try:
                write_bytes_atomic(
                    path,
                    json.dumps(
                        records, ensure_ascii=False, indent=2
                    ).encode("utf-8"),
                )
            except OSError as exc:  # noqa: BLE001 - best-effort
                logger.warning(
                    "Failed to save retry queue: %s", exc
                )
                return _WRITE_FAILED
            return added

    def remove(self, job) -> bool:
        """Remove a job record; True if a record was pruned."""
        path = self._path()
        with self._lock:
            state, records = self._read_raw()
            if state == _QUEUE_UNAVAILABLE:
                logger.warning(
                    "retry_candidates: unreadable, skipping prune "
                    "of %s",
                    path,
                )
                return False
            if state == _QUEUE_CORRUPT:
                self._quarantine(path)
                return False
            if not records:
                return False
            target = _retry_key(job.model_dump(mode="json"))
            kept = [
                record
                for record in records
                if _retry_key(record.get("job", {})) != target
            ]
            if len(kept) == len(records):
                return False
            try:
                write_bytes_atomic(
                    path,
                    json.dumps(
                        kept, ensure_ascii=False, indent=2
                    ).encode("utf-8"),
                )
            except OSError as exc:  # noqa: BLE001 - best-effort
                logger.warning(
                    "Failed to prune retry queue: %s", exc
                )
                return False
            return True

    def clear(self) -> None:
        """Delete the queue file (missing-ok)."""
        path = self._path()
        with self._lock:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:  # noqa: BLE001
                logger.warning(
                    "Failed to clear retry queue: %s", exc
                )
