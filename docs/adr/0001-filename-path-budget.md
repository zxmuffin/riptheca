<!-- doc-class: living -->
# ADR 0001 — Path-length budget for file names

- Status: Accepted

## Context
A download failed with a `postprocess:` error (`[Errno 2] No such file or directory`) while the file on disk existed, had a non-zero size and played after its name was shortened. The directory path was 85 characters and the file name 180 characters, totaling 265 against the Win32 limit of 259; neighbouring tracks fit and passed.

The Windows build manifest did not declare `longPathAware`, so the application could not see the long path, and no length limit existed in `Sorter._filename`. A path access failure was additionally masked as a postprocessing error.

## Options
| # | Option | Consequence |
|---|---|---|
| 1 | Limit the full-path budget in `Sorter._filename` via a helper in `core/naming.py`; keep the `NN - ` prefix and the extension, truncate the title deterministically, reserve space for the `_N` suffix | The name is shortened only when the budget is exceeded; works for all consumers, including third-party players; changes the names of some tracks |
| 2 | Only `longPathAware` in the Windows manifest | Our process gets access to long paths, third-party players do not; requires `LongPathsEnabled` in the machine registry; the problem remains visible to the user |
| 3 | `\\?\` prefix on all IO boundaries | Many edit points; the prefix lands in `filename_template` and in `-o` for yt-dlp, i.e. in the persistent queue contract; players still do not play |
| 4 | Validation only: fail with an explicit message when the budget is exceeded, without renaming | No silent breakage, but the track is not downloaded at all; the user is forced to change settings |
| 5 | Option 1 + option 2 + diagnostics of file existence after download | Covers both the application and third-party consumers, and removes the masking of the error as postprocess |

## Decision
Option 5 is chosen. The file must remain usable for third-party consumers, not only for the application, so the length limit is the main contract, and long-path support only insures the case where `output_dir` itself is already deep and truncating the name does not help. Diagnostics are part of the decision because a clear path error was previously reported as a vague postprocess failure.

## Rejected
- Option 2: does not eliminate unplayability for players and depends on the registry of a specific machine; suitable only as an addition.
- Option 3: drags `\\?\` into persistent contracts (queue, `-o` for yt-dlp) and does not solve the user problem.
- Option 4: refuses to download where the user expects a file; losing a track because of metadata length is disproportionate.
- Option 1 without diagnostics: leaves the "path inaccessible" error class indistinguishable from a tag error.

## Consequences
- New names appear only for tracks whose full path exceeds the budget; truncation is deterministic and reproducible across repeated runs.
- An explicit truncation rule is required: keep `NN - ` and the extension, trim the descriptive part, strip trailing dots and spaces, do not create collisions with existing names.
- The budget is a constant; no config key is introduced.
- A tag write failure with an accessible file must become a warning, not an item failure; file inaccessibility must give a separate message instead of `postprocess:`.
- Existing files with long names are not renamed automatically; a retry-queue record for an affected track must be deleted manually because it stores an already resolved `filename_template`.
- `POSTPROCESS` remains in the non-retryable set, but a deterministic path access failure must not be masked as it.
