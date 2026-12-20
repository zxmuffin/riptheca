"""HTTP server exposing the Riptheca download pipeline."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, List, Set, Tuple

from flask import Flask

from core.failures import FailureCategory
from core.interfaces import (
    IConfig,
    IDownloader,
    IPostProcessor,
    IProgressReporter,
    IResolver,
    ISorter,
)
from core.models import (
    AudioFormat,
    DownloadJob,
    DownloadMode,
    ReleaseGroup,
    ReleaseType,
    VideoQuality,
)
from infra.config import (
    HARD_MAX_CONCURRENT_DOWNLOADS,
    read_float,
    read_int,
)
from infra.runtime import app_dir
from server.retry_queue import RetryQueue, _retry_key
from server.routes import register_routes, _is_allowed_origin
from server.session_state import SessionStore
from server.task_registry import TaskRegistry
from server.task_runner import ReleaseTaskRunner, _NON_RETRYABLE

log = logging.getLogger("werkzeug")
_console_log = logging.getLogger("riptheca.console")
log.setLevel(logging.ERROR)

_CATEGORY_LABELS = {
    FailureCategory.BOT: "requires cookies",
    FailureCategory.HTTP_403: "HTTP 403",
    FailureCategory.HTTP_429: "HTTP 429",
    FailureCategory.RATE_LIMIT: "rate limit",
    FailureCategory.TIMEOUT: "timeout",
    FailureCategory.FORMAT_UNAVAILABLE: "format not available",
    FailureCategory.CONVERSION: "conversion failed",
    FailureCategory.POSTPROCESS: "postprocess failed",
    FailureCategory.JS_RUNTIME: "JS runtime failed",
}

# Debounce window for retry_candidates.json writes (P3).
_PERSIST_FLUSH_SECONDS = 3.0


class RipthecaServer:
    """Flask HTTP layer coordinating resolver, sorter, downloader, post-processor."""

    def __init__(
        self,
        resolver: IResolver,
        downloader: IDownloader,
        sorter: ISorter,
        config: IConfig,
        progress: IProgressReporter,
        post_processor: IPostProcessor,
    ) -> None:
        self.resolver = resolver
        self.downloader = downloader
        self.sorter = sorter
        self.config = config
        self.progress = progress
        self.post_processor = post_processor

        ttl = read_int(self.config, "task_ttl_minutes", 60, minimum=0)
        # Created before TaskRegistry: the stale-failure callback reads it.
        self._shutdown_event = threading.Event()
        self._draining = False
        self.tasks = TaskRegistry(
            ttl_minutes=ttl, on_task_failed=self._on_stale_task_failed
        )
        self._executor = ThreadPoolExecutor(
            max_workers=HARD_MAX_CONCURRENT_DOWNLOADS,
            thread_name_prefix="riptheca",
        )
        # Resolve lane: tasks resolve here immediately after acceptance,
        # so the batch plan is known without waiting for a download slot.
        self._resolve_executor = ThreadPoolExecutor(
            max_workers=self._resolve_pool_size(),
            thread_name_prefix="riptheca-resolve",
        )
        # Tracks submitted task ids so create() dedup does not re-submit.
        self._submit_lock = threading.Lock()
        self._submitted: Set[str] = set()
        # RLock: a registry stale-callback may re-enter _all_done_lock via
        # _all_done_state -> snapshot() -> _notify_stale.
        self._all_done_lock = threading.RLock()
        self._all_done_notified = False
        self._stats_lock = threading.Lock()
        self._prompt_lock = threading.Lock()
        # Debounced failure persistence (P3): the first failure flushes
        # immediately, then a short window coalesces a burst into one
        # write to retry_candidates.json.
        self._failure_buffer: List[Tuple] = []
        self._failure_buffer_lock = threading.Lock()
        self._failure_flush_timer: threading.Timer | None = None
        # Plain writable attr: tests set _retry_path directly.
        self._retry_path: str | None = None
        # Requests arriving while a prompt (startup or batch) blocks the UI.
        self._pending_lock = threading.Lock()
        self._pending_tasks: List[Tuple] = []
        # "startup" | "batch" | None — guarded by self._prompt_lock.
        self._prompt_kind: str | None = None
        self._deferred_session: list | None = None
        self._batch_planned = 0
        self._batch_done = 0
        self._batch_failed = 0
        # Bumped by _persist_failures on every newly added record; dedupes
        # the "pending failures" warning without re-warning on identical
        # counts. JSON remains the single source of the failed count.
        self._failure_epoch = 0
        # -1 = "nothing warned yet" (first warn always fires).
        self._last_warned_epoch = -1
        self._queue = RetryQueue(
            path_provider=lambda: (
                Path(self._retry_path) if self._retry_path
                else app_dir() / "retry_candidates.json"
            )
        )
        self._session_path: str | None = None
        self._session = SessionStore(
            path_provider=lambda: (
                Path(self._session_path)
                if self._session_path
                else None
            )
        )
        self._runner = ReleaseTaskRunner(self)
        self.app = Flask(__name__)
        register_routes(self.app, self)

    # ----------------------------------------------------------- helpers
    def _pool_size(self) -> int:
        return read_int(self.config, "max_concurrent_downloads", 4, minimum=1)

    def _resolve_pool_size(self) -> int:
        return read_int(
            self.config, "max_concurrent_resolves", 2,
            minimum=1, maximum=8,
        )

    def _album_sleep_seconds(self) -> float:
        return read_float(self.config, "album_sleep_interval", 3.0, minimum=0.0)

    def _group_window(self) -> int:
        """Releases submitted per gate pass (1 = old barrier)."""
        return read_int(
            self.config, "group_window", 2, minimum=1, maximum=4
        )

    def _retry_failed_attempts(self) -> int:
        if not self.config.get("retry_failed_pass", True):
            return 0
        return read_int(
            self.config, "retry_failed_attempts", 1, minimum=0, maximum=3
        )

    def _is_stopped(self) -> bool:
        return self.downloader.is_stopped()

    def _sync_f3_hint(self) -> None:
        """Mirror the rate-limit pause in the footer hint.

        ``set_hotkey_hint`` lives on RichReporter, not on the
        IProgressReporter contract, so it is duck-typed; a user
        pause keeps the ``F3 Resume`` hint.
        """
        setter = getattr(self.progress, "set_hotkey_hint", None)
        if not callable(setter):
            return
        paused = getattr(self.downloader, "is_paused", None)
        if callable(paused) and paused():
            return
        blocked = getattr(self.downloader, "is_rate_limited", None)
        if callable(blocked) and blocked():
            setter("f3", "F3 Try now", alert=True)
        else:
            setter("f3", "F3 Pause")

    def _forget_submitted(self, task_id: str) -> None:
        with self._submit_lock:
            self._submitted.discard(task_id)

    def _shorten_path(self, path: str) -> str:
        folder = self.config.get("download_folder", "~/Downloads")
        expanded = os.path.expanduser(str(folder))
        if not expanded:
            return path
        try:
            rel = os.path.relpath(path, expanded)
        except ValueError:
            return path
        if rel.startswith(".."):
            return path
        return rel

    def _download_base(self) -> str:
        return os.path.expanduser(
            str(
                self.config.get(
                    "download_folder", "~/Downloads"
                )
            )
        )

    def _session_task_plan(
        self, task_id, url, mode, quality, video_sort,
        context_artist, groups, base: str | None = None,
    ) -> dict:
        base = base or self._download_base()
        releases = []
        for group in groups:
            jobs = []
            for job in group.jobs:
                out_dir = job.output_dir or ""
                if out_dir:
                    out_dir = os.path.relpath(out_dir, base)
                jobs.append(
                    {
                        "url": job.url,
                        "title": job.title,
                        "track_number": job.track_number,
                        "upload_date": job.upload_date,
                        "artist": job.artist,
                        "album": job.album,
                        "album_artist": job.album_artist,
                        "year": job.year,
                        "release_type": (
                            job.release_type.value
                            if job.release_type is not None
                            else None
                        ),
                        "output_dir": out_dir,
                        "filename_template": (
                            job.filename_template
                        ),
                        "state": "pending",
                        "path": None,
                        "category": None,
                    }
                )
            releases.append(
                {
                    "type": group.type.value,
                    "title": group.title,
                    "artist": group.artist,
                    "year": group.year,
                    "thumbnail_url": group.thumbnail_url,
                    "jobs": jobs,
                }
            )
        return {
            "id": task_id,
            "source_url": url,
            "mode": mode.value,
            "quality": str(quality),
            "video_sort": video_sort,
            "context_artist": context_artist,
            "base": base,
            "state": "planned",
            "releases": releases,
        }

    @staticmethod
    def _pluralize(n: int, singular: str, plural: str) -> str:
        """Return 'N singular' for n == 1, else 'N plural'."""
        return f"{n} {singular if n == 1 else plural}"

    def _category_summary(self, records) -> str:
        """Group saved failures by short category label."""
        counts: dict = {}
        for record in records:
            category = record["category"]
            label = _CATEGORY_LABELS.get(category, category.value)
            counts[label] = counts.get(label, 0) + 1
        ordered = sorted(
            counts.items(), key=lambda item: (-item[1], item[0])
        )
        return ", ".join(
            f"{count} × {label}" for label, count in ordered
        )

    @staticmethod
    def _short_error(category: FailureCategory, error: str) -> str:
        label = _CATEGORY_LABELS.get(category)
        if label:
            return label
        match = re.search(r"\(returncode \d+\):\s*(.+)", error, re.DOTALL)
        part = match.group(1) if match else error
        part = re.sub(r"^ERROR:\s*", "", part.strip(), count=1)
        first = part.split("\n")[0].split(". ")[0].strip()
        if not first:
            return "unknown error"
        if len(first) > 80:
            cut = first[:77]
            space = cut.rfind(" ")
            if space > 40:
                cut = cut[:space]
            first = cut.rstrip(" ,;:") + "…"
        return first

    # ------------------------------------------------- prompt state
    def _has_active_prompt(self) -> bool:
        """True while a blocking user prompt is open."""
        with self._prompt_lock:
            return self._prompt_kind is not None

    def _enter_prompt(self, kind: str) -> None:
        """Mark a blocking prompt as active.

        kind is "startup" (collect_startup_retry) or "batch"
        (_prompt_retry). Prompts never overlap; a repeated or
        different kind overwrites silently instead of raising.
        """
        with self._prompt_lock:
            self._prompt_kind = kind

    def _exit_prompt(self) -> None:
        """Clear the active prompt marker; safe no-op when idle."""
        with self._prompt_lock:
            self._prompt_kind = None

    def _on_stale_task_failed(self, task_id: str) -> None:
        """TaskRegistry callback: a stalled task was marked FAILED."""
        if self._shutdown_event.is_set():
            return
        self._maybe_notify_all_done()

    def _maybe_notify_all_done(self) -> None:
        if self._shutdown_event.is_set() or self._draining:
            return
        proceed, running = self._all_done_state()
        if not proceed:
            if running:
                self._warn_if_pending_failures(len(running))
            return
        if self._resume_deferred_session():
            return
        snapshot = self._failure_snapshot_from_json()
        failed_total = len(snapshot)
        probe = getattr(self.downloader, "is_rate_limited", None)
        if snapshot and callable(probe) and probe():
            self.progress.log(
                "warning",
                f"{self._pluralize(len(snapshot), 'failed item', 'failed items')}"
                " kept in retry_candidates.json: YouTube rate limit",
            )
            self._log_final_batch_complete(failed_total)
            return
        if snapshot:
            accepted = self._prompt_retry(snapshot)
            if accepted:
                self._submit_retry_batch(snapshot)
                return
            self.progress.log(
                "milestone",
                f"{self._pluralize(len(snapshot), 'failed item', 'failed items')} in retry_candidates.json",
            )
            # Note: JSON queue kept intentionally (user can retry next
            # session via startup prompt); only the prompt is resolved.
        self._log_final_batch_complete(failed_total)

    def _all_done_state(self) -> tuple[bool, list]:
        """Return (proceed, running).

        proceed=True: all tasks finished, flag set to True, safe to prompt.
        proceed=False: already notified, no tasks, or tasks running.
        running is non-empty only when proceed is False and tasks are running.
        """
        with self._all_done_lock:
            if self._all_done_notified:
                return False, []
            tasks = self.tasks.snapshot()
            # A stale-callback fired inside snapshot() may have completed
            # the notification already (same thread, re-entered via RLock).
            if self._all_done_notified:
                return False, []
            if not tasks:
                return False, []
            running = [t for t in tasks if t["status"] in ("queued", "running")]
            if running:
                return False, running
            # Set inside the lock: parallel tasks skip the prompt.
            self._all_done_notified = True
            self._last_warned_epoch = -1
            return True, []

    def _warn_if_pending_failures(
        self, active_count: int | None = None
    ) -> None:
        """B-22: warn while failures are queued but tasks running.

        failed_count is read from the in-memory counter (authoritative
        during runtime; disk writes are debounced); active_count
        defaults to an O(N) registry count that avoids the as_dict copy
        of snapshot().
        """
        with self._stats_lock:
            failed_count = self._batch_failed
        if failed_count <= 0:
            return
        if active_count is None:
            active_count = self.tasks.active_count()
        if active_count <= 0:
            return
        with self._all_done_lock:
            if self._failure_epoch == self._last_warned_epoch:
                return
            self._last_warned_epoch = self._failure_epoch
            msg = (
                f"{self._pluralize(failed_count, 'failed item', 'failed items')}"
                f" queued — waiting for "
                f"{self._pluralize(active_count, 'task', 'tasks')}"
                f" to finish"
            )
            self.progress.log("warning", msg)

    def _failure_snapshot_from_json(self) -> list:
        """Read the retry queue as (job, error) tuples."""
        records = self._load_retry_candidates(suppress_warnings=True)
        return [(record["job"], record["error"]) for record in records]

    def _prompt_retry(self, snapshot: list) -> bool:
        """Persist, enumerate failures, ask the user. Returns accepted."""
        # Persist before the blocking prompt: a kill keeps the queue.
        self._persist_failures(snapshot, silent=True)
        accepted = False
        self._enter_prompt("batch")
        try:
            if not self._shutdown_event.is_set():
                for job, _ in snapshot:
                    if job.mode == DownloadMode.AUDIO:
                        label = f"{job.artist} - {job.title}"
                    else:
                        label = job.title
                    if job.album:
                        label += f" [{job.album}]"
                    self.progress.log("error", f"  {label}")
                accepted = self.progress.ask_yn(
                    f"Retry {self._pluralize(len(snapshot), 'failed item', 'failed items')}?",
                    self._shutdown_event,
                    default=True,
                    hint="[Enter = Retry / Esc = Not now]",
                    ack="Retry",
                )
        finally:
            self._exit_prompt()
            self.flush_pending_tasks()
        return accepted

    def _submit_retry_batch(self, snapshot: list) -> None:
        """Log and queue the retry batch, clearing the flag atomically."""
        self.progress.log(
            "milestone",
            f"Retrying {self._pluralize(len(snapshot), 'item', 'items')}",
        )
        # Reset flag + submit atomically so a concurrent
        # _maybe_notify_all_done cannot re-prompt on the same
        # snapshot before the retry-batch is queued.
        with self._all_done_lock:
            self._submit_batch_retry(snapshot)
            self._all_done_notified = False

    def _log_final_batch_complete(self, failed_total: int) -> None:
        """Announce batch completion, mentioning outstanding failures."""
        message = "All downloads complete"
        if failed_total > 0:
            message = (
                f"All downloads complete "
                f"({self._pluralize(failed_total, 'failed item', 'failed items')})"
            )
        self.progress.set_stats(active=0)
        self.progress.signal_completion()
        self.progress.log("success", message)

    def _reset_stats_locked(self) -> int:
        """Caller holds _all_done_lock. Resets batch counters.
        Returns current failed count from JSON queue.
        """
        failed_count = len(self._load_retry_candidates(suppress_warnings=True))
        with self._stats_lock:
            self._batch_planned = 0
            self._batch_done = 0
            self._batch_failed = failed_count
        return failed_count

    def _stats_planned(self, count: int) -> None:
        with self._stats_lock:
            self._batch_planned += count
            value = self._batch_planned
        self.progress.set_stats(planned=value)

    def _stats_done(self) -> None:
        with self._stats_lock:
            self._batch_done += 1
            value = self._batch_done
        self.progress.set_stats(done=value)

    def _increment_failed_counter(self, added: int) -> None:
        """Bump in-memory failed counter after N records persisted."""
        if added <= 0:
            return
        with self._stats_lock:
            self._batch_failed += added
            value = self._batch_failed
        self.progress.set_stats(failed=value)

    def _decrement_failed_counter(self, removed: bool) -> None:
        """Drop in-memory failed counter by 1 if a record was pruned."""
        if not removed:
            return
        with self._stats_lock:
            self._batch_failed = max(0, self._batch_failed - 1)
            value = self._batch_failed
        self.progress.set_stats(failed=value)

    # ----------------------------------------------- failure buffering (P3)
    def _record_failure(self, job, error, category) -> None:
        """Buffer a failed job; disk writes are debounced.

        The first failure in an idle period is flushed immediately;
        failures arriving within ``_PERSIST_FLUSH_SECONDS`` are coalesced
        into a single write. This turns O(N^2) retry_candidates.json I/O
        into roughly one write per burst, with kill-loss bounded by the
        window.
        """
        flushed: List[Tuple] = []
        with self._failure_buffer_lock:
            self._failure_buffer.append((job, error, category))
            if self._failure_flush_timer is None:
                flushed = list(self._failure_buffer)
                self._failure_buffer.clear()
                timer = threading.Timer(
                    _PERSIST_FLUSH_SECONDS, self._flush_failure_buffer
                )
                timer.daemon = True
                self._failure_flush_timer = timer
                timer.start()
        if flushed:
            added = self._persist_failures(flushed, silent=True)
            self._increment_failed_counter(added)
        self._warn_if_pending_failures()

    def _flush_failure_buffer(self) -> None:
        """Timer callback: persist everything buffered in the window."""
        with self._failure_buffer_lock:
            self._failure_flush_timer = None
            batch = list(self._failure_buffer)
            self._failure_buffer.clear()
        if batch:
            added = self._persist_failures(batch, silent=True)
            self._increment_failed_counter(added)

    def _flush_failures_now(self) -> None:
        """Force-flush the buffer (group boundary / finalize / shutdown)."""
        with self._failure_buffer_lock:
            timer = self._failure_flush_timer
            self._failure_flush_timer = None
            batch = list(self._failure_buffer)
            self._failure_buffer.clear()
        if timer is not None:
            timer.cancel()
        if batch:
            added = self._persist_failures(batch, silent=True)
            self._increment_failed_counter(added)

    # ----------------------------------------------------------- submit
    def _submit_download(self, url, mode, quality, video_sort, context_artist):
        """Register a task and submit it to the executor."""
        failed_count = 0
        with self._all_done_lock:
            needs_reset = self._all_done_notified
            if needs_reset:
                failed_count = self._reset_stats_locked()
                self._last_warned_epoch = -1
            self._all_done_notified = False
            task = self.tasks.create(url, mode.value, quality)

        if needs_reset:
            self.progress.set_stats(planned=0, done=0, failed=failed_count)

        with self._submit_lock:
            should_submit = task.id not in self._submitted
            if should_submit:
                self._submitted.add(task.id)

        if should_submit and self._resolve_executor is not None:
            self._resolve_executor.submit(
                self._resolve_then_run,
                task.id,
                url,
                mode,
                quality,
                video_sort,
                context_artist,
            )
        return task

    def _resolve_then_run(
        self, task_id, url, mode, quality, video_sort, context_artist=None,
    ) -> None:
        """Resolve in the resolve lane, then hand off to the download pool."""
        if self._shutdown_event.is_set() or self._draining:
            self.tasks.mark_failed(task_id, "Safe quit before start")
            self._forget_submitted(task_id)
            return
        self.progress.log(
            "info", f"Resolving: {url} ({mode.value}, {quality})"
        )
        try:
            groups = self.resolver.resolve(
                url, mode, quality,
                video_sort=video_sort,
                context_artist=context_artist,
            )
        except Exception as exc:  # noqa: BLE001
            self.progress.log("error", f"Failed to process {url}: {exc}")
            self.tasks.mark_failed(task_id, str(exc))
            self._forget_submitted(task_id)
            return
        groups = groups or []
        total = sum(len(group.jobs) for group in groups)
        planned_counted = total > 0
        if planned_counted:
            self._stats_planned(total)
        if self._draining or self._shutdown_event.is_set():
            self.tasks.mark_failed(task_id, "Safe quit before start")
            self._forget_submitted(task_id)
            return
        if total > 0:
            for group in groups:
                resolved = [
                    self.sorter.resolve(job)
                    for job in group.jobs
                ]
                if all(
                    isinstance(item, DownloadJob)
                    for item in resolved
                ):
                    group.jobs = resolved
            self._session.register_task(
                self._session_task_plan(
                    task_id,
                    url,
                    mode,
                    quality,
                    video_sort,
                    context_artist,
                    groups,
                )
            )
        if self._executor is None:
            self._forget_submitted(task_id)
            return
        future = self._executor.submit(
            self._run_task,
            task_id,
            url,
            mode,
            quality,
            video_sort,
            context_artist,
            groups,
            planned_counted,
        )
        add_cb = getattr(future, "add_done_callback", None)
        if add_cb is not None:
            add_cb(lambda _f, tid=task_id: self._forget_submitted(tid))

    def flush_pending_tasks(self) -> None:
        """Submit requests collected while a prompt was active."""
        with self._pending_lock:
            pending = list(self._pending_tasks)
            self._pending_tasks.clear()
        for index, item in enumerate(pending):
            if self._shutdown_event.is_set() or self._draining:
                self._persist_failures(
                    self._pending_to_failures(pending[index:]), silent=True,
                )
                return
            url, mode, quality, video_sort, context_artist = item
            self._submit_download(url, mode, quality, video_sort, context_artist)

    @staticmethod
    def _pending_to_failures(pending_list) -> List[Tuple[DownloadJob, str]]:
        """Convert queued start parameters into (DownloadJob, error) pairs."""
        failures = []
        for url, mode, quality, video_sort, context_artist in pending_list:
            job = DownloadJob(
                url=url,
                mode=mode,
                title=url,
                artist=context_artist or "Unknown Artist",
                context_artist=context_artist,
                video_sort=video_sort,
            )
            if mode == DownloadMode.AUDIO:
                try:
                    job.audio_format = AudioFormat(str(quality))
                except ValueError:
                    job.audio_format = None
            else:
                try:
                    job.video_quality = VideoQuality(str(quality))
                except ValueError:
                    job.video_quality = None
            failures.append((job, "server shutdown before start"))
        return failures

    # ----------------------------------------------------------- worker
    def _run_task(
        self, task_id, url, mode, quality, video_sort,
        context_artist=None, groups=None, planned_counted=False,
        session_base=None,
    ) -> None:
        if not self.tasks.mark_running(task_id):
            return
        try:
            self._runner.run(
                task_id, url, mode, quality, video_sort, context_artist, groups,
                planned_counted=planned_counted,
                session_base=session_base,
            )
        except Exception as exc:  # noqa: BLE001
            self.progress.log("error", f"Failed to process {url}: {exc}")
            self.tasks.mark_failed(task_id, str(exc))
        finally:
            self._maybe_notify_all_done()

    # ---------------------------------------------------------- lifecycle
    def run(self, host: str = "127.0.0.1", port: int = 5000) -> None:
        self.app.run(host=host, port=port, threaded=True)

    def shutdown(self) -> None:
        self._shutdown_event.set()
        self._persist_shutdown_state()
        try:
            self.downloader.stop()
        except Exception as exc:  # noqa: BLE001
            _console_log.warning("downloader.stop() failed: %s", exc)
        if self._executor is not None:
            try:
                self._executor.shutdown(wait=False, cancel_futures=True)
            except TypeError:
                self._executor.shutdown(wait=False)
            self._executor = None
        if self._resolve_executor is not None:
            try:
                self._resolve_executor.shutdown(wait=False, cancel_futures=True)
            except TypeError:
                self._resolve_executor.shutdown(wait=False)
            self._resolve_executor = None

    def safe_quit(
        self, on_drained: Callable[[], None] | None = None
    ) -> None:
        """Finish in-flight downloads, then shut down."""
        if self._draining or self._shutdown_event.is_set():
            return
        self._draining = True
        self.downloader.drain()
        thread = threading.Thread(
            target=self._drain_then_stop,
            args=(on_drained,),
            name="riptheca-drain",
            daemon=True,
        )
        thread.start()

    def _drain_then_stop(
        self, on_drained: Callable[[], None] | None = None
    ) -> None:
        while not self._shutdown_event.is_set():
            if self.tasks.active_count() == 0:
                break
            time.sleep(0.25)
        self.shutdown()
        if on_drained is not None:
            on_drained()

    def _persist_shutdown_state(self) -> None:
        """Persist queued requests that never started."""
        with self._pending_lock:
            pending = list(self._pending_tasks)
            self._pending_tasks.clear()
        if self._draining and pending and self._session_path:
            for index, item in enumerate(pending):
                self._session.register_task(
                    self._pending_session_task(item, index)
                )
            self._flush_failures_now()
            return
        failures = self._pending_to_failures(pending)
        if failures:
            self._persist_failures(failures)
        self._flush_failures_now()

    def _pending_session_task(self, item, index: int) -> dict:
        url, mode, quality, video_sort, context_artist = item
        return {
            "id": f"pending-{index}-{int(time.time())}",
            "source_url": url,
            "mode": mode.value,
            "quality": str(quality),
            "video_sort": video_sort,
            "context_artist": context_artist,
            "base": self._download_base(),
            "state": "resolving",
            "releases": [],
        }

    # -------------------------------------------------- retry persistence
    def _persist_failures(self, failures, *, silent: bool = False) -> int:
        """Persist failed jobs atomically; returns count added.

        silent=True suppresses the milestone log (used by on_failed and
        pre-prompt persistence to avoid duplicate status lines).
        """
        if not failures:
            return 0
        added = self._queue.save(failures)
        if added < 0:
            self.progress.log(
                "error",
                "Could not write retry_candidates.json — "
                f"{self._pluralize(len(failures), 'failed item', 'failed items')} "
                "will not be retried after restart",
            )
            return 0
        if added > 0:
            with self._all_done_lock:
                self._failure_epoch += 1
            if not silent:
                self.progress.log(
                    "milestone",
                    f"Saved {self._pluralize(added, 'failed item', 'failed items')} to retry_candidates.json",
                )
        return added

    def _remove_retry_candidate(self, job) -> bool:
        """Remove a job record from the queue after a successful download."""
        return self._queue.remove(job)

    @staticmethod
    def _retry_key(job_dump: dict) -> tuple:
        """Backward-compat: delegate to retry_queue._retry_key."""
        return _retry_key(job_dump)

    def _save_retry_candidates(self, failures) -> int:
        """Backward-compat: delegate to RetryQueue.save (raw merge)."""
        return self._queue.save(failures)

    def _load_retry_candidates(self, suppress_warnings: bool = False) -> list:
        """Return validated records; schema-drifted entries are dropped."""
        return self._queue.load(suppress_warnings=suppress_warnings)

    def _clear_retry_candidates(self) -> None:
        self._queue.clear()

    @staticmethod
    def _retry_quality(jobs) -> tuple:
        """Return (mode, quality) for a synthetic retry task."""
        mode = jobs[0].mode
        if mode == DownloadMode.AUDIO:
            return mode, (
                jobs[0].audio_format.value
                if jobs[0].audio_format is not None
                else "mp3"
            )
        return mode, (
            jobs[0].video_quality.value
            if jobs[0].video_quality is not None
            else "BESTp"
        )

    def _submit_batch_retry(self, failures) -> None:
        """Submit accumulated failures as one synthetic batch task."""
        jobs = [job for job, _ in failures]
        if not jobs or self._shutdown_event.is_set():
            return
        if self._executor is None:
            return
        mode, quality = self._retry_quality(jobs)
        task = self.tasks.create("retry-batch", mode.value, quality)
        group = ReleaseGroup(
            type=ReleaseType.VARIOUS,
            title="retry",
            artist="retry",
            jobs=list(jobs),
        )
        self._executor.submit(
            self._run_task,
            task.id,
            "retry-batch",
            mode,
            quality,
            None,
            None,
            [group],
        )

    def collect_startup_retry(self) -> list:
        """Prompt inline (Live already running) to retry saved failures."""
        records = self._load_retry_candidates()
        if not records:
            return []
        self._enter_prompt("startup")
        try:
            self.progress.log(
                "info",
                "Previous failure reasons: "
                f"{self._category_summary(records)}",
            )
            accepted = self.progress.ask_yn(
                "Retry "
                f"{self._pluralize(len(records), 'failed item', 'failed items')} "
                "from the previous session?",
                self._shutdown_event,
                default=True,
                hint="[Enter = Retry / Esc = Discard]",
                ack="Retry",
            )

            jobs = []
            if accepted:
                _console_log.info("User answered Y: resuming retry")
                jobs = [record["job"] for record in records]
                self._clear_retry_candidates()
            elif not self._shutdown_event.is_set():
                _console_log.info(
                    "User answered N: retry candidates discarded"
                )
                self._clear_retry_candidates()
            else:
                _console_log.info(
                    "Prompt interrupted: candidates kept"
                )
        finally:
            self._exit_prompt()
        self.flush_pending_tasks()
        return jobs

    def _session_file_exists(
        self, task: dict, item: dict,
    ) -> bool:
        path = item.get("path")
        if not path:
            return False
        base = task.get("base") or self._download_base()
        return (Path(base) / path).is_file()

    def _pending_session_items(
        self, task: dict,
    ) -> list[dict]:
        return [
            item
            for release in task.get("releases", [])
            for item in release.get("jobs", [])
            if item.get("state") in ("pending", "cancelled", "done")
            and not self._session_file_exists(task, item)
        ]

    def _groups_from_plan(
        self, task: dict, mode: DownloadMode, quality: str,
    ) -> list[ReleaseGroup]:
        base = task.get("base") or self._download_base()
        groups = []
        for release in task.get("releases", []):
            jobs = []
            for item in release.get("jobs", []):
                state = item.get("state")
                if state == "failed":
                    continue
                if (
                    state == "done"
                    and self._session_file_exists(task, item)
                ):
                    continue
                job = DownloadJob(
                    url=item["url"],
                    mode=mode,
                    title=item.get("title") or item["url"],
                    artist=(
                        item.get("artist")
                        or "Unknown Artist"
                    ),
                    context_artist=task.get("context_artist"),
                    album=item.get("album"),
                    album_artist=item.get("album_artist"),
                    year=item.get("year"),
                    upload_date=item.get("upload_date"),
                    track_number=item.get("track_number"),
                    release_type=(
                        ReleaseType(item["release_type"])
                        if item.get("release_type")
                        else None
                    ),
                    thumbnail_url=release.get(
                        "thumbnail_url"
                    ),
                )
                out_dir = item.get("output_dir")
                if out_dir:
                    job.output_dir = (
                        out_dir
                        if os.path.isabs(out_dir)
                        else str(Path(base) / out_dir)
                    )
                job.filename_template = item.get(
                    "filename_template"
                )
                if mode == DownloadMode.AUDIO:
                    job.audio_format = AudioFormat(quality)
                else:
                    job.video_quality = VideoQuality(quality)
                jobs.append(job)
            if jobs:
                groups.append(
                    ReleaseGroup(
                        type=ReleaseType(
                            release.get("type", "various")
                        ),
                        title=(
                            release.get("title") or "resume"
                        ),
                        artist=(
                            release.get("artist")
                            or "Unknown Artist"
                        ),
                        year=release.get("year"),
                        thumbnail_url=release.get(
                            "thumbnail_url"
                        ),
                        jobs=jobs,
                    )
                )
        return groups

    def _pending_session_tasks(
        self, tasks: list[dict],
    ) -> list[dict]:
        return [
            task
            for task in tasks
            if task.get("state") == "resolving"
            or self._pending_session_items(task)
        ]

    def _count_unfinished(self, tasks: list[dict]) -> int:
        return sum(
            max(1, len(self._pending_session_items(task)))
            for task in tasks
        )

    def unfinished_session_items(self) -> int:
        """Count items the next start would offer to resume."""
        return self._count_unfinished(
            self._pending_session_tasks(
                self._session.load()
            )
        )

    def collect_startup_session(self) -> list:
        tasks = self._session.load()
        pending = self._pending_session_tasks(tasks)
        if not pending:
            if tasks:
                self._session.clear()
            return []
        total = self._count_unfinished(pending)
        self._enter_prompt("startup")
        try:
            accepted = self.progress.ask_yn(
                "Resume "
                f"{self._pluralize(total, 'unfinished item', 'unfinished items')} "
                "from the previous session?",
                self._shutdown_event,
                default=True,
                hint="[Enter = Resume / Esc = Discard]",
                ack="Resume",
            )
        finally:
            self._exit_prompt()
        self.flush_pending_tasks()
        if accepted:
            return pending
        if not self._shutdown_event.is_set():
            self._session.clear()
        return []

    def resume_from_session(self, tasks) -> None:
        if not tasks or self._shutdown_event.is_set():
            return
        self._session.clear()
        resumed = 0
        for old in tasks:
            mode = DownloadMode(old["mode"])
            quality = old["quality"]
            if old.get("state") == "resolving":
                if self._resolve_executor is None:
                    continue
                task = self.tasks.create(
                    old["source_url"],
                    mode.value,
                    quality,
                )
                self._resolve_executor.submit(
                    self._resolve_then_run,
                    task.id,
                    old["source_url"],
                    mode,
                    quality,
                    old.get("video_sort"),
                    old.get("context_artist"),
                )
                resumed += 1
                continue
            base = old.get("base") or self._download_base()
            if base != self._download_base():
                self.progress.log(
                    "warning",
                    f"Resuming previous session in {base} "
                    "(download_folder changed)",
                )
            groups = self._groups_from_plan(
                old, mode, quality
            )
            total = sum(
                len(group.jobs) for group in groups
            )
            if total == 0 or self._executor is None:
                continue
            task = self.tasks.create(
                old["source_url"], mode.value, quality
            )
            self._session.register_task(
                self._session_task_plan(
                    task.id,
                    old["source_url"],
                    mode,
                    quality,
                    old.get("video_sort"),
                    old.get("context_artist"),
                    groups,
                    base=base,
                )
            )
            self._executor.submit(
                self._run_task,
                task.id,
                old["source_url"],
                mode,
                quality,
                old.get("video_sort"),
                old.get("context_artist"),
                groups,
                False,
                session_base=base,
            )
            resumed += 1
        if resumed:
            self.progress.log(
                "milestone",
                "Resuming "
                f"{self._pluralize(resumed, 'task', 'tasks')}",
            )

    def defer_session_resume(self, tasks) -> None:
        """Hold the resume plan until the retry batch finishes."""
        self._deferred_session = list(tasks) if tasks else None

    def _resume_deferred_session(self) -> bool:
        """Submit the deferred resume plan; True when submitted."""
        with self._all_done_lock:
            tasks = self._deferred_session
            self._deferred_session = None
        if not tasks or self._shutdown_event.is_set():
            return False
        pending = self._pending_session_tasks(tasks)
        if not pending:
            return False
        self.progress.log("milestone", "Resuming previous session")
        self.resume_from_session(pending)
        with self._all_done_lock:
            self._all_done_notified = False
        return True

    def resume_from_retry(self, jobs) -> None:
        """Submit saved jobs as a synthetic task through the pipeline."""
        if not jobs or self._shutdown_event.is_set():
            return
        if self._executor is None:
            return
        mode, quality = self._retry_quality(jobs)
        task = self.tasks.create("retry-session", mode.value, quality)
        group = ReleaseGroup(
            type=ReleaseType.VARIOUS,
            title="retry-session",
            artist="retry",
            jobs=list(jobs),
        )
        self.progress.log(
            "milestone",
            f"Resuming {self._pluralize(len(jobs), 'failed item', 'failed items')}",
        )
        self._executor.submit(
            self._run_task,
            task.id,
            "retry-session",
            mode,
            quality,
            None,
            None,
            [group],
        )
