<!-- doc-class: living -->
# ADR 0010 — Dedicated `queued` session state and early persist of unresolved tasks

- Status: Accepted

## Context
- `POST /download` creates a `TaskRecord` (`queued`) and submits it to the resolve lane; the session plan is written only after resolve + Sorter (`_resolve_then_run` → `_session.register_task(_session_task_plan(...))`).
- Before resolve finishes the task lives only in memory: on F10 `_resolve_then_run` aborts it via the `_draining` guard (`mark_failed("Safe quit before start")`), and on force-quit/crash `_persist_shutdown_state` only reads `_pending_tasks` — the accepted request dies.
- Only `_pending_tasks` (202 silent accept during prompt/scan) survive; they are persisted under a misnamed state since they never entered the resolve lane.
- Task-level state: `planned` (has `releases[]`), the old `resolving` value (empty `releases[]`, the misnomer), plus journal `finished`/`cancelled`; job-level: `pending`/`done`/`failed`/`cancelled`.

## Options
| # | Option | Consequence |
|---|---|---|
| 1 | New task-level `state="queued"` (replaces the old value) + early write on acceptance | Accepted-but-unresolved tasks survive F10 and crash; one state vocabulary per class |
| 2 | Reuse the old state value for early write | Faster, but keeps the misnomer; conflates "in-flight phase" with "no plan yet" |
| 3 | Park unresolved tasks in `retry_candidates.json` as `resolve_failed` | No new state, but never-tried tasks show under "Retry N failed items?" |
| 4 | Bump `SCHEMA_VERSION` 1→2 with migration | Explicit break, but migration is out of scope and a strict schema check drops in-flight plans |

## Decision
Option 1: introduce a dedicated task-level `state="queued"` meaning "accepted, no plan yet, needs resolve", used for both `_pending_tasks`-on-drain and the early write of resolve-lane tasks. Persist a `queued` record at acceptance keyed by the `TaskRegistry` `task_id`; on resolve success overwrite the same id with `planned`; on resolve failure remove the `queued` record and park the failure in `retry_candidates.json` as before. The persisted value describes intent (has a plan or not), not an in-memory phase, and unifies both unresolved classes under one resume path.

## Rejected
- Option 2: the old value is a phase name that is never true on disk; early write would make the misnomer worse.
- Option 3: mixes two lifecycles; a never-tried task under "Retry failed items" is wrong UX.
- Option 4: migration was ruled out; a strict schema check would quarantine/drop live plans on upgrade.

## Consequences
- Task-level vocabulary becomes `{queued, planned, finished, cancelled}`; job-level stays `{pending, done, failed, cancelled}`. Do not reuse job-level `pending` as the task-level state. `TaskStatus.queued` is an unrelated in-memory enum.
- Naming vocabulary lives as string literals only (no shared constants), so all five touchpoints must change in lockstep: `_pending_session_task` (writer), `_pending_session_tasks` (filter), `resume_from_session` (dispatch), `_session_task_plan` (task-level `planned`), and `session_state._apply_task_event` (journal `finished`/`cancelled`).
- Early-write invariant: a session record in `state="queued"` and a `retry_candidates` record with `resolve_failed` for the same task are mutually exclusive.
- `_submit_resolve_retry` (jobs coming from `retry_candidates`) must not early-write a session `queued` record — their durability already lives in `retry_candidates`; writing both would double-offer the task under Retry and Resume.
- `resume_from_session` clears the plan at its top, then re-submits `queued` tasks; the `queued` branch re-registers a `queued` record for the new task id, otherwise the next crash loses them again. Same for `defer_session_resume`.
- The `_draining` guard in `_resolve_then_run` stays: with the `queued` record on disk, an aborted resolve leaves a record offered at next start under Resume.
- `_pending_tasks` (202 silent accept) keep their drain/shutdown persistence, only the state value is renamed to `queued`; early write at 202 accept is out of scope.
- No migration: a pre-existing old-state record is not matched by the new reader and is not offered; acceptable one-time loss for a runtime artifact. `SCHEMA_VERSION` stays 1.
- `unfinished_session_items` and the startup "Resume N unfinished items" prompt now count queued tasks; startup order Retry → Resume is unchanged.
