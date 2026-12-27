"""Runs one download task: resolve -> download -> retry-pass -> finalize."""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, List, Optional, Set, Tuple

from core.failures import FailureCategory
from core.interfaces import IProgressReporter
from core.models import (
    DownloadJob,
    DownloadMode,
    ReleaseGroup,
    ReleaseType,
)
from core.naming import titles_differ

if TYPE_CHECKING:
    from server.app import RipthecaServer

logger = logging.getLogger("riptheca.console")
app_logger = logging.getLogger(__name__)

_NON_RETRYABLE = frozenset(
    {
        FailureCategory.BOT,
        FailureCategory.BROKEN_FILE,
        FailureCategory.CONVERSION,
        FailureCategory.FORMAT_UNAVAILABLE,
        FailureCategory.POSTPROCESS,
        FailureCategory.JS_RUNTIME,
        FailureCategory.RATE_LIMIT,
        FailureCategory.GEO_BLOCKED,
    }
)


@dataclass
class _ProgressCursor:
    task_id: str
    total: int
    done: int = 0
    session_base: str | None = None
    failed_urls: set[str] = field(default_factory=set)

    def advance(self) -> int:
        self.done = min(self.done + 1, self.total)
        return self.done


class ScopedReporter(IProgressReporter):
    """Inject one scope id into every file-level reporter call."""

    def __init__(
        self, base: IProgressReporter, scope_id: str
    ) -> None:
        self._base = base
        self._scope_id = scope_id

    def start_task(
        self, task_id: str, title: str,
        *, scope_id: str | None = None,
    ) -> None:
        self._base.start_task(
            task_id, title, scope_id=self._scope_id
        )

    def update_task(
        self, task_id: str, percent: float
    ) -> None:
        self._base.update_task(task_id, percent)

    def finish_task(
        self, task_id: str, *, outcome: str = "done",
    ) -> None:
        self._base.finish_task(
            task_id, outcome=outcome
        )

    def log(
        self, level: str, message: str,
        style: str | None = None,
    ) -> None:
        self._base.log(level, message, style=style)

    def ask_yn(
        self, question: str, shutdown_event,
        default: bool = False, hint: str | None = None,
        ack: str | None = None,
    ) -> bool:
        return self._base.ask_yn(
            question, shutdown_event, default, hint=hint, ack=ack
        )


_RETRY_GROUP_TITLE = "retry-session"

# Menu wording for a release filter (ADR 0018); the extension uses
# the same three titles.
_RELEASE_FILTER_LABELS = {
    "album": "Albums only",
    "ep": "EPs only",
    "single": "Singles only",
}


def _release_filter_label(release_filter: str | None) -> str:
    """Console label for a release filter (empty when there is none)."""
    return _RELEASE_FILTER_LABELS.get(release_filter or "", "")


def _resolving_line(
    url: str, mode: DownloadMode, quality: str,
    release_filter: str | None = None,
) -> str:
    """Console line for a request entering the resolve lane."""
    label = _release_filter_label(release_filter)
    suffix = f", {label}" if label else ""
    return f"Resolving: {url} ({mode.value}, {quality}{suffix})"


def _scope_label(
    groups: List[ReleaseGroup],
    total: int,
    url: str,
    context_artist: str | None,
    mode: DownloadMode,
    release_filter: str | None = None,
) -> str:
    """Name the scope by what was resolved, not by provenance."""
    if not groups:
        return url
    if len(groups) > 1:
        artist = context_artist or groups[0].artist
        label = _release_filter_label(release_filter)
        suffix = f" · {label}" if label else ""
        return f"{artist} · {len(groups)} releases{suffix}"
    group = groups[0]
    if group.title != _RETRY_GROUP_TITLE:
        return group.title
    return _batch_label(group, total)


def _batch_label(
    group: ReleaseGroup,
    total: int,
) -> str:
    """Name a synthetic retry batch by its dominant album/artist."""
    albums = {job.album for job in group.jobs if job.album}
    if len(albums) == 1:
        return f"{albums.pop()} · {total}"
    artists = {
        job.context_artist or job.artist for job in group.jobs
    }
    artists.discard("Unknown Artist")
    if len(artists) == 1:
        return f"{artists.pop()} · {total}"
    plural = "" if total == 1 else "s"
    return f"{total} item{plural}"


class ReleaseTaskRunner:
    """Runs one task: resolve -> download -> retry-pass -> finalize."""

    def __init__(self, server: "RipthecaServer") -> None:
        self.server = server

    def run(
        self, task_id, url, mode, quality, video_sort,
        context_artist=None, groups=None, planned_counted=False,
        session_base=None, release_filter=None,
    ) -> None:
        is_retry_task = groups is not None
        if self.server._shutdown_event.is_set():
            self.server.tasks.mark_failed(task_id, "Server shutting down")
            self.server.progress.begin_scope(task_id, url)
            self.server.progress.end_scope(
                task_id, phase="cancelled"
            )
            return
        prepared = self._prepare_groups(
            task_id, url, mode, quality, video_sort, context_artist, groups,
            release_filter=release_filter,
        )
        if prepared is None:
            self.server.progress.begin_scope(task_id, url)
            self.server.progress.end_scope(
                task_id, failed=1, phase="failed"
            )
            return
        groups, total = prepared
        self.server.progress.begin_scope(
            task_id,
            _scope_label(
                groups, total, url, context_artist, mode, release_filter
            ),
            total,
        )
        cursor = _ProgressCursor(
            task_id=task_id,
            total=total,
            session_base=session_base,
        )
        if not planned_counted:
            self.server._stats_planned(total)
        all_failures = self._process_groups(groups, cursor)
        all_failures = self._run_retry_passes(
            all_failures, cursor, is_retry_task,
        )
        self._finalize_task(task_id, all_failures)

    def _prepare_groups(
        self, task_id, url, mode, quality, video_sort,
        context_artist, groups, release_filter=None,
    ) -> Optional[tuple[List[ReleaseGroup], int]]:
        """Resolve/validate; return (groups, total) or None."""
        label = _release_filter_label(release_filter)
        if groups is None:
            self.server.progress.log(
                "info", _resolving_line(url, mode, quality, release_filter)
            )
            groups = self.server.resolver.resolve(
                url, mode, quality,
                video_sort=video_sort,
                context_artist=context_artist,
                release_filter=release_filter,
            )
        if not groups:
            if label:
                msg = f"Nothing to download for {url} ({label})"
                self.server.progress.log("warning", msg)
                self.server.tasks.mark_failed(task_id, msg)
            else:
                self.server.progress.log(
                    "warning", f"Nothing to download for {url}"
                )
                self.server.tasks.mark_failed(
                    task_id, f"No jobs resolved for {url}"
                )
            return None
        total = sum(len(g.jobs) for g in groups)
        if total == 0:
            self.server.tasks.mark_failed(task_id, "No items to download")
            return None
        suffix = f" ({label})" if label else ""
        self.server.progress.log(
            "milestone",
            f"Resolved {self.server._pluralize(total, 'item', 'items')} in "
            f"{self.server._pluralize(len(groups), 'group', 'groups')}"
            f"{suffix}",
        )
        return groups, total

    def _process_groups(
        self, groups: List[ReleaseGroup], cursor: _ProgressCursor,
    ) -> List[Tuple[DownloadJob, str, FailureCategory]]:
        all_failures: List[
            Tuple[DownloadJob, str, FailureCategory]
        ] = []
        start = 0
        while start < len(groups):
            # Re-read per pass: an F4/F5 profile switch must reach a
            # task that is already running at the next window boundary.
            window = max(1, self.server._group_window())
            if (
                self.server._shutdown_event.is_set()
                or self.server._is_stopped()
                or self.server.downloader.is_draining()
            ):
                self.server.progress.log(
                    "warning",
                    f"Stopped at group {start + 1} of {len(groups)}",
                )
                break
            batch = groups[start:start + window]
            claimed_covers: Set[str] = set()
            for group in batch:
                group.jobs = [
                    job
                    if job.output_dir and job.filename_template
                    else self.server.sorter.resolve(job)
                    for job in group.jobs
                ]
                self._write_group_cover(group, claimed_covers)
            # One gate pass per window: a 5-track album no longer
            # leaves slots idle while the next release waits on the
            # barrier. Callbacks and cursor stay serialized because
            # a single download_group_resilient drives the batch.
            carrier = batch[0]
            if len(batch) > 1:
                carrier.jobs = [
                    job for group in batch for job in group.jobs
                ]
            _, failures = self._download_group(
                carrier, cursor, claimed_covers
            )
            all_failures.extend(failures)
            # Flush buffered failures at the window boundary.
            self.server._flush_failures_now()
            if self.server.downloader.is_draining():
                break
            start += len(batch)
            if start < len(groups):
                self._sleep_between_groups()
        return all_failures

    def _download_group(
        self, group: ReleaseGroup, cursor: _ProgressCursor,
        claimed_covers: Optional[Set[str]] = None,
    ) -> Tuple[
        List[str], List[Tuple[DownloadJob, str, FailureCategory]]
    ]:
        # A claimed dir already has its container cover decided, so a
        # track's own art can never become the folder cover.
        saved_covers: Set[str] = set(claimed_covers or ())
        post_lock = threading.Lock()

        def _complete(job, path):
            self._handle_complete(cursor, job, path, saved_covers, post_lock)

        def _failed(job, err, category):
            self._handle_failed(job, err, category, cursor)

        reporter = ScopedReporter(
            self.server.progress, cursor.task_id
        )
        return self.server.downloader.download_group_resilient(
            group,
            reporter,
            on_job_complete=_complete,
            on_job_failed=_failed,
        )

    def _write_group_cover(
        self, group: ReleaseGroup, claimed: Set[str],
    ) -> None:
        """Claim each output dir and write its container cover.

        A dir is claimed even when the group has no usable art: the
        claim means "container cover decided", so the legacy
        first-file fallback cannot fire for a resolved group.
        """
        for directory in {
            job.output_dir for job in group.jobs if job.output_dir
        }:
            claimed.add(directory)
            self.server.post_processor.write_group_cover(
                group, directory
            )

    def _handle_complete(
        self, cursor: _ProgressCursor, job, path, covers, lock,
    ) -> None:
        # Network thumbnail fetch runs OUTSIDE the per-group lock.
        thumb = self.server.post_processor.fetch_thumbnail(job)
        original_title = job.title
        path, job = self._reconcile_title(job, path)
        with lock:
            self.server.post_processor.process(path, job, covers, thumb)
            self.server.tasks.add_downloaded(cursor.task_id, path)
            done = cursor.advance()
            cursor.failed_urls.discard(job.url)
            self.server.tasks.update_progress(
                cursor.task_id, done * 100.0 / cursor.total,
            )
            self.server.progress.update_scope(
                cursor.task_id,
                done=done,
                failed=len(cursor.failed_urls),
            )
        self.server.progress.log(
            "info", f"Downloaded: {self.server._shorten_path(path)}"
        )
        removed = self.server._remove_retry_candidate(job)
        self.server.tasks.remove_failed_track(job.url, original_title)
        self.server._decrement_failed_counter(removed)
        self.server._stats_done()
        base = cursor.session_base or self.server._download_base()
        try:
            rel = os.path.relpath(path, base)
        except ValueError:
            rel = path
        self.server._session.record(
            {
                "task": cursor.task_id,
                "url": job.url,
                "s": "done",
                "path": rel,
            }
        )
        self.server._sync_f3_hint()

    def _reconcile_title(
        self, job, path: str
    ) -> Tuple[str, DownloadJob]:
        """Rename the file to the title the download itself carried.

        The name on disk must match the record yt-dlp actually
        fetched: a resolve-time title can be stale (a playlist
        listing keeps the pre-rename video title, a plain video
        keeps a YouTube title YouTube Music never showed). Returns
        the path plus a job whose title is the fetched one, so tag
        injection cannot silently disagree with the filename.
        """
        # Only a real string is a fetched title: a probe that returns
        # anything else (None, a sentinel, a test double) must not
        # drive a rename.
        probe = self.server.post_processor.actual_title(path)
        if not isinstance(probe, str):
            return path, job
        actual = probe.strip()
        if not actual or not titles_differ(job.title, actual):
            return path, job
        reconciled = job.model_copy(update={"title": actual})
        resolved = self.server.sorter.resolve(reconciled)
        target = Path(resolved.output_dir or "") / (
            resolved.filename_template or Path(path).name
        )
        if Path(path) == target:
            return path, reconciled
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            Path(path).rename(target)
        except OSError as exc:
            # A collision or a locked file keeps the original
            # name; the tag still carries the fetched title.
            logger.warning(
                "title rename failed for %s: %s", path, exc
            )
            return path, job
        mover = getattr(self.server.downloader, "move_index_entry", None)
        if callable(mover):
            mover(path, str(target))
        app_logger.info(
            "title rename for %s: %s -> %s",
            job.url,
            Path(path).name,
            target.name,
        )
        return str(target), reconciled

    def _handle_failed(
        self, job, error, category, cursor=None,
    ) -> None:
        logger.warning(error)
        self.server.progress.log(
            "warning",
            self.server._failure_line(job.title, category, error),
        )
        if cursor is not None:
            cursor.failed_urls.add(job.url)
            self.server.progress.update_scope(
                cursor.task_id,
                failed=len(cursor.failed_urls),
                done=cursor.done,
            )
            self.server._session.record(
                {
                    "task": cursor.task_id,
                    "url": job.url,
                    "s": "failed",
                    "cat": category.value,
                }
            )
        # Debounced persistence (P3): first failure flushes, bursts coalesce.
        self.server._record_failure(job, error, category)
        if category in (
            FailureCategory.RATE_LIMIT,
            FailureCategory.HTTP_429,
            FailureCategory.BOT,
        ):
            self.server._sync_f3_hint()

    def _run_retry_passes(
        self,
        all_failures: List[Tuple[DownloadJob, str, FailureCategory]],
        cursor: _ProgressCursor,
        is_retry_task: bool,
    ) -> List[Tuple[DownloadJob, str, FailureCategory]]:
        # Retry tasks never auto-retry: the queue replays saved jobs as-is,
        # their categories are persisted but the prompt snapshot stays a
        # 2-tuple, and the startup summary already names the deterministic
        # reasons before the user answers.
        attempts = 0 if is_retry_task else self.server._retry_failed_attempts()
        for attempt in range(attempts):
            if not all_failures:
                break
            if self.server._shutdown_event.is_set() or self.server._is_stopped():
                break
            retry_failures = [
                (j, e, c) for j, e, c in all_failures
                if c not in _NON_RETRYABLE
            ]
            if not retry_failures:
                bot_only = all(
                    c == FailureCategory.BOT for _, _, c in all_failures
                )
                if bot_only:
                    phrase = self.server._pluralize(
                        len(all_failures),
                        "item requires cookies",
                        "items require cookies",
                    )
                else:
                    phrase = self.server._pluralize(
                        len(all_failures),
                        "item cannot be retried (deterministic failure)",
                        "items cannot be retried (deterministic failure)",
                    )
                self.server.progress.log(
                    "info", f"Skipping retry pass: {phrase}",
                )
                break
            self.server.progress.log(
                "info",
                f"Retrying "
                f"{self.server._pluralize(len(retry_failures), 'failed item', 'failed items')} "
                f"(pass {attempt + 1}/{attempts})",
            )
            self.server.progress.update_scope(
                cursor.task_id, phase="retrying"
            )
            retry_jobs = [job for job, _, _c in retry_failures]
            retry_group = ReleaseGroup(
                type=ReleaseType.VARIOUS,
                title="retry",
                artist="retry",
                jobs=retry_jobs,
            )
            _, retried = self._download_group(retry_group, cursor)
            non_retryable = [
                (j, e, c) for j, e, c in all_failures
                if c in _NON_RETRYABLE
            ]
            all_failures = non_retryable + retried
        return all_failures

    def _finalize_task(
        self,
        task_id: str,
        all_failures: List[Tuple[DownloadJob, str, FailureCategory]],
    ) -> None:
        for job, err, _c in all_failures:
            self.server.tasks.add_failed_track(task_id, job.url, job.title, err)
        if all_failures:
            self.server.progress.log(
                "error",
                f"Couldn't download "
                f"{self.server._pluralize(len(all_failures), 'item', 'items')}",
            )
        self.server._flush_failures_now()
        cancelled = self.server.downloader.is_draining()
        self.server.progress.end_scope(
            task_id,
            failed=len(all_failures),
            phase="cancelled" if cancelled else "done",
        )
        self.server.tasks.mark_completed(task_id)
        if cancelled:
            self.server._session.record(
                {"task": task_id, "s": "cancelled"}
            )
        else:
            self.server._session.remove_task(task_id)

    def _sleep_between_groups(self) -> None:
        deadline = time.monotonic() + self.server._album_sleep_seconds()
        while time.monotonic() < deadline:
            if self.server._shutdown_event.is_set() or self.server._is_stopped():
                break
            time.sleep(0.1)
