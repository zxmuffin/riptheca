from __future__ import annotations

from pathlib import Path

from server.session_state import SessionStore


def _store(tmp_path):
    return SessionStore(
        lambda: tmp_path / "session_state.json"
    )


def test_register_and_load_task(tmp_path):
    store = _store(tmp_path)
    store.register_task({"id": "t1", "releases": []})
    assert store.load()[0]["id"] == "t1"


def test_record_replays_done_state(tmp_path):
    store = _store(tmp_path)
    store.register_task(
        {
            "id": "t1",
            "releases": [
                {
                    "jobs": [
                        {
                            "url": "u",
                            "state": "pending",
                        }
                    ]
                }
            ],
        }
    )
    store.record(
        {
            "task": "t1",
            "url": "u",
            "s": "done",
            "path": "x",
        }
    )
    job = store.load()[0]["releases"][0]["jobs"][0]
    assert job["state"] == "done"
    assert job["path"] == "x"


def test_cancelled_marks_pending_jobs(tmp_path):
    store = _store(tmp_path)
    store.register_task(
        {
            "id": "t1",
            "releases": [
                {
                    "jobs": [
                        {
                            "url": "u",
                            "state": "pending",
                        }
                    ]
                }
            ],
        }
    )
    store.record({"task": "t1", "s": "cancelled"})
    task = store.load()[0]
    assert task["state"] == "cancelled"
    assert (
        task["releases"][0]["jobs"][0]["state"]
        == "cancelled"
    )


def test_remove_task_clears_files(tmp_path):
    store = _store(tmp_path)
    store.register_task({"id": "t1"})
    store.remove_task("t1")
    assert store.load() == []
    assert not (
        tmp_path / "session_state.json"
    ).exists()
    assert not (
        tmp_path / "session_state.json.journal"
    ).exists()


def test_corrupt_plan_is_quarantined(tmp_path):
    path = tmp_path / "session_state.json"
    path.write_text("{bad", encoding="utf-8")
    assert _store(tmp_path).load() == []
    assert (tmp_path / "session_state.json.corrupt").exists()


def test_unreadable_plan_is_not_quarantined(tmp_path, mocker):
    path = tmp_path / "session_state.json"
    path.write_text("{}", encoding="utf-8")
    mocker.patch.object(Path, "read_text", side_effect=OSError("locked"))
    assert _store(tmp_path).load() == []
    assert path.exists()
    assert not (tmp_path / "session_state.json.corrupt").exists()


def test_no_path_is_noop():
    store = SessionStore(lambda: None)
    store.register_task({"id": "t1"})
    store.record({"task": "t1", "s": "finished"})
    assert store.load() == []
