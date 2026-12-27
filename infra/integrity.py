"""Audio/video file integrity checks (ffprobe/ffmpeg) and the duration reference index."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import (
    FIRST_COMPLETED,
    Future,
    ThreadPoolExecutor,
)
from concurrent.futures import wait as futures_wait
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Sequence, TextIO

from core.media import VIDEO_EXTENSIONS
from infra.atomic import write_bytes_atomic
from infra.binaries import binary_name
from infra.ytdlp_cli import env as ytdlp_env

logger = logging.getLogger(__name__)

AUDIO_EXTENSIONS: tuple[str, ...] = ("mp3", "opus")
INDEX_PATH = Path(".cache") / "integrity_index.json"

_PROBE_TIMEOUT = 120.0
_DECODE_TIMEOUT = 1800.0
_TOLERANCE_SECONDS = 1.0
_TOLERANCE_RATIO = 0.01
_FLUSH_DELAY = 2.0
_SKIP_SUFFIXES = (".part", ".ytdl", ".tmp")


@dataclass(frozen=True)
class IntegrityProblem:
    """One failed check: ``level`` is L0/L1/L2/L3, ``reason`` is user-facing."""

    level: str
    reason: str


def extensions_for(kind: str) -> tuple[str, ...]:
    """Return the extensions checked for ``"audio"`` or ``"video"``."""
    return VIDEO_EXTENSIONS if kind == "video" else AUDIO_EXTENSIONS


def binary_paths(bin_dir: Path) -> tuple[Path, Path]:
    """Return the (ffprobe, ffmpeg) paths inside *bin_dir*."""
    base = Path(bin_dir)
    return base / binary_name("ffprobe"), base / binary_name("ffmpeg")


def missing_binaries(bin_dir: Path, *, deep: bool = False) -> list[str]:
    """Return the required binaries absent from *bin_dir*."""
    ffprobe, ffmpeg = binary_paths(bin_dir)
    missing: list[str] = []
    if not ffprobe.is_file():
        missing.append(ffprobe.name)
    if deep and not ffmpeg.is_file():
        missing.append(ffmpeg.name)
    return missing


def iter_media_files(root: Path, kind: str) -> list[Path]:
    """Return the media files under *root* for *kind*; temp files are skipped."""
    wanted = {f".{ext.lower()}" for ext in extensions_for(kind)}
    found: list[Path] = []
    pending = [Path(root)]
    while pending:
        current = pending.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
                is_file = entry.is_file()
            except OSError:
                continue
            if is_dir:
                if not name.startswith("."):
                    pending.append(Path(entry.path))
                continue
            if not is_file:
                continue
            lowered = name.lower()
            if name.startswith(".") or lowered.endswith(_SKIP_SUFFIXES):
                continue
            if Path(name).suffix.lower() in wanted:
                found.append(Path(entry.path))
    found.sort()
    return found


def relative_key(root: Path, path: Path) -> str:
    """Return *path* relative to *root* as a posix string."""
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _first_line(text: str | None) -> str:
    for line in (text or "").splitlines():
        cleaned = line.strip()
        if cleaned:
            return cleaned
    return ""


def _run_media_tool(
    cmd: list[str],
    bin_dir: Path,
    timeout: float,
) -> tuple[subprocess.CompletedProcess[str] | None, str | None]:
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=ytdlp_env(Path(bin_dir)),
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return None, f"timeout after {timeout:.0f}s"
    except OSError as exc:
        return None, f"failed to start: {exc}"
    return result, None


def probe_file(
    path: Path,
    bin_dir: Path,
) -> tuple[dict[str, Any] | None, str | None]:
    """Run the L1 ffprobe probe; return (parsed_info, problem_reason)."""
    ffprobe, _ = binary_paths(bin_dir)
    if not ffprobe.is_file():
        return None, f"ffprobe not found in {Path(bin_dir)}"
    cmd = [
        str(ffprobe),
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        "-show_error",
        str(path),
    ]
    result, error = _run_media_tool(cmd, bin_dir, _PROBE_TIMEOUT)
    if error is not None:
        return None, error
    assert result is not None
    if result.returncode != 0:
        detail = _first_line(result.stderr) or f"exit {result.returncode}"
        return None, f"ffprobe: {detail}"
    try:
        data = json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        return None, "ffprobe: unreadable JSON output"
    if not isinstance(data, dict):
        return None, "ffprobe: unexpected output"
    return data, None


def _decoded_seconds(progress_output: str) -> float | None:
    """Parse the last ``out_time_us`` line of ffmpeg ``-progress`` output."""
    value: float | None = None
    for line in progress_output.splitlines():
        if not line.startswith("out_time_us="):
            continue
        try:
            value = int(line.split("=", 1)[1].strip()) / 1_000_000
        except ValueError:
            continue
    return value


def _decode_file(
    path: Path,
    bin_dir: Path,
    threads: int = 0,
) -> tuple[float | None, str | None]:
    """Run the L2 full decode; ``threads`` > 0 caps decoder threads."""
    _, ffmpeg = binary_paths(bin_dir)
    if not ffmpeg.is_file():
        return None, f"ffmpeg not found in {Path(bin_dir)}"
    cmd = [
        str(ffmpeg),
        "-v",
        "error",
        "-nostdin",
        "-progress",
        "pipe:1",
        # Decoder threads: a cap keeps parallel scans inside the core budget.
        *(["-threads", str(threads)] if threads > 0 else []),
        "-i",
        str(path),
        "-map",
        "0",
        "-f",
        "null",
        "-",
    ]
    result, error = _run_media_tool(cmd, bin_dir, _DECODE_TIMEOUT)
    if error is not None:
        return None, error
    assert result is not None
    decoded = _decoded_seconds(result.stdout or "")
    noise: list[str] = []
    for line in (result.stderr or "").splitlines():
        cleaned = line.strip()
        # "[null @ ...]" lines are null-muxer chatter (e.g. non-monotonic
        # dts), not a decode error.
        if cleaned and not cleaned.startswith("[null @"):
            noise.append(cleaned)
    if result.returncode != 0 or noise:
        detail = noise[0] if noise else f"exit {result.returncode}"
        return decoded, f"decode error: {detail}"
    return decoded, None


def _to_positive_float(raw: Any) -> float | None:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _declared_duration(info: dict[str, Any]) -> float | None:
    fmt = info.get("format")
    if not isinstance(fmt, dict):
        return None
    return _to_positive_float(fmt.get("duration"))


def _duration_differs(actual: float, reference: float) -> bool:
    tolerance = max(_TOLERANCE_SECONDS, reference * _TOLERANCE_RATIO)
    return abs(actual - reference) > tolerance


def check_file(
    path: Path,
    bin_dir: Path,
    *,
    kind: str,
    expected: dict[str, Any] | None = None,
    deep: bool = False,
    decode_threads: int = 0,
) -> list[IntegrityProblem]:
    """Check one file across L0-L3; an empty list means the file is healthy."""
    try:
        size = path.stat().st_size
    except OSError as exc:
        return [IntegrityProblem("L0", f"cannot stat: {exc}")]
    if size <= 0:
        return [IntegrityProblem("L0", "empty file")]

    info, probe_problem = probe_file(path, bin_dir)
    if probe_problem is not None:
        return [IntegrityProblem("L1", probe_problem)]
    assert info is not None

    problems: list[IntegrityProblem] = []
    wanted = "video" if kind == "video" else "audio"
    streams = info.get("streams") or []
    if not any(
        isinstance(stream, dict) and stream.get("codec_type") == wanted
        for stream in streams
    ):
        return [IntegrityProblem("L1", f"no {wanted} stream")]

    declared = _declared_duration(info)
    if declared is None:
        problems.append(IntegrityProblem("L1", "no duration in container"))

    decoded: float | None = None
    if deep:
        decoded, decode_problem = _decode_file(
            path, bin_dir, decode_threads
        )
        if decode_problem is not None:
            problems.append(IntegrityProblem("L2", decode_problem))

    expected_duration = (
        _to_positive_float(expected.get("duration"))
        if isinstance(expected, dict)
        else None
    )
    if (
        declared is not None
        and expected_duration is not None
        and _duration_differs(declared, expected_duration)
    ):
        problems.append(
            IntegrityProblem(
                "L3",
                f"duration {declared:.1f}s, "
                f"expected {expected_duration:.1f}s",
            )
        )
    if (
        kind == "video"
        and declared is not None
        and decoded is not None
        and _duration_differs(decoded, declared)
    ):
        problems.append(
            IntegrityProblem(
                "L3",
                f"decoded {decoded:.1f}s, declared {declared:.1f}s",
            )
        )
    return problems


class IntegrityIndex:
    """Duration/size reference per downloaded file, flushed in debounced batches."""

    def __init__(
        self,
        path: Path = INDEX_PATH,
        *,
        flush_delay: float = _FLUSH_DELAY,
    ) -> None:
        self._path = Path(path)
        self._flush_delay = flush_delay
        self._lock = threading.RLock()
        self._records: dict[str, dict[str, Any]] = self._load()
        self._timer: threading.Timer | None = None
        # Keys changed here (recorded, renamed, removed); flush applies
        # them on top of whatever the file holds at that moment.
        self._dirty_keys: set[str] = set()

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            raw = self._path.read_text(encoding="utf-8")
        except OSError:
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        if not isinstance(data, dict):
            return {}
        records: dict[str, dict[str, Any]] = {}
        for key, value in data.items():
            if isinstance(key, str) and isinstance(value, dict):
                records[key] = value
        return records

    def get(self, rel_path: str) -> dict[str, Any] | None:
        """Return the stored reference for *rel_path*, if any."""
        with self._lock:
            record = self._records.get(rel_path)
            return dict(record) if record is not None else None

    def refresh(self) -> None:
        """Merge records written to disk by another instance into memory."""
        with self._lock:
            self._records.update(self._load())

    def record(
        self,
        rel_path: str,
        *,
        duration: float | None,
        size: int,
    ) -> None:
        """Remember the expected duration/size of a freshly downloaded file."""
        entry: dict[str, Any] = {"size": int(size)}
        if duration is not None and duration > 0:
            entry["duration"] = float(duration)
        with self._lock:
            self._records[rel_path] = entry
            self._dirty_keys.add(rel_path)
            self._arm_timer()

    def rename(self, old_rel: str, new_rel: str) -> bool:
        """Move a record from *old_rel* to *new_rel*; True when one moved."""
        if old_rel == new_rel:
            return False
        with self._lock:
            entry = self._records.pop(old_rel, None)
            if entry is None:
                entry = self._load().get(old_rel)
            if entry is None:
                return False
            self._records[new_rel] = entry
            # Both keys are dirty: the old one must leave the file too.
            self._dirty_keys.add(old_rel)
            self._dirty_keys.add(new_rel)
            self._arm_timer()
        return True

    def prune_missing(self, base_dir: Path) -> int:
        """Drop records whose file no longer exists under *base_dir*.

        Returns the number of keys removed; the caller flushes
        explicitly. A missing root directory is left untouched so a
        misconfigured ``download_folder`` cannot wipe the index.
        """
        root = Path(base_dir)
        if not root.is_dir():
            return 0
        with self._lock:
            missing = [
                key
                for key in self._records
                if not (root / key).is_file()
            ]
            for key in missing:
                self._records.pop(key, None)
                self._dirty_keys.add(key)
        return len(missing)

    def _arm_timer(self) -> None:
        """Arm the debounced flush; the caller holds the lock."""
        if self._timer is None:
            timer = threading.Timer(self._flush_delay, self.flush)
            timer.daemon = True
            self._timer = timer
            timer.start()

    def flush(self) -> None:
        """Merge changed keys onto disk; a failed write re-queues them."""
        with self._lock:
            timer = self._timer
            self._timer = None
            keys = set(self._dirty_keys)
            payload = None
            if keys:
                disk = self._load()
                for key in keys:
                    entry = self._records.get(key)
                    if entry is None:
                        disk.pop(key, None)
                    else:
                        disk[key] = entry
                payload = json.dumps(
                    disk, ensure_ascii=False, indent=2
                ).encode("utf-8")
                self._dirty_keys.difference_update(keys)
        if timer is not None:
            timer.cancel()
        if payload is None:
            return
        try:
            write_bytes_atomic(self._path, payload)
        except OSError as exc:
            with self._lock:
                self._dirty_keys.update(keys)
            logger.warning(
                "Integrity index write failed (%s): %s",
                self._path,
                exc,
            )


SCAN_LOG_NAME = "integrity_scan.log"
# Manual-scan concurrency: a core ladder plus a load governor. One audio
# worker keeps ~1.9 threads busy (ffprobe reads the whole opus file, then
# ffmpeg decodes it) and one video process with -threads 4 keeps ~2.9,
# though video throughput plateaus at ~4 workers. Hence one worker per
# four (audio) or five (video) logical cores and a per-kind ceiling.
_SCAN_CORES_PER_WORKER = {"audio": 4, "video": 5}
_SCAN_MAX_WORKERS = {"audio": 12, "video": 4}
_SCAN_MAX_DECODE_THREADS = {"audio": 0, "video": 4}
_SCAN_LOAD_UP = 0.50
_SCAN_LOAD_DOWN = 0.70
_SCAN_LOAD_INTERVAL = 1.0
_SCAN_LOAD_STEP_DELAY = 2.0


def scan_concurrency(
    kind: str,
    *,
    cores: int | None = None,
) -> tuple[int, int]:
    """Return the (workers, decode_threads) ladder for *kind*.

    Defined from one core upwards and never starts more worker x thread
    streams than the machine has logical cores; audio runs without a
    ``-threads`` cap (its decoders are single-threaded).
    """
    total = max(1, int(cores)) if cores is not None else max(
        1, os.cpu_count() or 1
    )
    threads = 0
    cap = _SCAN_MAX_DECODE_THREADS.get(kind, 0)
    if cap > 0:
        threads = max(1, min(cap, total // 2))
    per_worker = _SCAN_CORES_PER_WORKER.get(kind, 4)
    workers = total // per_worker
    workers = max(1, min(workers, _SCAN_MAX_WORKERS.get(kind, 1)))
    return max(1, min(workers, total // max(1, threads))), threads


class _ScanGovernor:
    """Step the scan width up or down to keep the machine under target."""

    def __init__(self, start: int, *, high: int) -> None:
        self._high = max(1, int(high))
        self._limit = max(1, min(int(start), self._high))
        self._changed_at = 0.0

    def limit(self) -> int:
        return self._limit

    def observe(self, load: float, *, now: float) -> int:
        """Apply one machine-load sample taken at monotonic *now*."""
        if now - self._changed_at < _SCAN_LOAD_STEP_DELAY:
            return self._limit
        if load > _SCAN_LOAD_DOWN:
            stepped = max(1, self._limit - 1)
        elif load < _SCAN_LOAD_UP:
            stepped = min(self._high, self._limit + 1)
        else:
            return self._limit
        if stepped != self._limit:
            self._limit = stepped
            self._changed_at = now
        return self._limit


class _FileTime(ctypes.Structure):
    _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]


def _os_busy_seconds() -> tuple[float, float] | None:
    """Return cumulative (busy, total) seconds of the whole machine."""
    if sys.platform == "win32":
        try:
            idle = _FileTime()
            kernel = _FileTime()
            user = _FileTime()
            ok = ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle),
                ctypes.byref(kernel),
                ctypes.byref(user),
            )
            if not ok:
                return None

            def _seconds(value: _FileTime) -> float:
                return ((value.high << 32) | value.low) / 10_000_000.0

            total = _seconds(kernel) + _seconds(user)
            return total - _seconds(idle), total
        except Exception:  # noqa: BLE001 - no source disables the governor
            return None
    try:
        with open("/proc/stat", encoding="utf-8") as handle:
            line = handle.readline()
    except OSError:
        return None
    if not line.startswith("cpu "):
        return None
    try:
        values = [int(part) for part in line.split()[1:]]
    except ValueError:
        return None
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    total = sum(values)
    return float(total - idle), float(total)


class _MachineLoad:
    """Read the machine-wide busy share once per _SCAN_LOAD_INTERVAL."""

    def __init__(self, interval: float = _SCAN_LOAD_INTERVAL) -> None:
        self._interval = interval
        self._sample_at = time.monotonic()
        self._previous = _os_busy_seconds()
        self._primed = False

    def due(self, now: float | None = None) -> bool:
        moment = time.monotonic() if now is None else now
        return moment - self._sample_at >= self._interval

    def sample(self, now: float | None = None) -> float | None:
        """Return the busy share of the last window, None if unusable."""
        self._sample_at = time.monotonic() if now is None else now
        current = _os_busy_seconds()
        previous, self._previous = self._previous, current
        if previous is None or current is None:
            return None
        busy = current[0] - previous[0]
        total = current[1] - previous[1]
        if total <= 0:
            return None
        if not self._primed:
            # The first window holds the scan start-up, not a steady state.
            self._primed = True
            return None
        return max(0.0, min(1.0, busy / total))


@dataclass(frozen=True)
class BrokenFile:
    """One damaged file found by a scan."""

    rel_path: str
    problems: tuple[IntegrityProblem, ...]

    @property
    def reason(self) -> str:
        return "; ".join(
            f"{problem.level}: {problem.reason}"
            for problem in self.problems
        )


@dataclass
class ScanReport:
    """Outcome of one manual folder scan."""

    kind: str
    root: Path
    total: int
    checked: int
    broken: list[BrokenFile]
    referenced: int
    interrupted: bool
    elapsed: float
    workers_start: int = 0
    workers_peak: int = 0
    decode_threads: int = 0


def tool_version(bin_dir: Path) -> str:
    """Return the first line of ``ffprobe -version`` (best effort)."""
    ffprobe, _ = binary_paths(bin_dir)
    if not ffprobe.is_file():
        return "missing"
    try:
        result = subprocess.run(
            [str(ffprobe), "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            stdin=subprocess.DEVNULL,
            env=ytdlp_env(bin_dir),
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    return _first_line(result.stdout) or "unknown"


def run_scan(
    files: Sequence[Path],
    root: Path,
    bin_dir: Path,
    kind: str,
    *,
    deep: bool = True,
    index: IntegrityIndex | None = None,
    cancel: threading.Event | None = None,
    workers: int | None = None,
    decode_threads: int | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    on_broken: Callable[[BrokenFile], None] | None = None,
) -> ScanReport:
    """Check *files* in parallel; callbacks fire on the calling thread.

    ``workers``/``decode_threads`` default to the core ladder; an explicit
    ``workers`` pins the pool and disables the load governor.
    """
    started = time.monotonic()
    total = len(files)
    broken: list[BrokenFile] = []
    referenced = 0
    checked = 0
    interrupted = False
    ladder_workers, ladder_threads = scan_concurrency(kind)
    threads = (
        ladder_threads
        if decode_threads is None
        else int(decode_threads)
    )
    if workers is None:
        ceiling = _SCAN_MAX_WORKERS.get(kind, ladder_workers)
        governor = _ScanGovernor(ladder_workers, high=ceiling)
        load: _MachineLoad | None = _MachineLoad()
    else:
        ceiling = max(1, int(workers))
        governor = _ScanGovernor(ceiling, high=ceiling)
        load = None
    workers_start = governor.limit()
    workers_peak = workers_start
    with ThreadPoolExecutor(
        max_workers=ceiling, thread_name_prefix="riptheca-scan"
    ) as pool:
        iterator = iter(files)
        in_flight: dict[Future, tuple[str, bool]] = {}
        exhausted = False
        while True:
            if cancel is not None and cancel.is_set():
                interrupted = True
                break
            while not exhausted and len(in_flight) < governor.limit():
                path = next(iterator, None)
                if path is None:
                    exhausted = True
                    break
                rel = relative_key(root, path)
                expected = index.get(rel) if index is not None else None
                future = pool.submit(
                    check_file,
                    path,
                    bin_dir,
                    kind=kind,
                    expected=expected,
                    deep=deep,
                    decode_threads=threads,
                )
                in_flight[future] = (rel, expected is not None)
            if not in_flight:
                break
            finished, _ = futures_wait(
                list(in_flight), return_when=FIRST_COMPLETED
            )
            if load is not None and load.due():
                share = load.sample()
                if share is not None:
                    governor.observe(share, now=time.monotonic())
                    workers_peak = max(workers_peak, governor.limit())
            for future in finished:
                rel, has_reference = in_flight.pop(future)
                checked += 1
                if has_reference:
                    referenced += 1
                problems = future.result()
                if problems:
                    entry = BrokenFile(rel, tuple(problems))
                    broken.append(entry)
                    if on_broken is not None:
                        on_broken(entry)
                if on_progress is not None:
                    on_progress(checked, total)
    return ScanReport(
        kind=kind,
        root=Path(root),
        total=total,
        checked=checked,
        broken=broken,
        referenced=referenced,
        interrupted=interrupted,
        elapsed=time.monotonic() - started,
        workers_start=workers_start,
        workers_peak=workers_peak,
        decode_threads=threads,
    )


class ScanLog:
    """Manual scan log: truncated on open, appended per finding, closed with a summary."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._handle: TextIO | None = None

    def open(
        self,
        *,
        kind: str,
        root: Path,
        total: int,
        deep: bool,
        ffprobe_version: str,
    ) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = self._path.open("w", encoding="utf-8")
        stamp = datetime.now().isoformat(timespec="seconds")
        self._write(f"# integrity scan {stamp}")
        self._write(f"# kind: {kind}")
        self._write(f"# root: {root}")
        self._write(f"# files: {total}")
        self._write(
            "# levels: L1+L2+L3" if deep else "# levels: L1+L3"
        )
        self._write(f"# ffprobe: {ffprobe_version}")
        self._write("")

    def add_broken(self, entry: BrokenFile) -> None:
        self._write(f"BROKEN | {entry.rel_path} | {entry.reason}")

    def close(self, report: ScanReport) -> None:
        ok = report.checked - len(report.broken)
        status = "INTERRUPTED" if report.interrupted else "OK"
        self._write("")
        concurrency = ""
        if report.workers_start > 0:
            concurrency = (
                f" workers={report.workers_start}-{report.workers_peak}"
                f" threads={report.decode_threads}"
            )
        self._write(
            f"# summary: checked={report.checked} "
            f"broken={len(report.broken)} ok={ok} "
            f"total={report.total} L3={report.referenced} "
            f"elapsed={report.elapsed:.1f}s status={status}"
            f"{concurrency}"
        )
        self._close_handle()

    def abort(self) -> None:
        """Close the handle without a summary (external failure)."""
        self._close_handle()

    def _write(self, line: str) -> None:
        if self._handle is None:
            return
        try:
            self._handle.write(line + "\n")
            self._handle.flush()
        except OSError as exc:
            logger.warning(
                "Integrity scan log write failed: %s", exc
            )

    def _close_handle(self) -> None:
        if self._handle is None:
            return
        try:
            self._handle.close()
        except OSError as exc:
            logger.warning(
                "Integrity scan log close failed: %s", exc
            )
        self._handle = None
