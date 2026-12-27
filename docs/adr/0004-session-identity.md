<!-- doc-class: living -->
# ADR 0004 — Session identity for a resumed run

- Status: Accepted

## Context
`SessionStore` holds an immutable plan plus an append-only journal and replays events onto the plan by joining `(plan task id, url)` (`server/session_state.py`). On a resume, `resume_from_session()` cleared the store and registered a fresh plan under the new registry id, but submitted the run with `session_task_id=old["id"]`. Every later event was recorded under the old id and the terminal `remove_task()` also used the old id. The join therefore never matched and the removal was a silent no-op: the plan survived with all jobs `pending`, so the next start offered the same resume again. A secondary gap on the same call site: `session_base` was never passed, so journal paths were relativized against the current `download_folder`, not the plan's `base`.

## Options
| # | Option | Consequence |
|---|---|---|
| 1 | Drop `session_task_id` on resume: plan, events and `remove_task` all use the registry task id; pass `session_base=base` | One id flows end-to-end; `session_task_id` plumbing is deleted; no format change |
| 2 | Register the plan under the old id (`_session_task_plan(old["id"], …)`) | One-line fix, test stays green, but two id namespaces remain and the foreign-key params stay alive |
| 3 | Replay joins by `url` only, ignoring the event's task id | Masks identity errors; the same URL under two tasks (mp3 vs opus) can cross-apply `done`/`failed` |
| 4 | Explicit `session_id` field; separate run id from session id (schema v2) | Correct long-term shape, but bumps the on-disk schema already in use |

## Decision
Option 1. The invariant that broke is "plan id == event task id == id passed to `remove_task`"; the cheapest fix leaves exactly one id in play. The id already flowing through the runner is the registry id (`cursor.task_id`), so removing the foreign key removes the possibility of the split rather than documenting it.

## Rejected
- Option 2: keeps the two namespaces that caused the bug and keeps `session_task_id`/`session_base` alive solely as foreign-key carriers.
- Option 3: fixes the symptom by weakening the join; identical URLs across tasks/modes become ambiguous.
- Option 4: over-engineered for a defect fix; the split can be introduced later as an optional field without a schema bump.

## Consequences
- Invariant: after registration, `plan.id` is the id under which the runner records `done`/`failed`/`cancelled` and the id `remove_task` receives; a completed resumed run leaves no plan and no journal.
- `_ProgressCursor.session_task_id`, `ReleaseTaskRunner.run(session_task_id=…)` and the `session_task_id or task_id` branch disappear; `session_base` stays and is actually passed.
- The user's existing stale `session_state.json` self-heals: it is offered once more, then removed by the first run that reaches `_finalize_task` without draining.
- No runtime guard is added for unmatched journal events: retry-session tasks legitimately have no plan. The invariant is pinned by tests instead.
- `docs/DESIGN.md` states that the plan and the journal share the TaskRegistry task id.
