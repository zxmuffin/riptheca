<!-- doc-class: living -->
# ADR 0005 — `fragment_budget` and `max_fragments_per_file` for video parallelism

- Status: Accepted

## Context
Total video parallelism was previously `max_concurrent_downloads × 3` (12 × 3 = 36) via a per-file fragment count. Measurements on 29 videos showed 36 streams, no 403/429, gate utilization around 89 %. But on the tail, when 2–3 files were active, each took 3 fragments and 9 of 12 slots idled. Audio was unaffected: `-N 1` is hard.

## Decision
Limit total connections rather than the number of fragments per file:
`N = clamp(1, floor(fragment_budget / DownloadGate.in_use()), max_fragments_per_file)`.
It is computed after the slot is taken. Defaults `fragment_budget=36` (the previous peak), `max_fragments_per_file=8`; clamps `[3, 48]` and `[1, 16]`. AUDIO stays `-N 1`.

## Rejected
- Auto-cap without a budget (does not use idle capacity).
- A magic ceiling constant (it needs tuning).
- A separate `video_max_concurrent_downloads` (it regulates files, while the bound is connections).

## Consequences
- The peak does not change (12 × 3 = 36); the tail gets up to 8 streams per file.
- Validation covers a ceiling above the budget, a budget below the number of slots, and a ceiling above 16.
- A `config.cfg` still containing the retired per-file fragment key gives one unknown-key warning (see ADR 0015).
