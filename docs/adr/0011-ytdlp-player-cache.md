<!-- doc-class: living -->
# ADR 0011 — yt-dlp player-JS fetch per process

- Status: Accepted — outcome: documented limitation

## Context
- The shared cache dir lives in `infra/ytdlp_cli.base_args()` (`--cache-dir <bin_dir.parent>/.cache/ytdlp`), used by the downloader, resolvers and the channelId fallback.
- A log still showed 92 `Downloading player` lines (plus `Failed to load player for JS challenge ... Read timed out`), while `.cache/ytdlp` held only 7 `youtube-sigfuncs` files; a later sequential job still re-fetched the player.
- The downloader runs exactly one yt-dlp process per job (`IDownloader.download(job)`): progress per task id, per-job retries/403/429 classification, stall watchdog, `--print-to-file` result discovery and date-prefix renaming all assume a 1:1 job-to-process mapping.
- A network probe of the player-cache behavior failed (empty temp cache dir, no process), so whether the bundled yt-dlp can persist the player script at all remained unproven.

## Options
| # | Option | Consequence |
|---|---|---|
| 1 | Native yt-dlp player cache: bounded probe for a supported flag/version, then wire it into `base_args()` | One shared setting; all callers get the fix; no pipeline change; only works if yt-dlp supports persistence |
| 2 | Single-flight warm-up of the first player fetch per mode before fan-out | Serializes the first fetch only; the sequential-job evidence says every process fetches independently, so the count stays O(jobs) |
| 3 | Batch multiple job URLs into one yt-dlp invocation | One player fetch per process, but breaks the 1:1 job-to-process contract (progress, retries, date-prefix, stall, result mapping) and needs a new batch download port |
| 4 | Stagger / cap initial download concurrency | Smooths the burst of player fetches; the total number is unchanged |
| 5 | Accept and document as a known limitation | The player fetches per run remain; no code change |

## Decision
Option 1, with a bounded spike first. Option 1 is the only candidate that can remove the per-process fetch without breaking the per-job `IDownloader` contract, and it is cheap and reversible. The spike runs the bundled yt-dlp against two test videos with the shared `--cache-dir` and `--verbose`, records `Downloading player` lines and the `.cache/ytdlp` tree, and checks documented flags/`--extractor-args`/newer version for a persistent player cache. Acceptance criterion: the second sequential invocation emits zero `Downloading player` lines with the same cache dir. If a flag/version achieves this, it is wired once in `infra/ytdlp_cli.base_args()` with a test pin. If it does not, the decision falls back to Option 5 (documented limitation) — Option 3 is only reconsidered if measured player-fetch latency exceeds a budget that justifies the contract change.

The spike found no supported native player cache; the outcome is Option 5: the player JS is re-fetched per yt-dlp process and this is an accepted limitation.

## Rejected
- Option 2: rejected on the evidence — a sequential later job re-fetched the player, so serializing the first fetch cannot reduce the total fetch count.
- Option 3: the only proven reduction, but it changes the downloader contract and the per-job progress/retry/result path; not justified while the limitation is cheap.
- Option 4: reduces burst pressure only, not the number of fetches.
- Option 5 as first choice: it closes the question without testing the cheapest hypothesis.

## Consequences
- A short, read-only probe step precedes any code; no product code changes until the probe outcome is recorded.
- If Option 1 passes: one flag or version pin in `ytdlp_cli.base_args()` fixes downloader, resolvers and channelId fallback at once.
- In the accepted outcome, the measured counts are documented as a known limitation; Option 3 stays an explicit future decision.
- No change to `.cache/ytdlp` layout, config keys or the `IDownloader` contract.
