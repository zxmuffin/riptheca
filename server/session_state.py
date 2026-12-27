"""Session persistence: SessionStore over an immutable plan JSON plus an append-only JSONL journal."""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Callable

from infra.atomic import write_bytes_atomic

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1


class SessionStore:
    """Immutable plan plus an append-only JSONL journal."""

    def __init__(
        self,
        path_provider: Callable[[], Path | None],
    ) -> None:
        self._path_provider = path_provider
        self._lock = threading.RLock()

    def _paths(self) -> tuple[Path, Path] | None:
        root = self._path_provider()
        if root is None:
            return None
        return root, root.with_name(root.name + ".journal")

    def load(self) -> list[dict]:
        with self._lock:
            plan = self._read_plan()
            if plan is None:
                return []
            tasks = plan.get("tasks", [])
            self._replay(tasks)
            return tasks

    def register_task(self, task: dict) -> None:
        with self._lock:
            plan = self._read_plan() or {
                "schema": SCHEMA_VERSION,
                "tasks": [],
            }
            tasks = [
                item
                for item in plan.get("tasks", [])
                if item.get("id") != task.get("id")
            ]
            tasks.append(task)
            self._write_plan(tasks)

    def record(self, event: dict) -> None:
        paths = self._paths()
        if paths is None:
            return
        _, journal_path = paths
        line = json.dumps(event, ensure_ascii=False) + "\n"
        with self._lock:
            journal_path.parent.mkdir(
                parents=True, exist_ok=True
            )
            with journal_path.open(
                "a", encoding="utf-8", newline="\n"
            ) as handle:
                handle.write(line)

    def remove_task(self, task_id: str) -> None:
        with self._lock:
            plan = self._read_plan()
            if plan is None:
                return
            tasks = [
                item
                for item in plan.get("tasks", [])
                if item.get("id") != task_id
            ]
            if tasks:
                self._write_plan(tasks)
            else:
                self._clear_locked()

    def clear(self) -> None:
        with self._lock:
            self._clear_locked()

    def _clear_locked(self) -> None:
        paths = self._paths()
        if paths is None:
            return
        for path in paths:
            path.unlink(missing_ok=True)

    def _read_plan(self) -> dict | None:
        paths = self._paths()
        if paths is None:
            return None
        plan_path, _ = paths
        if not plan_path.is_file():
            return None
        try:
            plan = json.loads(
                plan_path.read_text(encoding="utf-8")
            )
        except OSError as exc:
            logger.warning(
                "session plan unreadable: %s", exc
            )
            return None
        except ValueError as exc:
            logger.warning(
                "session plan corrupt: %s", exc
            )
            self._quarantine(plan_path)
            return None
        if plan.get("schema") != SCHEMA_VERSION:
            logger.warning(
                "unsupported session schema: %r",
                plan.get("schema"),
            )
            return None
        return plan

    def _write_plan(self, tasks: list[dict]) -> None:
        paths = self._paths()
        if paths is None:
            return
        plan_path, _ = paths
        payload = {
            "schema": SCHEMA_VERSION,
            "tasks": tasks,
        }
        data = json.dumps(
            payload, ensure_ascii=False, indent=2
        ).encode("utf-8")
        write_bytes_atomic(plan_path, data)

    def _replay(self, tasks: list[dict]) -> None:
        paths = self._paths()
        if paths is None:
            return
        _, journal_path = paths
        if not journal_path.is_file():
            return
        index = {
            (task.get("id"), job.get("url")): job
            for task in tasks
            for release in task.get("releases", [])
            for job in release.get("jobs", [])
        }
        try:
            lines = journal_path.read_text(
                encoding="utf-8"
            ).splitlines()
        except OSError as exc:
            logger.warning(
                "session journal unreadable: %s", exc
            )
            return
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            task_id = event.get("task")
            if task_id is None:
                continue
            url = event.get("url")
            state = event.get("s")
            if url is None:
                self._apply_task_event(
                    tasks, task_id, state
                )
                continue
            job = index.get((task_id, url))
            if job is None:
                continue
            job["state"] = state
            if event.get("path"):
                job["path"] = event["path"]
            if event.get("cat"):
                job["category"] = event["cat"]

    @staticmethod
    def _apply_task_event(
        tasks: list[dict], task_id: str, state: str | None
    ) -> None:
        for task in tasks:
            if task.get("id") != task_id:
                continue
            if state in ("finished", "cancelled"):
                task["state"] = state
                if state == "cancelled":
                    for release in task.get(
                        "releases", []
                    ):
                        for job in release.get(
                            "jobs", []
                        ):
                            if job.get("state") == "pending":
                                job["state"] = "cancelled"
            return

    @staticmethod
    def _quarantine(path: Path) -> None:
        target = path.with_name(path.name + ".corrupt")
        try:
            path.replace(target)
        except OSError:
            pass
