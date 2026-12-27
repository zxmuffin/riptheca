<!-- doc-class: living -->
# ADR 0003 — Session manifest (plan + journal) and Safe Quit drain

- Status: Accepted (amended by ADR 0010)

## Context
Only failures (`retry_candidates.json`) and pending requests on shutdown were persisted. The full task plan became known after the resolve lane but was stored nowhere, so Safe Quit with a drain either lost not-yet-started items or required a repeated resolve. A long-lived session snapshot was needed that lets the batch continue from the track boundary without a repeated resolve and without O(N²) writes per item.

## Options
| # | Option | Consequence |
|---|---|---|
| 1 | An immutable plan (JSON) + an append-only journal (JSONL), compacted on a clean exit | O(1) write per event; resume reads the plan without resolve; journal replay after a crash |
| 2 | A single JSON snapshot rewritten on every item | O(N²) I/O on long lists |
| 3 | Reuse `retry_candidates.json` as the carrier | Mixes "retry" and "resume"; the startup prompt would offer never-started tracks |

## Decision
Option 1. The plan is written once after resolve+Sorter, the journal receives short events (`started`/`done`/`failed`/`cancelled`), on a clean exit the journal is merged into the plan, on a crash it is replayed dropping a broken last tail.

## Rejected
- Option 2: quadratic rewrite per item; a disproportionate price for schema simplicity.
- Option 3: loses the plan/order and emits a "retry failures prompt" for not-started tasks; the `Retry failed items?` contract starts lying.

## Consequences
- New files `session_state.json` (schema=1, plan, paths relative to the expanded `base`) and `session_state.journal` (JSONL). A broken file is quarantined; an unknown schema is ignored with a warning; the record is deleted when all items are terminal.
- `Sorter` is raised into the resolve lane so the plan fixes `output_dir`/`filename_template`; the completed path is written from `_handle_complete` after `_reconcile_title`.
- `DownloadGate` gets a third state DRAINING: in-flight downloads finish, queued pool futures are cancelled by a skip sentinel (not a failure, not a retry), group advancement and the resolve→executor handoff stop.
- `safe_quit()` → drain → immediate `shutdown()`; Ctrl+C stays instant, a repeated F10 = Force Quit, no timeout.
- Startup: the resume prompt, then the retry prompt; pending requests on drain go to the manifest as a queued task state, not to the retry queue. (ADR 0010 later replaced the original task state value with `queued`.)
- Pause and `max_concurrent_downloads` are not written to the manifest (concurrency comes from config, pause starts reset).
