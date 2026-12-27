<!-- doc-class: living -->
# ADR 0016 — Decode child-process output by detection, not by a fixed UTF-8 guess

- Status: Accepted

## Context
Symptom: in `logs/yt-dlp.log` the line `('Connection aborted.', ConnectionResetError(10054, '...'))` kept ASCII intact while Cyrillic became U+FFFD.

Reproduction: `bin\yt-dlp.exe --proxy http://127.0.0.1:1 ...` with `PYTHONIOENCODING=utf-8`/`PYTHONUTF8=1` in the environment writes `\xcf\xee\xe4\xea\xeb\xfe\xf7\xe5\xed\xe8\xe5` to the pipe — that is cp1251 for the Russian word "Connection", not UTF-8.

Conclusion: the frozen `bin/yt-dlp.exe` ignores `PYTHONIOENCODING`/`PYTHONUTF8` and writes stdout/stderr in the system ANSI code page (`sys.stdout.encoding` = cp1251), while the parent decoded the pipe as `utf-8` with `errors="replace"` in `_download_once()`, `ytdlp_resolver`, `ytmusic_resolver` and `_run_media_tool()`.

Consequences reach beyond the log: `--dump-single-json` goes through the same pipe, so non-ASCII values (titles) from resolvers also arrived as cp1251 and were corrupted by `errors="replace"`; the proper `--print-to-file` (explicit `encoding="utf-8"` inside yt-dlp) was not affected. A parent-side "UTF-8 end-to-end" fix is impossible because `PYTHONIOENCODING` does not reach the frozen exe.

## Options
| # | Option | Consequence |
|---|---|---|
| 1 | Byte detection: read the pipe as binary, choose the codec on the first non-ASCII line (`utf-8` strict → otherwise the system ANSI code page `locale.getpreferredencoding(False)`), the choice is sticky per process; `errors="replace"` only after the choice | Cyrillic reads correctly in both worlds (frozen exe and a real Python runtime), log and JSON titles stay intact; one shared helper + tests |
| 2 | Parent decodes with the ANSI code page (`locale.getpreferredencoding(False)`) at all sites | Cheap, but breaks if yt-dlp ever respects `PYTHONIOENCODING` or is replaced by a Python launch: opposite mojibake without diagnostics |
| 3 | Sanitize output only (strip non-printable) | Log readable, but error text is lost and resolver JSON stays broken — the cause is not fixed |
| 4 | Stop using text in the pipe: require yt-dlp to write everything to files | yt-dlp has no "errors to file" flag; breaks streaming parsing of `RIPT...` progress |

## Decision
Option 1. The only cause of the defect is a codec mismatch between writer and reader that cannot be fixed on the writer side; the reader must detect the codec from the data instead of guessing. A choice sticky per process removes the risk of line-by-line flapping on accidentally valid UTF-8 pairs of cp1251; `utf-8` is tried first, so future UTF-8 output (and the existing `--print-to-file`) reads unchanged.

Form: one helper in `infra/ytdlp_cli.py` — `decode_child_output(raw: bytes) -> str` and `iter_child_lines(stream) -> Iterator[str]`; the downloader switches `Popen` to a binary pipe, resolvers to `capture_output` without `text=True` followed by decoding. `PYTHONIOENCODING`/`PYTHONUTF8` in `env()` remain (harmless and needed for a real Python runtime), but the docstring no longer promises that they control the exe output.
Verification: unit tests on byte fixtures (a cp1251 Russian word, a UTF-8 string, a mixed stream, an ASCII-only string).

## Rejected
- Option 2: fixes today's build but reproduces the original error class when the binary changes; a hardcoded codec on one side is a regression that surfaces months later.
- Option 3: symptom instead of cause; resolver JSON (`--dump-single-json`) stays corrupted for non-ASCII titles.
- Option 4: yt-dlp has no such flag, and it breaks streaming progress parsing.

## Consequences
- Simpler: `yt-dlp.log` and failure messages are readable; resolver titles are correct; classification (`_classify_error`) stays on ASCII markers and does not depend on the codec.
- Harder: the downloader has its own line decoder instead of `text=True`; resolver tests must return bytes rather than `str` (subprocess.run stubs), although `decode_child_output` accepts `str` too.
- Unchanged: `retry_candidates.json` format, config keys, `display_text`/Rich layer, media-tool codecs (ffmpeg/ffprobe are native C tools, UTF-8).
