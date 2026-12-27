"""Manual folder integrity scan: runs only while no downloads are active."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING

from infra import integrity

if TYPE_CHECKING:
    from server.app import RipthecaServer

_SCAN_SCOPE = "integrity-scan"
_CONSOLE_LIMIT = 20
_LABELS = {
    "audio": "Audio integrity scan",
    "video": "Video integrity scan",
}


class ScanController:
    """Owns the F6/F7 scan thread, its scope row and its log."""

    def __init__(
        self,
        server: "RipthecaServer",
        *,
        bin_dir: str | Path = "bin",
        log_dir: str | Path = "logs",
        index_path: str | Path | None = None,
        workers: int | None = None,
    ) -> None:
        self._server = server
        self._bin_dir = Path(bin_dir)
        self._log_path = Path(log_dir) / integrity.SCAN_LOG_NAME
        self._index = (
            integrity.IntegrityIndex(Path(index_path))
            if index_path
            else integrity.IntegrityIndex()
        )
        self._workers = workers
        self._lock = threading.RLock()
        self._kind: str | None = None
        self._cancel: threading.Event | None = None
        self._thread: threading.Thread | None = None

    def is_scanning(self) -> bool:
        with self._lock:
            return self._kind is not None

    def start(self, kind: str) -> bool:
        """Start a scan when idle; False when busy or scanning."""
        with self._lock:
            if (
                self._kind is not None
                or not self._server._scan_allowed()
            ):
                return False
            self._kind = kind
            cancel = threading.Event()
            self._cancel = cancel
            self._set_badge(True)
            self._server._sync_scan_hint()
            thread = threading.Thread(
                target=self._run,
                args=(kind, cancel),
                name="riptheca-scan",
                daemon=True,
            )
            self._thread = thread
            thread.start()
            return True

    def abort(self) -> bool:
        """Ask the running scan to stop after the current file."""
        with self._lock:
            if self._cancel is None or self._kind is None:
                return False
            self._cancel.set()
            return True

    def toggle(self, kind: str) -> bool:
        """F6/F7 callback: abort the running scan or start a new one."""
        if self.is_scanning():
            return self.abort()
        return self.start(kind)

    def _set_badge(self, active: bool) -> None:
        setter = getattr(self._server.progress, "set_scanning", None)
        if callable(setter):
            setter(active)

    def _run(self, kind: str, cancel: threading.Event) -> None:
        progress = self._server.progress
        label = _LABELS.get(kind, _LABELS["audio"])
        log = integrity.ScanLog(self._log_path)
        log_open = False
        shown = 0
        counts = {"broken": 0}
        scope_open = False
        try:
            root = Path(self._server._download_base())
            missing = integrity.missing_binaries(
                self._bin_dir, deep=True
            )
            if missing:
                progress.log(
                    "error",
                    "Can't run the integrity scan: "
                    + ", ".join(missing)
                    + f" not found in {self._bin_dir}",
                )
                return
            files = integrity.iter_media_files(root, kind)
            if not files:
                progress.log(
                    "milestone",
                    f"Integrity scan: no {kind} files in {root}",
                )
                return
            progress.begin_scope(_SCAN_SCOPE, label, total=len(files))
            progress.update_scope(
                _SCAN_SCOPE, done=0, phase="scanning"
            )
            scope_open = True
            log.open(
                kind=kind,
                root=root,
                total=len(files),
                deep=True,
                ffprobe_version=integrity.tool_version(
                    self._bin_dir
                ),
            )
            log_open = True
            progress.log(
                "milestone",
                f"Integrity scan started: {len(files)} "
                f"{kind} file(s)",
            )

            def on_progress(checked: int, done_total: int) -> None:
                progress.update_scope(
                    _SCAN_SCOPE,
                    done=checked,
                    failed=counts["broken"],
                )

            def on_broken(entry: integrity.BrokenFile) -> None:
                nonlocal shown
                counts["broken"] += 1
                log.add_broken(entry)
                if shown < _CONSOLE_LIMIT:
                    progress.log(
                        "error",
                        f"Broken file: {entry.rel_path} — "
                        f"{entry.reason}",
                    )
                    shown += 1

            self._index.refresh()
            report = integrity.run_scan(
                files,
                root,
                self._bin_dir,
                kind,
                deep=True,
                index=self._index,
                cancel=cancel,
                workers=self._workers,
                on_progress=on_progress,
                on_broken=on_broken,
            )
            log.close(report)
            log_open = False
            broken_count = len(report.broken)
            if broken_count > shown:
                extra = broken_count - shown
                noun = "file" if extra == 1 else "files"
                progress.log(
                    "warning",
                    f"…and {extra} more broken {noun} — "
                    f"see {self._log_path}",
                )
            status = (
                "interrupted" if report.interrupted else "complete"
            )
            ok = report.checked - broken_count
            message = (
                f"Integrity scan {status}: {broken_count} broken / "
                f"{ok} ok in {report.elapsed:.1f} s"
            )
            missing = report.checked - report.referenced
            if missing > 0:
                message += (
                    f" ({missing} file(s) without a saved "
                    "duration to compare)"
                )
            progress.log("milestone", message)
        except Exception as exc:  # noqa: BLE001 - keep the app alive
            progress.log(
                "error", f"The integrity scan crashed: {exc}"
            )
            if log_open:
                log.abort()
        finally:
            if scope_open:
                progress.end_scope(
                    _SCAN_SCOPE,
                    failed=counts["broken"],
                    phase="cancelled" if cancel.is_set() else "done",
                )
                progress.retire_finished()
            self._index.flush()
            self._set_badge(False)
            with self._lock:
                self._kind = None
                self._cancel = None
                self._thread = None
            self._server.flush_pending_tasks()
            self._server._sync_scan_hint()
