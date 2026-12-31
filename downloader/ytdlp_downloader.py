"""yt-dlp based downloader with progress, timeout and date renaming."""

from __future__ import annotations

import hashlib
import logging
import os
import random
import re
import subprocess
import tempfile
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from core.failures import FailureCategory
from core.interfaces import IConfig, IDownloader, IProgressReporter
from core.models import DownloadJob, DownloadMode, ReleaseGroup
from core.naming import (
    DATE_PLACEHOLDER,
    DATE_PREFIX_PLACEHOLDER,
    date_prefix,
    format_date,
    titles_differ,
)
from downloader.pacing import (
    PacingBudget,
    RateLimitError,
    load_state,
    save_state,
)
from infra import integrity, ytdlp_cli
from infra.binaries import binary_name
from infra.config import (
    DEFAULTS,
    HARD_MAX_CONCURRENT_DOWNLOADS,
    read_float,
    read_int,
    read_minute_list,
)
from infra.riptheca_logging import get_logger

logger = logging.getLogger(__name__)

# Stall watchdog: a process is killed when it stops producing output,
# not when a wall-clock budget for the whole download expires.
_STALL_STARTUP_SECONDS = 60.0
_STALL_POSTPROCESS_SECONDS = 900.0
_STALL_POLL_SECONDS = 2.0
# Diagnostics only: a job that cannot get a gate slot keeps its progress
# row at total=None, which the panel renders as the pulsing "fetching"
# bar. Logged at DEBUG when the wait is long enough to be visible.
_GATE_WAIT_LOG_SECONDS = 3.0
_POSTPROCESS_MARKERS = (
    "[Merger]",
    "[VideoConvertor]",
    "[ExtractAudio]",
    "[Metadata]",
    "[EmbedThumbnail]",
)


class _StallWatchdog:
    """Terminate a yt-dlp process that stops reporting progress."""

    def __init__(
        self,
        proc: subprocess.Popen,
        on_stall: Callable[[], None],
        stall_seconds: float,
        *,
        startup_seconds: float = _STALL_STARTUP_SECONDS,
        postprocess_seconds: float = _STALL_POSTPROCESS_SECONDS,
    ) -> None:
        self._proc = proc
        self._on_stall = on_stall
        self._stall = stall_seconds
        self._startup = startup_seconds
        self._postprocess = postprocess_seconds
        self._lock = threading.Lock()
        self._started = time.monotonic()
        self._last = self._started
        self._seen_output = False
        self._in_postprocess = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name="riptheca-stall", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=1.0)

    def touch(self, line: str) -> None:
        with self._lock:
            self._last = time.monotonic()
            self._seen_output = True
            if not self._in_postprocess and any(
                marker in line for marker in _POSTPROCESS_MARKERS
            ):
                self._in_postprocess = True

    def stalled(self) -> bool:
        with self._lock:
            last = self._last
            seen = self._seen_output
            post = self._in_postprocess
        limit = (
            self._postprocess
            if post
            else (self._stall if seen else self._startup)
        )
        if limit <= 0:
            return False
        return time.monotonic() - last > limit

    def _run(self) -> None:
        while not self._stop.is_set() and self._proc.poll() is None:
            if self.stalled():
                self._on_stall()
                return
            self._stop.wait(_STALL_POLL_SECONDS)

# Trailing yt-dlp output lines kept for error classification.
_RECENT_LINES_MAXLEN = 20
# Print-to-file notices arrive after the real ERROR line and would
# evict it from the window (observed: "[info] Writing '%(title)s'").
_PRINT_NOTICE = re.compile(r"^\[info\] Writing ")
_BYTE_PCT = re.compile(r"\[download\]\s+([\d.]+)%")
_FRAG_PCT = re.compile(r"\(frag\s+(\d+)/(\d+)\)")
_TOTAL_SIZE = re.compile(
    r"of\s+~?\s*([\d.]+)\s*([KMGT]i?B)", re.IGNORECASE
)
_MIN_TOTAL_BYTES = 1024 * 1024
_SIZE_UNITS = {
    "B": 1,
    "KB": 1000,
    "MB": 1000**2,
    "GB": 1000**3,
    "TB": 1000**4,
    "KIB": 1024,
    "MIB": 1024**2,
    "GIB": 1024**3,
    "TIB": 1024**4,
}
_AUDIO_ONLY = ("none",)
_PROGRESS_TEMPLATE = (
    "download:RIPT|%(progress.status)s|%(info.format_id)s|"
    "%(info.vcodec)s|%(info.acodec)s|"
    "%(progress.downloaded_bytes)s|%(progress.total_bytes)s|"
    "%(progress.total_bytes_estimate)s|"
    "%(progress.fragment_index)s|%(progress.fragment_count)s"
)


class _RetryableDownloadError(RuntimeError):
    """Transient download failure that may succeed on retry."""

    def __init__(
        self,
        message: str,
        returncode: int,
        category: FailureCategory,
    ) -> None:
        super().__init__(message)
        self.returncode = returncode
        self.category = category


class _BotDetectionError(RuntimeError):
    """YouTube bot detection; requires cookies, not retryable."""

    category = FailureCategory.BOT


class _FormatUnavailableError(RuntimeError):
    """Requested format is unavailable; retrying will not help."""

    category = FailureCategory.FORMAT_UNAVAILABLE


class _ConversionError(RuntimeError):
    """Post-processing conversion failed; retrying will not help."""

    category = FailureCategory.CONVERSION


class _BrokenFileError(RuntimeError):
    """The media file on disk is corrupt; a forced re-download may fix it."""

    category = FailureCategory.BROKEN_FILE


class _JSChallengeError(RuntimeError):
    """yt-dlp could not solve the player JS challenge (n/sig)."""

    category = FailureCategory.JS_RUNTIME


class _GeoBlockedError(RuntimeError):
    """The uploader restricted this video to other countries."""

    category = FailureCategory.GEO_BLOCKED


def _last_error_line(lines: List[str]) -> str:
    """Return the last ``ERROR:`` line, else the last captured line."""
    for line in reversed(lines):
        if line.upper().startswith("ERROR:"):
            return line
    return lines[-1] if lines else ""


def _effective_percent(line: str) -> float | None:
    """Return a stable download percent, or None to skip the line.

    Fragmented HLS reports a byte percent against a growing size
    estimate, so the first line can be 100% of ~1KiB. Fragment
    progress is monotonic and must win while it is available.
    """
    pct = _BYTE_PCT.search(line)
    if pct is None:
        return None
    frag = _FRAG_PCT.search(line)
    if frag is not None:
        index = int(frag.group(1))
        count = int(frag.group(2))
        if count >= 2:
            return 100.0 * min(index, count) / count
    value = float(pct.group(1))
    if value >= 100.0:
        size = _TOTAL_SIZE.search(line)
        if size is not None:
            try:
                total = float(size.group(1)) * _SIZE_UNITS[
                    size.group(2).upper()
                ]
            except (KeyError, ValueError):
                total = 0.0
            if total < _MIN_TOTAL_BYTES:
                return None
    return value


def _job_tag(task_id: str) -> str:
    """Short stable tag used to correlate interleaved yt-dlp log lines."""
    return hashlib.sha1(task_id.encode("utf-8")).hexdigest()[:8]


def _progress_percent(
    line: str,
) -> tuple[str, float | None]:
    """Return (vcodec, percent) from a RIPT| progress line."""
    if not line.startswith("RIPT|"):
        return ("", None)
    parts = line.split("|")
    if len(parts) < 10:
        return ("", None)
    vcodec = parts[3]

    def _int(value: str) -> int | None:
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None

    downloaded = _int(parts[5])
    total = _int(parts[6])
    estimate = _int(parts[7])
    frag_index = _int(parts[8])
    frag_count = _int(parts[9])
    percent: float | None = None
    if (
        frag_count is not None
        and frag_count >= 2
        and frag_index is not None
    ):
        percent = 100.0 * min(
            frag_index, frag_count
        ) / frag_count
    elif downloaded is not None and total:
        percent = 100.0 * downloaded / total
    elif downloaded is not None and estimate:
        percent = min(
            100.0, 100.0 * downloaded / estimate
        )
    return (vcodec, percent)


class _CancelledError(RuntimeError):
    """Raised when a download is aborted because stop() was requested."""


class _DrainedError(Exception):
    """Raised when new work is skipped because Safe Quit drains."""


class _BatchAbortedError(Exception):
    """Raised when a bot wall stops the current batch admitting work."""


class DownloadGate:
    """Pause and concurrency gate for live yt-dlp slots.

    acquire() blocks while paused or while ``limit`` slots are in
    use. Lowering the limit lets in-flight downloads finish and
    only then admits new ones. DRAINING is reserved for Safe Quit.
    """

    def __init__(
        self,
        limit: int = 4,
        pacing: Optional[PacingBudget] = None,
        abort_event: Optional[threading.Event] = None,
    ) -> None:
        self._limit = self._clamp(limit)
        self._in_use = 0
        self._paused = False
        self._draining = False
        self._condition = threading.Condition()
        # Hourly download budget and rate-limit cooldown; a bare
        # PacingBudget() has no budget and no cooldown (unbounded).
        self._pacing = pacing if pacing is not None else PacingBudget()
        # Set by the downloader when YouTube answers with a bot wall.
        self._abort_event = abort_event

    @staticmethod
    def _clamp(value: int) -> int:
        return max(
            1,
            min(HARD_MAX_CONCURRENT_DOWNLOADS, int(value)),
        )

    def pause(self) -> None:
        with self._condition:
            self._paused = True
            self._condition.notify_all()

    def resume(self) -> None:
        with self._condition:
            self._paused = False
            self._condition.notify_all()

    def is_paused(self) -> bool:
        with self._condition:
            return self._paused

    def is_draining(self) -> bool:
        with self._condition:
            return self._draining

    def drain(self) -> None:
        with self._condition:
            self._draining = True
            self._paused = False
            self._condition.notify_all()

    def limit(self) -> int:
        with self._condition:
            return self._limit

    def _aborting(self) -> bool:
        """True while a bot wall stops the current batch admitting work.

        The abort is scoped to the bot pause: once the pause expires,
        starts are admitted again under the escalated pacing profile.
        """
        return (
            self._abort_event is not None
            and self._abort_event.is_set()
            and self._pacing.is_blocked()
        )

    def in_use(self) -> int:
        with self._condition:
            return self._in_use

    def set_limit(self, limit: int) -> None:
        with self._condition:
            self._limit = self._clamp(limit)
            self._condition.notify_all()

    def wait(self, stop_event: threading.Event) -> None:
        with self._condition:
            while self._paused or self._draining:
                if stop_event.is_set():
                    raise _CancelledError("Download cancelled")
                if self._draining:
                    raise _DrainedError("Download drained")
                if self._aborting():
                    raise _BatchAbortedError("Batch aborted")
                self._condition.wait(0.25)

    def acquire(self, stop_event: threading.Event) -> None:
        with self._condition:
            while True:
                if stop_event.is_set():
                    raise _CancelledError("Download cancelled")
                if self._draining:
                    raise _DrainedError("Download drained")
                if self._aborting():
                    raise _BatchAbortedError("Batch aborted")
                if (
                    not self._paused
                    and self._in_use < self._limit
                    and self._pacing.allow()
                ):
                    self._in_use += 1
                    return
                self._condition.wait(0.25)

    def release(self) -> None:
        with self._condition:
            self._in_use = max(0, self._in_use - 1)
            self._condition.notify()

    @contextmanager
    def slot(self, stop_event: threading.Event):
        self.acquire(stop_event)
        try:
            yield
        finally:
            self.release()


class YTDLPDownloader(IDownloader):
    """Downloads media jobs by invoking the yt-dlp executable."""

    def __init__(
        self,
        bin_dir: str = "bin",
        config: Optional[IConfig] = None,
        sleep_fn: Optional[Callable[[float], None]] = None,
        pacing_path: Optional[str] = None,
        integrity_index_path: Optional[str] = None,
    ) -> None:
        self.bin_dir = Path(bin_dir).resolve()
        self.ytdlp_path = str(self.bin_dir / binary_name("yt-dlp"))
        self.config = config
        self._sleep_fn = sleep_fn
        self._stop_event = threading.Event()
        self._proc_lock = threading.Lock()
        self._active_procs: set[subprocess.Popen] = set()
        # Written in stop() and read in _download_once, always under _proc_lock.
        self._stopping = False
        self._pacing = PacingBudget()
        self._pacing.set_budget(
            self._downloads_per_hour(),
            burst_minutes=self._download_burst_minutes(),
        )
        # Persistence is opt-in (main.py passes the path); None keeps
        # the budget in memory only.
        self._pacing_path = Path(pacing_path) if pacing_path else None
        self._restore_pacing_state()
        self._index = (
            integrity.IntegrityIndex(Path(integrity_index_path))
            if integrity_index_path
            else integrity.IntegrityIndex()
        )
        self._last_durations: dict[str, Optional[float]] = {}
        self._integrity_skip_warned = False
        self._rate_limit_hits = 0
        self._rate_limit_announced = False
        self._bot_announced = False
        self._bot_hits = 0
        self._bot_pause_until = 0.0
        self._probe_in_flight = False
        self._state_lock = threading.Lock()
        # Output paths owned by a live job (ADR 0018 follow-up): two
        # tasks that resolved the same release never write one file.
        self._claimed_paths: set[str] = set()
        self._claims_lock = threading.Lock()
        self._bot_abort = threading.Event()
        self._gate = DownloadGate(
            self._max_concurrent_downloads(),
            pacing=self._pacing,
            abort_event=self._bot_abort,
        )
        # Audio runs a short pacing profile until a 403/429 shows up.
        self._sleep_escalated = False
        self._download_pool = ThreadPoolExecutor(
            max_workers=HARD_MAX_CONCURRENT_DOWNLOADS,
            thread_name_prefix="riptheca-dl",
        )

    # ------------------------------------------------------------ API
    def stop(self) -> None:
        """Request cancellation; tree-kill every active yt-dlp process."""
        self._stop_event.set()
        self._save_pacing_state()
        with self._proc_lock:
            self._stopping = True
            procs = list(self._active_procs)
        for proc in procs:
            if proc.poll() is None:
                self._terminate_proc(proc)
        self._download_pool.shutdown(wait=False, cancel_futures=True)

    def is_stopped(self) -> bool:
        """Return True if stop() has been called on this downloader."""
        return self._stop_event.is_set()

    def pause(self) -> None:
        """Pause new downloads; active ones finish normally."""
        self._gate.pause()

    def resume(self) -> None:
        """Release downloads waiting at the pause gate."""
        self._gate.resume()

    def is_paused(self) -> bool:
        return self._gate.is_paused()

    def set_concurrency(self, limit: int) -> None:
        """Apply a new live download limit."""
        self._gate.set_limit(limit)

    def concurrency(self) -> int:
        return self._gate.limit()

    def refresh_pacing(self) -> None:
        """Re-apply pacing after a session profile switch (F4/F5).

        The gate limit and the hourly bucket are fixed at construction,
        so a profile change has to push them again; every other pacing
        value is read from config on each use.
        """
        self._gate.set_limit(self._max_concurrent_downloads())
        self._pacing.set_budget(
            self._downloads_per_hour(),
            burst_minutes=self._download_burst_minutes(),
        )

    def drain(self) -> None:
        """Stop starting new downloads; in-flight ones finish."""
        self._gate.drain()

    def is_draining(self) -> bool:
        return self._gate.is_draining()

    def is_rate_limited(self) -> bool:
        """True while a YouTube rate-limit cooldown blocks new starts."""
        return self._pacing.is_blocked()

    def rate_limit_until(self) -> float:
        """Epoch seconds when the cooldown lifts; 0.0 when free."""
        return self._pacing.block_until()

    def force_resume(self) -> bool:
        """Arm a one-download probe out of the rate-limit cooldown.

        Returns True when a probe was armed; False while a probe is
        already in flight or nothing is blocked.
        """
        with self._state_lock:
            if self._probe_in_flight:
                return False
            if not self._pacing.arm_probe():
                return False
            self._probe_in_flight = True
        return True

    def _downloads_per_hour(self) -> int:
        """Hourly download budget; 0 disables the proactive gate."""
        return read_int(
            self.config,
            "max_downloads_per_hour",
            int(DEFAULTS["max_downloads_per_hour"]),
            minimum=0,
        )

    def _download_burst_minutes(self) -> int:
        """Burst of the hourly budget in minutes (ADR 0017)."""
        return read_int(
            self.config,
            "download_burst_minutes",
            int(DEFAULTS["download_burst_minutes"]),
            minimum=1,
            maximum=60,
        )

    def _restore_pacing_state(self) -> None:
        """Seed the bucket and the cooldown from the previous session."""
        if self._pacing_path is None:
            return
        state = load_state(self._pacing_path)
        if state is not None:
            self._pacing.restore(*state)

    def _save_pacing_state(self) -> None:
        if self._pacing_path is None:
            return
        save_state(
            self._pacing_path,
            self._pacing.tokens(),
            self._pacing.block_until(),
        )

    def _note_rate_limit(self, probe: bool = False) -> float:
        """Open the breaker: drain the budget, raise the cooldown ladder.

        A failed manual probe re-arms the current rung instead of
        escalating: the user only confirmed the ban, not a new hit.
        """
        with self._state_lock:
            if not probe:
                self._rate_limit_hits += 1
            ladder = read_minute_list(
                self.config, "rate_limit_cooldown_minutes"
            )
            rung = max(1, min(self._rate_limit_hits, len(ladder)))
            cooldown = ladder[rung - 1]
        deadline = self._pacing.rate_limit_hit(cooldown)
        self._save_pacing_state()
        logger.warning(
            "YouTube rate limit hit; downloads paused until %s",
            time.strftime("%H:%M", time.localtime(deadline)),
        )
        return deadline

    def _note_bot_detection(self) -> float:
        """Abort the batch and pause; a bot wall is not per-item.

        Every further start of the same session hits the same wall, so
        the gate stops admitting work for the current batch, the audio
        pacing profile escalates to the configured intervals and the
        pause walks a ladder on repeated waves.
        """
        with self._state_lock:
            self._sleep_escalated = True
            now = time.time()
            # One rung per wave: jobs already in flight report the same
            # wall and must not walk the ladder on their own.
            if now >= self._bot_pause_until:
                self._bot_hits += 1
            ladder = read_minute_list(
                self.config, "bot_cooldown_minutes"
            )
            rung = max(1, min(self._bot_hits, len(ladder)))
            cooldown = ladder[rung - 1]
            self._bot_pause_until = now + cooldown
        self._bot_abort.set()
        deadline = self._pacing.soft_block(cooldown)
        self._save_pacing_state()
        logger.warning(
            "YouTube bot detection; batch aborted, new downloads "
            "paused until %s",
            time.strftime("%H:%M", time.localtime(deadline)),
        )
        return deadline

    def _announce_bot_detection(
        self, progress_reporter: IProgressReporter
    ) -> None:
        with self._state_lock:
            if self._bot_announced:
                return
            self._bot_announced = True
        progress_reporter.log(
            "warning",
            "YouTube flagged us as a bot — batch paused. "
            "Set up cookies in config.cfg if this keeps happening",
        )

    def _announce_rate_limit(
        self, progress_reporter: IProgressReporter, probe: bool = False
    ) -> None:
        with self._state_lock:
            if not probe:
                if self._rate_limit_announced:
                    return
                self._rate_limit_announced = True
        until = self._pacing.block_until()
        stamp = time.strftime("%H:%M", time.localtime(until))
        if probe:
            text = f"Still rate-limited — pausing until {stamp}"
        else:
            text = (
                "YouTube rate limit — pausing downloads until "
                f"{stamp} (press F3 to try now)"
            )
        progress_reporter.log("warning", text)

    def _finish_rate_limit_pause(
        self, progress_reporter: IProgressReporter
    ) -> None:
        """A successful download lifts the cooldown and resets the ladder."""
        was_blocked = self._pacing.is_blocked()
        self._pacing.clear_block()
        if was_blocked:
            self._save_pacing_state()
        with self._state_lock:
            self._probe_in_flight = False
            if not self._rate_limit_announced:
                return
            self._rate_limit_announced = False
        progress_reporter.log(
            "info", "Rate limit pause over - resuming"
        )

    def _announce_resume(
        self, progress_reporter: IProgressReporter
    ) -> None:
        """Emit one info line when a job passes an expired cooldown."""
        with self._state_lock:
            if not self._rate_limit_announced:
                return
            if self._pacing.is_blocked():
                return
            self._rate_limit_announced = False
        progress_reporter.log("info", "Rate limit pause over - resuming")

    @staticmethod
    def _is_rate_limit_text(stderr_lower: str) -> bool:
        """YouTube announces a rate limit with these markers."""
        if (
            "rate-limited" in stderr_lower
            or "rate limit" in stderr_lower
            or "too many requests" in stderr_lower
            or "http error 429" in stderr_lower
            or "429: too many requests" in stderr_lower
        ):
            return True
        return (
            "content isn" in stderr_lower
            and "try again later" in stderr_lower
        )

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen) -> None:
        """Kill the running download process and its children."""
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            return
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()

    @staticmethod
    def _task_id(job: DownloadJob) -> str:
        """Unique progress-bar key: url plus effective format/quality."""
        if job.mode == DownloadMode.AUDIO:
            fmt = job.audio_format.value if job.audio_format else "mp3"
        else:
            fmt = (
                job.video_quality.value
                if job.video_quality
                else "BESTp"
            )
        return f"{job.url}#{job.mode.value}#{fmt}"

    def download(
        self,
        job: DownloadJob,
        progress_reporter: IProgressReporter,
        *,
        force_overwrite: bool = False,
    ) -> str:
        """Download a single job, retrying transient failures."""
        task_id = self._task_id(job)
        attempts = self._retry_attempts()
        sleep_seconds = self._retry_sleep_seconds()
        outcome = "failed"
        started = time.monotonic()
        try:
            for attempt in range(attempts + 1):
                if self._stop_event.is_set():
                    raise _CancelledError("Download cancelled")
                try:
                    result = self._download_once(
                        job,
                        progress_reporter,
                        task_id,
                        force_overwrite=force_overwrite,
                    )
                except (
                    _CancelledError,
                    _DrainedError,
                    _BatchAbortedError,
                ):
                    outcome = "cancelled"
                    raise
                except RateLimitError:
                    self._announce_rate_limit(
                        progress_reporter, probe=self._probe_in_flight
                    )
                    self._probe_in_flight = False
                    raise
                except _BotDetectionError:
                    self._note_bot_detection()
                    self._announce_bot_detection(progress_reporter)
                    raise
                except _RetryableDownloadError as exc:
                    if attempt < attempts:
                        logger.warning(
                            "transient failure, retry %d/%d for %s: %s",
                            attempt + 1,
                            attempts,
                            job.url,
                            exc,
                        )
                        self._safe_sleep(sleep_seconds)
                        continue
                    if exc.category is FailureCategory.HTTP_429:
                        self._note_rate_limit(probe=self._probe_in_flight)
                        self._announce_rate_limit(
                            progress_reporter, probe=self._probe_in_flight
                        )
                        self._probe_in_flight = False
                    raise
                outcome = "done"
                self._rate_limit_hits = 0
                self._bot_hits = 0
                self._bot_pause_until = 0.0
                self._bot_abort.clear()
                self._bot_announced = False
                self._finish_rate_limit_pause(progress_reporter)
                return result
            raise RuntimeError("unreachable")
        finally:
            logger.info(
                "job %s in %.1f s: %s",
                outcome,
                time.monotonic() - started,
                job.url,
            )
            progress_reporter.finish_task(
                task_id, outcome=outcome
            )

    def _download_once(
        self,
        job: DownloadJob,
        progress_reporter: IProgressReporter,
        task_id: str,
        *,
        force_overwrite: bool = False,
    ) -> str:
        """Run one yt-dlp invocation; the progress row appears at the slot.

        The row is created only once the download gate is held: a job
        that merely waits for a slot must not show a pulsing
        "fetching" bar. Retry and finish bookkeeping stays in
        ``download``.
        """
        gate_wait_started = time.monotonic()
        self._gate.wait(self._stop_event)
        out_dir = Path(job.output_dir) if job.output_dir else Path.cwd()
        out_dir.mkdir(parents=True, exist_ok=True)
        base_name = job.filename_template or (
            f"{job.title}.{self._expected_ext(job)}"
        )
        template = str(out_dir / base_name)
        stall_seconds = self._stall_timeout_seconds()
        tag = _job_tag(task_id)

        files_json = self._make_tmp(".files.txt")
        upload_date = self._make_tmp(".upload_date.txt")
        release_date = self._make_tmp(".release_date.txt")
        release_year = self._make_tmp(".release_year.txt")
        actual_title = self._make_tmp(".title.txt")
        duration = self._make_tmp(".duration.txt")

        # Args are built inside the slot: -N for video depends on how many
        # downloads are live right now, so the gate must be acquired first.
        args: List[str] = []

        timed_out = threading.Event()
        watchdog = None
        proc = None
        recent_lines = deque(maxlen=_RECENT_LINES_MAXLEN)
        try:
            with self._gate.slot(self._stop_event):
                progress_reporter.start_task(task_id, job.title)
                waited = time.monotonic() - gate_wait_started
                if waited >= _GATE_WAIT_LOG_SECONDS:
                    logger.debug(
                        "[%s] waited %.1fs for a download slot "
                        "(in_use=%s limit=%s)",
                        tag,
                        waited,
                        self._gate.in_use(),
                        self._gate.limit(),
                    )
                self._announce_resume(progress_reporter)
                args = (
                    [self.ytdlp_path]
                    + self._common_args(job)
                    + self._mode_args(job)
                    + ["-o", template]
                    + self._overwrite_args(force_overwrite)
                    + [
                        "--print-to-file", "after_move:filepath", files_json,
                        "--print-to-file", "upload_date", upload_date,
                        "--print-to-file", "release_date", release_date,
                        "--print-to-file", "release_year", release_year,
                        "--print-to-file", "after_move:title", actual_title,
                        "--print-to-file", "duration", duration,
                        job.url,
                    ]
                )
                if self.config is not None and self.config.get("debug"):
                    get_logger("ytdlp").debug(
                        "[%s] START %s", tag, job.url
                    )
                    get_logger("ytdlp").debug(
                        "[%s] yt-dlp command: %s",
                        tag,
                        subprocess.list2cmdline(args),
                    )
                if job.mode == DownloadMode.VIDEO:
                    get_logger("ytdlp").info(
                        "[%s] video fragments=%s gate_in_use=%s",
                        tag,
                        args[args.index("-N") + 1],
                        self._gate.in_use(),
                    )
                proc = subprocess.Popen(
                    args,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    env=self._get_env(),
                )
                with self._proc_lock:
                    self._active_procs.add(proc)
                    need_kill = self._stopping
                if need_kill or self._stop_event.is_set():
                    try:
                        self._terminate_proc(proc)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "terminate after stop failed for %s: %s",
                            job.url,
                            exc,
                        )
                    raise _CancelledError("Download cancelled")
                if stall_seconds > 0:
                    watchdog = _StallWatchdog(
                        proc,
                        lambda: self._on_timeout(proc, timed_out),
                        stall_seconds,
                    )
                    watchdog.start()

                if proc.stdout is not None:
                    saw_template = False
                    for raw_line in ytdlp_cli.iter_child_lines(
                        proc.stdout
                    ):
                        line = raw_line.strip()
                        if not line:
                            continue
                        if watchdog is not None:
                            watchdog.touch(line)
                        vcodec, template_pct = _progress_percent(line)
                        if vcodec or template_pct is not None:
                            saw_template = True
                        if template_pct is not None:
                            if not (
                                job.mode == DownloadMode.VIDEO
                                and vcodec in _AUDIO_ONLY
                            ):
                                progress_reporter.update_task(
                                    task_id, template_pct
                                )
                        elif not saw_template:
                            percent = _effective_percent(line)
                            if percent is not None:
                                progress_reporter.update_task(
                                    task_id, percent
                                )
                        # Keep the window for diagnostics: progress lines
                        # and print notices must not evict the ERROR line.
                        if (
                            not _BYTE_PCT.search(line)
                            and not line.startswith("RIPT|")
                            and not _PRINT_NOTICE.match(line)
                        ):
                            recent_lines.append(line)
                        if self.config is not None and self.config.get("debug"):
                            get_logger("ytdlp").debug(
                                "[%s] %s", tag, line
                            )

                proc.wait()

                if self._stop_event.is_set():
                    raise _CancelledError("Download cancelled")
                if timed_out.is_set():
                    raise _RetryableDownloadError(
                        f"yt-dlp stalled: no progress for "
                        f"{stall_seconds:g}s for {job.url}",
                        proc.returncode if proc.returncode is not None else -1,
                        FailureCategory.TIMEOUT,
                    )
                if proc.returncode != 0:
                    tail = list(recent_lines)
                    stderr_tail = "\n".join(tail).lower()
                    error_line = _last_error_line(tail)
                    # yt-dlp can finalise the output and still exit
                    # non-zero (a skipped HLS fragment); the file must
                    # not sit on disk for the next retry pass.
                    produced = self._read_first_line(files_json)
                    if produced:
                        get_logger("ytdlp").warning(
                            "discarding output of failed job %s: %s",
                            job.url,
                            produced,
                        )
                        self._cleanup_tmp(produced)
                    # Evidence survives debug=false and --no-warnings.
                    get_logger("ytdlp").warning(
                        "yt-dlp failed for %s (rc=%s); last output:\n%s",
                        job.url,
                        proc.returncode,
                        "\n".join(tail),
                    )
                    raise self._classify_error(
                        stderr_tail, error_line, proc.returncode, job.url
                    )

                final_path = self._read_first_line(files_json) or ""
                if not final_path:
                    raise RuntimeError(
                        f"yt-dlp did not output final file path for {job.url}"
                    )

                final_path = self._maybe_apply_date_prefix(
                    final_path,
                    upload_date_path=upload_date,
                    release_date_path=release_date,
                    release_year_path=release_year,
                    is_playlist=job.is_playlist,
                )
                downloaded_title = self._read_first_line(actual_title)
                if self._title_mismatch(job.title, downloaded_title):
                    logger.warning(
                        "title mismatch for %s: resolved %r, "
                        "downloaded %r",
                        job.url,
                        job.title,
                        downloaded_title,
                    )
                self._store_duration(task_id, duration)
                return final_path
        finally:
            with self._proc_lock:
                if proc is not None:
                    self._active_procs.discard(proc)
            if watchdog is not None:
                watchdog.stop()
            self._cleanup_tmp(
                files_json,
                upload_date,
                release_date,
                release_year,
                actual_title,
                duration,
            )

    def _classify_error(
        self,
        stderr_lower: str,
        last_line: str,
        returncode: int,
        url: str,
    ) -> Exception:
        """Map a failed run to a retryable or fatal exception."""
        # yt-dlp records an ERROR from an internal retry and then
        # succeeds; only the final ERROR line names the real cause.
        # Non-ERROR lines stay: rate-limit markers live there.
        lines = stderr_lower.splitlines()
        final_error = _last_error_line(lines)
        stderr_lower = "\n".join(
            line
            for line in lines
            if "po token" not in line
            and "sabr-only" not in line
            and (
                line is final_error
                or not line.upper().startswith("ERROR:")
            )
        )
        # Geo restriction is deterministic and its tail embeds a huge
        # country list, so it is matched before the numeric branches.
        # Every marker is ASCII on purpose: the merged pipe can carry
        # U+FFFD in place of non-ASCII text.
        if any(
            marker in stderr_lower
            for marker in (
                "available in your country",
                "blocked it in your country",
                "unavailable in your location",
                "not available in your location",
            )
        ):
            return _GeoBlockedError(
                f"yt-dlp geo-blocked for {url}: {last_line}"
            )
        if (
            "sign in to confirm" in stderr_lower
            or "not a bot" in stderr_lower
        ):
            return _BotDetectionError(
                f"yt-dlp bot detection for {url}: {last_line}"
            )
        if any(
            marker in stderr_lower
            for marker in (
                "http error 403",
                "403: forbidden",
                "403 forbidden",
                "status code 403",
            )
        ):
            self._sleep_escalated = True
            return _RetryableDownloadError(
                f"yt-dlp HTTP 403 for {url}",
                returncode,
                FailureCategory.HTTP_403,
            )
        if any(
            marker in stderr_lower
            for marker in (
                "http error 429",
                "429: too many requests",
                "status code 429",
                "too many requests",
            )
        ):
            self._sleep_escalated = True
            return _RetryableDownloadError(
                f"yt-dlp HTTP 429 for {url}",
                returncode,
                FailureCategory.HTTP_429,
            )
        if self._is_rate_limit_text(stderr_lower):
            self._sleep_escalated = True
            self._note_rate_limit(probe=self._probe_in_flight)
            return RateLimitError(
                f"yt-dlp rate limit for {url}: {last_line}"
            )
        if "timed out" in stderr_lower or "timeout" in stderr_lower:
            return _RetryableDownloadError(
                f"yt-dlp timeout for {url}",
                returncode,
                FailureCategory.TIMEOUT,
            )
        if any(
            marker in stderr_lower
            for marker in (
                "connection aborted",
                "connection reset",
                "connectionreseterror",
                "connectionabortederror",
                "connection refused",
                "remotedisconnected",
                "incompleteread",
                "eof occurred in violation of protocol",
                "got error: 0 bytes read",
                "did not get any data blocks",
                "fragment not found",
                "skipping fragment",
            )
        ):
            return _RetryableDownloadError(
                f"yt-dlp network error for {url}: {last_line}",
                returncode,
                FailureCategory.NETWORK,
            )
        if "requested format is not available" in stderr_lower:
            return _FormatUnavailableError(
                f"yt-dlp format unavailable for {url}: {last_line}"
            )
        if (
            "unable to obtain file audio codec" in stderr_lower
            or "file is corrupt" in stderr_lower
            or "invalid data found when processing input" in stderr_lower
        ):
            return _BrokenFileError(
                f"yt-dlp broken file for {url}: {last_line}"
            )
        if "conversion failed" in stderr_lower or (
            "postprocessing" in stderr_lower
            and "conversion" in stderr_lower
        ):
            return _ConversionError(
                f"yt-dlp conversion failed for {url}: {last_line}"
            )
        if (
            "n challenge solving failed" in stderr_lower
            or "signature solving failed" in stderr_lower
        ):
            return _JSChallengeError(
                f"yt-dlp JS challenge failed for {url}: {last_line}"
            )
        if "only images are available" in stderr_lower:
            return _FormatUnavailableError(
                f"yt-dlp found no downloadable stream for {url}: "
                f"{last_line}"
            )
        return RuntimeError(
            f"yt-dlp failed to download {url} "
            f"(returncode {returncode}): {last_line}"
        )

    def _safe_sleep(self, seconds: float) -> None:
        """Sleep in small chunks, aborting early on cancellation."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self._stop_event.is_set():
                raise _CancelledError("Download cancelled")
            time.sleep(0.2)

    def _retry_attempts(self) -> int:
        return read_int(
            self.config,
            "job_retries",
            DEFAULTS["job_retries"],
            minimum=0,
            maximum=5,
        )

    def _retry_sleep_seconds(self) -> int:
        return read_int(
            self.config,
            "job_retry_sleep_seconds",
            DEFAULTS["job_retry_sleep_seconds"],
            minimum=0,
            maximum=60,
        )

    def _ytdlp_retry_sleep_seconds(self) -> int:
        return read_int(
            self.config,
            "ytdlp_retry_sleep_seconds",
            DEFAULTS["ytdlp_retry_sleep_seconds"],
            minimum=0,
            maximum=60,
        )

    def _claim_output(self, job: DownloadJob) -> Optional[str]:
        """Claim the job's output path; None when another job owns it.

        An empty string means the job has no resolved path yet and is
        not tracked.
        """
        if not job.output_dir or not job.filename_template:
            return ""
        key = str(Path(job.output_dir) / job.filename_template)
        with self._claims_lock:
            if key in self._claimed_paths:
                return None
            self._claimed_paths.add(key)
        return key

    def _release_output(self, key: str) -> None:
        """Release a path claimed by ``_claim_output``."""
        if not key:
            return
        with self._claims_lock:
            self._claimed_paths.discard(key)

    def _run_job_safe(
        self,
        job: DownloadJob,
        reporter: IProgressReporter,
        on_job_complete: Optional[Callable[[DownloadJob, str], None]],
        on_job_failed: Optional[
            Callable[[DownloadJob, str, FailureCategory], None]
        ],
    ) -> Tuple[
        bool, Optional[str], Optional[str], FailureCategory | None
    ]:
        """Claim the target path, run the job, release the claim."""
        claim = self._claim_output(job)
        if claim is None:
            logger.info(
                "skip %s: another task is downloading this path",
                job.filename_template,
            )
            return (False, None, None, None)
        try:
            return self._run_claimed_job(
                job, reporter, on_job_complete, on_job_failed
            )
        finally:
            self._release_output(claim)

    def _run_claimed_job(
        self,
        job: DownloadJob,
        reporter: IProgressReporter,
        on_job_complete: Optional[Callable[[DownloadJob, str], None]],
        on_job_failed: Optional[
            Callable[[DownloadJob, str, FailureCategory], None]
        ],
    ) -> Tuple[
        bool, Optional[str], Optional[str], FailureCategory | None
    ]:
        try:
            path = self._download_verified(job, reporter)
        except (_DrainedError, _BatchAbortedError):
            return (False, None, None, None)
        except _CancelledError:
            raise
        except RuntimeError as exc:
            msg = str(exc)
            category = getattr(
                exc, "category", FailureCategory.UNKNOWN
            )
            if on_job_failed is not None:
                on_job_failed(job, msg, category)
            return (False, None, msg, category)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            if on_job_failed is not None:
                on_job_failed(job, msg, FailureCategory.UNKNOWN)
            return (False, None, msg, FailureCategory.UNKNOWN)
        # Isolated postprocess path: any exception from the caller's
        # on_job_complete (e.g. PostProcessor.process ValueError on an
        # unsupported container) becomes a POSTPROCESS failure, not a
        # batch abort.
        if on_job_complete is not None:
            try:
                on_job_complete(job, path)
            except Exception as exc:  # noqa: BLE001
                msg = f"postprocess: {exc}"
                if not os.path.exists(path):
                    msg += (
                        f" [downloaded file not visible to the app: "
                        f"{path}; the path may exceed the Windows limit]"
                    )
                logger.warning(
                    "postprocess failed for %s: %s", job.url, exc
                )
                if on_job_failed is not None:
                    on_job_failed(
                        job, msg, FailureCategory.POSTPROCESS
                    )
                return (False, None, msg, FailureCategory.POSTPROCESS)
        return (True, path, None, FailureCategory.UNKNOWN)

    def _download_verified(
        self, job: DownloadJob, reporter: IProgressReporter
    ) -> str:
        """Download a job and verify the file; one forced retry on damage."""
        try:
            path = self.download(job, reporter)
        except _BrokenFileError as exc:
            return self._forced_redownload(job, reporter, str(exc))
        problem = self._verify_downloaded_file(job, path)
        if problem is None:
            return path
        return self._forced_redownload(job, reporter, problem)

    def _forced_redownload(
        self,
        job: DownloadJob,
        reporter: IProgressReporter,
        problem: str,
    ) -> str:
        if not self._auto_overwrite_broken():
            raise _BrokenFileError(
                f"integrity check failed for {job.url}: {problem}"
            )
        logger.warning(
            "Integrity check failed for %s: %s - re-downloading "
            "with --force-overwrites",
            job.url,
            problem,
        )
        try:
            path = self.download(job, reporter, force_overwrite=True)
        except _BrokenFileError as exc:
            raise _BrokenFileError(
                f"integrity check failed for {job.url} after forced "
                f"re-download: {exc}"
            ) from exc
        remaining = self._verify_downloaded_file(job, path)
        if remaining is not None:
            raise _BrokenFileError(
                f"integrity check failed for {job.url} after forced "
                f"re-download: {remaining}"
            )
        return path

    def _auto_overwrite_broken(self) -> bool:
        if self.config is None:
            return True
        return bool(self.config.get("overwrite_broken", True))

    def _verify_downloaded_file(
        self, job: DownloadJob, path: str
    ) -> Optional[str]:
        """Run the inline L1+L3 check; return a problem text or None."""
        target = Path(path)
        if not target.is_file() or not self._integrity_available():
            return None
        kind = "video" if job.mode == DownloadMode.VIDEO else "audio"
        rel = integrity.relative_key(self._download_base(), target)
        problems = integrity.check_file(
            target,
            self.bin_dir,
            kind=kind,
            expected=self._fresh_reference(target, job),
            deep=False,
        )
        if problems:
            return "; ".join(
                f"{problem.level}: {problem.reason}"
                for problem in problems
            )
        self._record_integrity_index(job, target, rel)
        return None

    def _fresh_reference(
        self, target: Path, job: DownloadJob
    ) -> Optional[dict]:
        """Return the L3 reference from the just-reported download.

        A stored ``IntegrityIndex`` record may describe an earlier file
        at the same path, so the inline check compares the fresh file
        with the duration yt-dlp reported for this download instead.
        The fresh reference is recorded after the check passes.
        """
        try:
            size = target.stat().st_size
        except OSError:
            return None
        with self._state_lock:
            duration = self._last_durations.get(
                self._task_id(job)
            )
        if duration is None or duration <= 0:
            return None
        return {"duration": float(duration), "size": size}

    def _integrity_available(self) -> bool:
        missing = integrity.missing_binaries(self.bin_dir)
        if not missing:
            return True
        if not self._integrity_skip_warned:
            self._integrity_skip_warned = True
            logger.warning(
                "Integrity check skipped: %s not found in %s",
                ", ".join(missing),
                self.bin_dir,
            )
        return False

    def _record_integrity_index(
        self, job: DownloadJob, target: Path, rel: str
    ) -> None:
        try:
            size = target.stat().st_size
        except OSError:
            return
        with self._state_lock:
            duration = self._last_durations.get(self._task_id(job))
        self._index.record(rel, duration=duration, size=size)

    def move_index_entry(self, old_path: str, new_path: str) -> bool:
        """Move an integrity reference after a rename; True when moved."""
        base = self._download_base()
        old_rel = integrity.relative_key(base, Path(old_path))
        new_rel = integrity.relative_key(base, Path(new_path))
        if self._index.rename(old_rel, new_rel):
            self._index.flush()
            return True
        return False

    def _download_base(self) -> Path:
        folder = "~/Downloads"
        if self.config is not None:
            folder = str(
                self.config.get("download_folder", folder) or folder
            )
        return Path(os.path.expanduser(folder))

    def _store_duration(self, task_id: str, duration_path: str) -> None:
        raw = self._read_first_line(duration_path)
        value: Optional[float] = None
        if raw is not None:
            try:
                parsed = float(raw)
            except ValueError:
                parsed = 0.0
            if parsed > 0:
                value = parsed
        with self._state_lock:
            self._last_durations[task_id] = value

    def download_group_resilient(
        self,
        group: ReleaseGroup,
        progress_reporter: IProgressReporter,
        on_job_complete: Optional[
            Callable[[DownloadJob, str], None]
        ] = None,
        on_job_failed: Optional[
            Callable[[DownloadJob, str, FailureCategory], None]
        ] = None,
    ) -> Tuple[
        List[str], List[Tuple[DownloadJob, str, FailureCategory]]
    ]:
        """Download every job; collect per-job failures instead of raising.

        Exceptions from ``on_job_complete`` are captured as per-job
        postprocess failures (POSTPROCESS category, non-retryable);
        ``_CancelledError`` still propagates.
        """
        if self._stop_event.is_set():
            raise _CancelledError("Download cancelled")
        jobs = list(group.jobs)
        if not jobs:
            return [], []
        sleep_min, sleep_max = self._sleep_bounds()
        _sleep = self._sleep_fn or time.sleep
        futures = [
            self._download_pool.submit(
                self._run_job_safe,
                job, progress_reporter,
                on_job_complete, on_job_failed,
            )
            for job in jobs
        ]
        paths: List[str] = []
        failures: List[Tuple[DownloadJob, str, FailureCategory]] = []

        sleep_countdown = self._gate.limit()
        try:
            for job, fut in zip(jobs, futures):
                if self._stop_event.is_set():
                    raise _CancelledError("Download cancelled")
                ok, path, err, category = fut.result()
                if ok and path is not None:
                    paths.append(path)
                elif category is None:
                    continue
                else:
                    failures.append(
                        (job, err or "unknown error", category)
                    )
                sleep_countdown -= 1
                if (
                    sleep_countdown <= 0
                    and not self._stop_event.is_set()
                ):
                    _sleep(random.uniform(sleep_min, sleep_max))
                    sleep_countdown = self._gate.limit()
        finally:
            for fut in futures:
                if not fut.done():
                    fut.cancel()
        return paths, failures

    # ------------------------------------------------------- arg build
    def _common_args(self, job: DownloadJob) -> List[str]:
        # Warnings (SABR-only, PO Token, JS challenge) are the only
        # trail explaining an empty format list; keeping them costs
        # nothing because they only reach the yt-dlp log file.
        args: List[str] = ["--newline"]
        # yt-dlp's cache dir comes from ytdlp_cli.base_args (shared);
        # the retry trio is shared with the resolver (ytdlp_cli.retry_args).
        args += ytdlp_cli.retry_args(self.config)
        args += ytdlp_cli.base_args(
            self.bin_dir,
            node_available=self._node_available,
        )

        if self.config is not None:
            if self.config.get("geo_bypass", True):
                args.append("--geo-bypass")
            args += self._sleep_args(job)
            args += [
                "--retry-sleep",
                str(self._ytdlp_retry_sleep_seconds()),
            ]
            args += ytdlp_cli.client_args(self.config, job.mode)

        args += self._cookie_args()

        if self.config is not None and job.mode == DownloadMode.VIDEO:
            if self.config.get("general_embed_metadata", True):
                args.append("--embed-metadata")
            if self.config.get("video_embed_chapters", True):
                args.append("--embed-chapters")

        args += ["--progress-template", _PROGRESS_TEMPLATE]

        return args

    def _sleep_args(self, job: DownloadJob) -> List[str]:
        """Pacing flags: audio keeps the audio_* profile until escalation."""
        if self.config is None:
            return []
        if job.mode == DownloadMode.AUDIO and not self._sleep_escalated:
            requests = read_float(
                self.config,
                "audio_sleep_requests",
                float(DEFAULTS["audio_sleep_requests"]),
                minimum=0.0,
                maximum=10.0,
            )
            low = read_int(
                self.config,
                "audio_min_sleep_interval",
                int(DEFAULTS["audio_min_sleep_interval"]),
                minimum=0,
                maximum=60,
            )
            high = read_int(
                self.config,
                "audio_max_sleep_interval",
                int(DEFAULTS["audio_max_sleep_interval"]),
                minimum=0,
                maximum=60,
            )
        else:
            requests = self.config.get("sleep_requests", 0.5)
            low = self.config.get("min_sleep_interval", 1)
            high = self.config.get("max_sleep_interval", 5)
        if high < low:
            high = low
        return [
            "--sleep-requests",
            str(requests),
            "--sleep-interval",
            str(low),
            "--max-sleep-interval",
            str(high),
        ]

    def _fragments_for_video(self) -> int:
        """Fragments for one video: the budget shared across live slots.

        Called after the slot is acquired, so ``in_use`` includes this
        download: a single video on an idle gate gets the ceiling, a
        full gate gets budget/slots.
        """
        budget = (
            read_int(self.config, "fragment_budget", 36, minimum=3, maximum=48)
            if self.config is not None
            else 36
        )
        ceiling = (
            read_int(
                self.config,
                "max_fragments_per_file",
                8,
                minimum=1,
                maximum=16,
            )
            if self.config is not None
            else 8
        )
        in_use = max(1, self._gate.in_use())
        return max(1, min(budget // in_use, ceiling))

    def _mode_args(self, job: DownloadJob) -> List[str]:
        if job.mode == DownloadMode.AUDIO:
            fmt = job.audio_format.value if job.audio_format else "mp3"
            args = ["-x", "--audio-quality", "0", "--audio-format", fmt]
            if fmt == "opus":
                # DASH first: HLS (m3u8) audio from web_* clients answers
                # 403 on nearly every fragment (2026-11 logs), so opus
                # source is preferred but HLS stays as the last resort.
                args += [
                    "-f",
                    "ba[acodec=opus][protocol!=m3u8]"
                    "/ba[protocol!=m3u8]"
                    "/ba[acodec=opus]/ba/best",
                ]
            else:
                # Same reason for re-encoded targets (mp3): any DASH audio
                # stream, HLS only when nothing else is offered.
                args += ["-f", "ba[protocol!=m3u8]/ba/best"]
            args += ["-N", "1"]
            return args

        quality = job.video_quality.value if job.video_quality else "BESTp"
        if quality != "BESTp":
            height = int(quality.replace("p", ""))
            args = [
                "-f",
                f"bestvideo[height<={height}]+bestaudio/"
                f"best[height<={height}]/best",
            ]
        else:
            args = ["-f", "bestvideo+bestaudio/best"]

        if job.video_sort:
            args += ["-S", job.video_sort]

        remux_ext = self._remux_extension(job)
        args += [
            "--remux-video",
            remux_ext,
            "--merge-output-format",
            remux_ext,
        ]

        if self.config is None or self.config.get("music_embed_thumbnail_mp3", True):
            args.append("--embed-thumbnail")
        args += ["-N", str(self._fragments_for_video())]
        return args

    def _overwrite_args(self, force: bool = False) -> List[str]:
        if force:
            return ["--force-overwrites"]
        mode = (
            str(
                self.config.get("overwrite", DEFAULTS["overwrite"])
            ).lower()
            if self.config is not None
            else DEFAULTS["overwrite"]
        )
        if mode == "overwrite":
            return ["--force-overwrites"]
        if mode == "no_overwrite":
            return ["--no-overwrites"]
        return ["--continue"]

    @staticmethod
    def _remux_extension(job: DownloadJob) -> str:
        if job.filename_template:
            ext = Path(job.filename_template).suffix.lstrip(".").lower()
            if ext:
                return ext
        return "mkv"

    def _expected_ext(self, job: DownloadJob) -> str:
        if job.mode == DownloadMode.AUDIO:
            return job.audio_format.value if job.audio_format else "mp3"
        return self._remux_extension(job)

    def _cookie_args(self) -> List[str]:
        return ytdlp_cli.cookie_args(self.config)

    # -------------------------------------------------------- helpers
    def _get_env(self) -> dict:
        return ytdlp_cli.env(self.bin_dir)

    def _node_available(self) -> bool:
        return ytdlp_cli.node_available(self.bin_dir)

    def _stall_timeout_seconds(self) -> float:
        """Return the no-progress window in seconds; 0 disables it."""
        raw = (
            self.config.get("download_stall_timeout", 120)
            if self.config is not None
            else 120
        )
        try:
            value = float(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Invalid download_stall_timeout: {raw!r}"
            ) from exc
        if value < 0:
            raise ValueError(
                f"download_stall_timeout must be >= 0: {raw!r}"
            )
        return value

    def _on_timeout(
        self, proc: subprocess.Popen, timed_out: threading.Event
    ) -> None:
        timed_out.set()
        try:
            self._terminate_proc(proc)
        except Exception as exc:  # noqa: BLE001 - best-effort kill
            logger.warning("timeout kill failed: %s", exc)

    def _sleep_bounds(self) -> tuple[float, float]:
        sleep_min = read_float(
            self.config, "min_sleep_interval", 1.0, minimum=0.0
        )
        sleep_max = read_float(
            self.config, "max_sleep_interval", 5.0, minimum=0.0
        )
        return sleep_min, max(sleep_min, sleep_max)

    def _max_concurrent_downloads(self) -> int:
        """Read max_concurrent_downloads, clamped to a safe range."""
        return read_int(
            self.config,
            "max_concurrent_downloads",
            int(DEFAULTS["max_concurrent_downloads"]),
            minimum=1,
            maximum=HARD_MAX_CONCURRENT_DOWNLOADS,
        )

    @staticmethod
    def _make_tmp(suffix: str) -> str:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=suffix, delete=False, encoding="utf-8"
        ) as handle:
            return handle.name

    # ---------------------------------------------------- date rename
    def _maybe_apply_date_prefix(
        self,
        file_path: str,
        upload_date_path: str,
        release_date_path: str,
        release_year_path: str,
        *,
        is_playlist: bool = False,
    ) -> str:
        if is_playlist:
            key, default = "video_date_prefix_playlist", True
        else:
            key, default = "video_date_prefix_standalone", False
        if self.config is None or not self.config.get(key, default):
            return file_path
        p = Path(file_path)
        if not p.exists():
            return file_path
        if not p.name.startswith(DATE_PREFIX_PLACEHOLDER):
            return file_path

        date_str = self._first_valid_date(
            upload_date_path, release_date_path, release_year_path
        )
        if date_str is None:
            return file_path

        new_name = date_prefix(date_str) + p.name.removeprefix(
            DATE_PREFIX_PLACEHOLDER
        )
        new_path = p.parent / new_name
        try:
            p.rename(new_path)
        except OSError as exc:
            logger.warning("date-rename failed for %s: %s", p, exc)
            return file_path
        return str(new_path)

    @staticmethod
    def _first_valid_date(*paths: str) -> Optional[str]:
        for path in paths:
            line = YTDLPDownloader._read_first_line(path)
            if not line:
                continue
            formatted = format_date(line)
            if formatted != DATE_PLACEHOLDER:
                return formatted
        return None

    @staticmethod
    def _read_first_line(path: str) -> Optional[str]:
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as handle:
                for line in handle:
                    stripped = line.strip()
                    if stripped and stripped.upper() != "NA":
                        return stripped
        except OSError:
            return None
        return None

    @staticmethod
    def _title_mismatch(
        resolved: object, actual: Optional[str]
    ) -> bool:
        """True when the downloaded title contradicts the resolved one."""
        return titles_differ(resolved, actual)

    @staticmethod
    def _cleanup_tmp(*paths: str) -> None:
        for path in paths:
            try:
                os.unlink(path)
            except OSError:
                pass
