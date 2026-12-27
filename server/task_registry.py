"""Thread-safe task registry with URL deduplication and TTL cleanup."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_STALE_TIMEOUT_SECONDS = 4200.0


class TaskStatus(str, Enum):
    """Lifecycle state of a download task."""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class TaskRecord:
    """In-memory state of one download task."""

    id: str
    url: str
    mode: str
    quality: str
    release_filter: Optional[str] = None
    status: TaskStatus = TaskStatus.QUEUED
    progress: float = 0.0
    error: Optional[str] = None
    downloaded: List[str] = field(default_factory=list)
    failed_tracks: List[dict] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    last_progress_at: float = field(default_factory=time.time)

    def as_dict(self) -> dict:
        """Serialize public fields (timestamps stay internal)."""
        return {
            "id": self.id,
            "url": self.url,
            "mode": self.mode,
            "quality": self.quality,
            "status": self.status.value,
            "progress": self.progress,
            "error": self.error,
            "downloaded": list(self.downloaded),
            "failed_tracks": list(self.failed_tracks),
            }


class TaskRegistry:
    """Thread-safe registry: dedups active URLs, expires finished tasks."""

    def __init__(
        self,
        ttl_minutes: int = 60,
        stale_timeout_seconds: float = DEFAULT_STALE_TIMEOUT_SECONDS,
        *,
        on_task_failed: Callable[[str], None] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._tasks: Dict[str, TaskRecord] = {}
        self._active_by_key: Dict[Tuple[str, str, str, Optional[str]], str] = {}
        self._ttl_seconds = max(0, ttl_minutes) * 60.0
        self._stale_timeout = max(0.0, stale_timeout_seconds)
        self._on_task_failed = on_task_failed
        # (url, title) -> set of task_ids with a matching failed_track.
        # Maintained on add/remove; TTL-removed tasks stay as stale ids until
        # their key is popped by remove_failed_track (bounded by peak tasks).
        self._failed_track_index: Dict[Tuple[str, str], set[str]] = {}

    @staticmethod
    def _dedup_key(
        url: str, mode: str, quality: str,
        release_filter: Optional[str] = None,
    ) -> Tuple[str, str, str, Optional[str]]:
        """Stable dedup key: url plus the download configuration.

        ``release_filter`` is part of the key (ADR 0018): two requests
        for the same artist with different release types are two tasks.
        """
        return (url, mode.lower(), quality.lower(), release_filter)

    def create(
        self, url: str, mode: str, quality: str,
        release_filter: Optional[str] = None,
    ) -> TaskRecord:
        """Return active task for the config tuple, or create new."""
        with self._lock:
            stale = self._cleanup_expired_locked()
            key = self._dedup_key(url, mode, quality, release_filter)
            existing_id = self._active_by_key.get(key)
            if existing_id and existing_id in self._tasks:
                record = self._tasks[existing_id]
            else:
                task_id = uuid.uuid4().hex
                record = TaskRecord(
                    id=task_id, url=url, mode=mode, quality=quality,
                    release_filter=release_filter,
                )
                self._tasks[task_id] = record
                self._active_by_key[key] = task_id
        self._notify_stale(stale)
        return record

    def get(self, task_id: str) -> Optional[TaskRecord]:
        with self._lock:
            stale = self._cleanup_expired_locked()
            record = self._tasks.get(task_id)
        self._notify_stale(stale)
        return record

    def get_snapshot(self, task_id: str) -> Optional[dict]:
        """Return a consistent dict snapshot or None (thread-safe)."""
        with self._lock:
            stale = self._cleanup_expired_locked()
            record = self._tasks.get(task_id)
            data = record.as_dict() if record is not None else None
        self._notify_stale(stale)
        return data

    def mark_running(self, task_id: str) -> bool:
        """Atomically transition QUEUED -> RUNNING; False if not queued."""
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None or record.status is not TaskStatus.QUEUED:
                return False
            record.status = TaskStatus.RUNNING
            record.last_progress_at = time.time()
            return True

    def update_progress(self, task_id: str, percent: float) -> None:
        with self._lock:
            record = self._tasks.get(task_id)
            if record is not None:
                record.progress = max(0.0, min(100.0, float(percent)))
                record.last_progress_at = time.time()

    def add_downloaded(self, task_id: str, path: str) -> None:
        with self._lock:
            record = self._tasks.get(task_id)
            if record is not None:
                record.downloaded.append(path)
                record.last_progress_at = time.time()

    def add_failed_track(
        self, task_id: str, url: str, title: str, error: str
    ) -> None:
        with self._lock:
            record = self._tasks.get(task_id)
            if record is not None:
                record.failed_tracks.append(
                    {"url": url, "title": title, "error": error}
                )
                record.last_progress_at = time.time()
                self._failed_track_index.setdefault(
                    (url, title), set()
                ).add(task_id)

    def remove_failed_track(self, url: str, title: str) -> int:
        """Drop matching failed_tracks entries across all tasks.

        Uses a (url, title) -> task_ids index, so only the owning tasks
        are inspected — O(owners) instead of O(all_tasks). Returns the
        number of removed entries. Called when a retry succeeds:
        failed_tracks reflects unresolved failures, not historical ones.
        """
        removed = 0
        key = (url, title)
        with self._lock:
            task_ids = self._failed_track_index.pop(key, set())
            for task_id in task_ids:
                record = self._tasks.get(task_id)
                if record is None:
                    continue  # task was TTL-removed; nothing to clean
                before = len(record.failed_tracks)
                record.failed_tracks = [
                    ft for ft in record.failed_tracks
                    if not (
                        ft["url"] == url and ft["title"] == title
                    )
                ]
                removed += before - len(record.failed_tracks)
        return removed

    def mark_completed(self, task_id: str) -> None:
        with self._lock:
            record = self._tasks.get(task_id)
            if record is not None:
                record.status = TaskStatus.COMPLETED
                record.progress = 100.0
                record.finished_at = time.time()
                self._release_key_locked(record)

    def mark_failed(self, task_id: str, error: str) -> None:
        with self._lock:
            record = self._tasks.get(task_id)
            if record is not None:
                record.status = TaskStatus.FAILED
                record.error = error
                record.finished_at = time.time()
                self._release_key_locked(record)

    def snapshot(self) -> List[dict]:
        with self._lock:
            stale = self._cleanup_expired_locked()
            tasks = [record.as_dict() for record in self._tasks.values()]
        self._notify_stale(stale)
        return tasks

    def active_count(self) -> int:
        """Number of QUEUED or RUNNING tasks (stale cleanup applied first)."""
        with self._lock:
            stale = self._cleanup_expired_locked()
            count = sum(
                1 for record in self._tasks.values()
                if record.status in (TaskStatus.QUEUED, TaskStatus.RUNNING)
            )
        self._notify_stale(stale)
        return count

    def _notify_stale(self, task_ids: List[str]) -> None:
        """Invoke on_task_failed for each id; swallows callback errors."""
        if not task_ids or self._on_task_failed is None:
            return
        for tid in task_ids:
            try:
                self._on_task_failed(tid)
            except Exception as exc:
                logger.warning(
                    "on_task_failed callback failed for %s: %s", tid, exc
                )

    def _release_key_locked(self, record: TaskRecord) -> None:
        key = self._dedup_key(
            record.url, record.mode, record.quality, record.release_filter
        )
        if self._active_by_key.get(key) == record.id:
            del self._active_by_key[key]

    def _cleanup_expired_locked(self) -> List[str]:
        # Must be called while holding self._lock.
        now = time.time()
        stale_failed = self._fail_stale_running_locked(now)
        if self._ttl_seconds <= 0:
            return stale_failed
        to_remove: List[str] = []
        for task_id, record in self._tasks.items():
            if record.status not in (
                TaskStatus.COMPLETED,
                TaskStatus.FAILED,
            ):
                continue
            if record.finished_at is None:
                continue
            if now - record.finished_at > self._ttl_seconds:
                to_remove.append(task_id)
        for task_id in to_remove:
            record = self._tasks.pop(task_id)
            self._release_key_locked(record)
        return stale_failed

    def _fail_stale_running_locked(self, now: float) -> List[str]:
        stale_failed: List[str] = []
        if self._stale_timeout <= 0:
            return stale_failed
        for record in self._tasks.values():
            if record.status is not TaskStatus.RUNNING:
                continue
            idle = now - record.last_progress_at
            if idle <= self._stale_timeout:
                continue
            record.status = TaskStatus.FAILED
            record.error = (
                f"Task stalled (no progress for {int(idle)}s)"
            )
            record.finished_at = now
            self._release_key_locked(record)
            stale_failed.append(record.id)
        return stale_failed
