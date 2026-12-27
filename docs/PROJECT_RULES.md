<!-- doc-class: living -->
# Project Rules

## Code style
- Every module starts with `from __future__ import annotations`; modern types (`X | None`, `list[...]`).
- Code, comments, docstrings and all user-facing UI messages are English; [`tests/server/test_ui_language.py`](tests/server/test_ui_language.py:1) pins English literals in `server`, `infra` and `main`.
- Layers: `core/` is domain only (ABC + Pydantic), with no imports of `infra`/`server`/`resolvers`.
- A broad `except Exception` is allowed only on I/O boundaries with `# noqa: BLE001` and logging.
- Executable names go only through [`infra.binaries.binary_name()`](infra/binaries.py:6) (adds `.exe` on Windows).

## Constraints and taboos
- Do not import `infra`/`server`/`resolvers` from `core/` — it breaks ports/adapters.
- Do not hardcode binary names or build paths to them by hand — only `binary_name()`.
- CORS grants extension origins only (`chrome-extension://`/`moz-extension://`); web page origins (including YouTube) are rejected and `/download` accepts any `http(s)` host (ADR 0009) — do not extend CORS or add a host allow-list without an ADR.
- Do not rely on CWD: relative `config.cfg`/`bin/`/`.cache/` are valid only after `os.chdir` in `main.py`.
- Change chronology lives only in `docs/CHANGELOG.md`; living docs (`ARCHITECTURE`, `DESIGN`) describe the **current** state — no "Update (…)" blocks, SPEC names or commit hashes.
- A commit is assembled from explicit paths (`git add <path>`); `git add -A` is not used: otherwise unrelated work (rules, tooling, docs config) lands in the commit and its origin cannot be recovered from the message later.
- Do not introduce `pyproject.toml`/linters — dependencies live only in [`requirements.txt`](requirements.txt:1).
- The configuration schema is only `DEFAULTS` in `infra/config.py`; an unknown key in `set()` → `KeyError`; on load any key absent from `DEFAULTS` — retired or misspelled alike — is ignored with one WARNING, reported as a validation issue (`unknown key 'x' — ignored`), and the owning file is rewritten without the line. There is no config-key migration and no list of retired names (ADR 0015, superseding the ADR 0012/0014 migration clauses): `_LEGACY_KEYS`, `_legacy_value()` and `_REMOVED_KEYS` no longer exist. An invalid value falls back to the default with one wording — `invalid value key=value — default 'X' will be used instead` (the same shape for `config_extended.cfg`).
- Logging is raised before `ConfigManager` is constructed (`peek_flags` → `clear_logs` → `setup_logging` → `ConfigManager`), otherwise `_load`/`_load_extended` messages are lost.
- `DEFAULTS` has 73 keys (14 str / 26 bool / 31 int / 2 float), kept in the flattened `SCHEMA` order; `SCHEMA` is the source of truth for sections and generation order and `DEFAULTS` mirrors its flattened order (`list(DEFAULTS) ==` flattened `SCHEMA`, pinned in `tests/infra/test_config.py`), `EXTENDED_KEYS` — 36 extended keys written only to `config_extended.cfg`, which is read only with `extend_config=true`; an extended key may also be set in `config.cfg`, and a key present in `config.cfg` wins over `config_extended.cfg`; `config.cfg` keeps 37 visible ones; `batch_get_albums`, `batch_get_eps` and `batch_get_singles` (bool, default `true`) lead `# Paths and layout` and choose which release types a YouTube Music artist page resolves; `overwrite_broken` (bool, default `true`) sits in `# Paths and layout` right after `overwrite`; `separate_release_types` (bool, default `true`) sits in `# Paths and layout` right after `separate_formats` and gates the `Albums`/`EPs`/`Singles` subfolder — `false` files every release type directly in the artist folder. `max_downloads_per_hour` (default 1250, `0` — off) bounds hourly downloads; `job_retries=1`, `job_retry_sleep_seconds=8` (int), `batch_retry_passes=0`. `music_embed_featured_artists` (bool, default `false`) switches `ARTIST` between primary and the whole `DownloadJob.artists` list; `folder_article_to_end` (bool, default `false`) moves a leading "The" to the end of the artist folder, `music_embed_sort_tags` (bool, default `false`) writes the artist-level sort tags (mp3 `TSOP`/`TSO2`, opus `ARTISTSORT`/`ALBUMARTISTSORT`). `max_concurrent_downloads` (default 12, clamp `[1, 16]`); the resolve-lane width (`_RESOLVE_POOL_SIZE = 2`) is an internal constant (ADR 0013); the releases-per-gate-pass window is `release_group_window` (default 2, clamp `[1, 8]`, ADR 0017); video fragmentation is set by the pair `fragment_budget` (default 36, clamp `[3, 48]`) and `max_fragments_per_file` (default 8, clamp `[1, 16]`); `_validate_semantics` warns when the ceiling exceeds the budget, the budget is below the number of slots, or the ceiling is above `16`; `youtube_client`/`youtube_audio_client`/`youtube_video_client` default to `default` (values with `web_embedded` or `visionos` produce a validation issue). The `# Names and metadata` keys are namespace-prefixed (`folder_`, `general_`, `music_`, `video_`, `video_to_audio_`) and emitted in alphabetical order (ADR 0008): `folder_article_to_end`, `general_sanitize_names`, `general_force_unicode`, `general_embed_metadata`, `music_clean_titles`, `music_embed_featured_artists`, `music_embed_sort_tags`, `music_embed_thumbnail_mp3`, `music_embed_thumbnail_opus`, `video_date_prefix_standalone`, `video_embed_chapters`, `video_to_audio_crop_thumbnail`, plus `ytdlp_check_for_updates`, `ytdlp_last_check`; `video_date_prefix_playlist` (bool, default `true`) drives the date prefix of YouTube playlist items and `video_date_prefix_standalone` (bool, default `false`) drives single videos and channel uploads; old key names in an existing `config.cfg` are ignored with a warning and fall back to defaults; `safe_quit_timeout` was removed together with the drain deadline, `download_timeout` was replaced by `download_stall_timeout` (default 120 s, `0` — disable).
- Config load warnings accumulate in `ConfigManager._validation_issues` and are read via `get_validation_issues() -> list[str]`; `main.py` prints them at startup. At the same time `_load()` may write technical details to the file log (`riptheca.log`): issues — reporter level, logger — diagnostics level; duplicating different detail levels is intentional. Separately `main.py` prints once per run the warning `Cookies are not configured: YouTube may refuse downloads.` when `ytdlp_cookies_source` is empty; when the field is set but empty, only the validation issue remains.
- The thumbnail cache lives at `.cache/thumbnails` (relative to cwd after `os.chdir`); size eviction is bounded by `cache_thumbnail_max_mb` (default `200`, `0` disables eviction); the only override is `cache_dir=` for tests.

## Dependencies and environment
- Environment: `setup_venv.bat` creates `.venv` and installs/updates the dependencies from `requirements.txt`.
- Install: `pip install -r requirements.txt` (`ytmusicapi==1.12.4` pinned, `pyinstaller>=6.0` included).
- Run: `python main.py` — composition root; raises Flask on `127.0.0.1:5000`.
- Tests: `pytest tests/ -v` (all), `pytest tests/integration/ -v` (integration only).
- Runtime artifacts (`config.cfg`, `config_extended.cfg`, `bin/`, `logs/`, `.cache/`, `*.log`) are in `.gitignore` and untracked in git (files remain on disk locally); `bin/` is filled by [`infra/updater.py`](infra/updater.py:1).
- Logs: `riptheca.log` (root logger), `yt-dlp.log` (logger `ytdlp`) and `riptheca_console.log` (logger `riptheca.console`, `propagate=False`), rotation 1 MB × 3; all log files are written into the `logs/` directory next to the exe.

## Tests
- Unit: `tests/<pkg>/test_<module>.py`, mirroring packages; no network and no real binaries.
- Integration: `tests/integration/`; real pipeline, only boundaries are mocked (`subprocess.Popen`, `subprocess.run`, `urllib.request.urlopen`, the ytmusicapi client).
- Fixtures: `pipeline` in `conftest.py`, helpers `install_popen`/`install_run` in `helpers.py`; everything in `tmp_path`.
- `tests/server/test_app.py` covers the retry queue, silent accept during the startup prompt and persistence on shutdown, using a per-test `retry_path`.
- Stubs in `tests/server/test_app.py` pass `FailureCategory` explicitly: `UNKNOWN` for generic `err`, `BOT` / `CONVERSION` / `FORMAT_UNAVAILABLE` / `HTTP_403` — where the scenario checks retry semantics.
- `server/app.py` pluralizes user-facing retry/failure messages (`item`/`items`) via `_pluralize` (N=1 → "1 item"); internal identifiers and the JSON schema do not change.
- `tests/core/test_naming.py` pins the date contract from [`core/naming.py`](core/naming.py:1): 8-digit and delimited strings → `YYYY.MM.DD`, garbage and `None` → `DATE_PLACEHOLDER`, the invariant `DATE_PREFIX_PLACEHOLDER == DATE_PLACEHOLDER + " - "`. Date formatting is not duplicated by hand in tests — only via `format_date`/`date_prefix`.
- Theme/progress tests check the resolved `_InfoLine.style`, and `_render_info_text` applies style only for a non-empty `style` — Rich forbids `style` with `append(Text)`. In `tests/infra/` there are `test_themes.py` (paint/restore background) and `test_rich_widgets.py` (re-export of columns from `infra/rich_widgets.py`).
- Extension ↔ Python: `tests/test_extension.py` (21 tests) pins parity `VIDEO_FORMATS`↔`VideoQuality`, `AUDIO_FORMATS`↔`AudioFormat`, `VIDEO_SORTS`↔`_VALID_VIDEO_SORTS` ([`server/routes.py`](server/routes.py:12)), artist markers↔`Router._is_artist_page`, manifest version↔`APP_VERSION` and manifest icon parity (16/32/48/96/128). It also pins the `notifications` permission and that notifications are sent only by `sendDownload`.
- `tests/core/test_naming_budget.py` pins the full-path budget for `core.naming.fit_filename`: track prefix and extension preserved, determinism, no trailing dots or spaces, a real case of an 84-character directory with a 180-character name.
- The integration `config` fixture sets `job_retry_sleep_seconds = 0`: `downloader._safe_sleep` does not use the injected `sleep_fn`, so the default 8 s backoff pushed `test_downloader_stall_fails_task` past the `wait_for_task` budget.
- [`tests/infra/test_windows_notify.py`](tests/infra/test_windows_notify.py:1) pins that Windows attention helpers (sound/taskbar) return `False` instead of raising when the platform or audio backend is unavailable.

## Verification
```bash
pytest tests/ -v                               # all tests
pytest tests/integration/ -v                   # integration only
pytest tests/infra/test_config.py -v           # one file
pytest tests/infra/test_config.py::test_name -v  # one test
```
Unit tests mirror the package structure (`tests/<pkg>/test_<module>.py`); integration tests use the `pipeline` fixture and `install_popen`/`install_run`, never touching real `config.cfg`/`bin/`.

## PROJECT_INDEX metrics
- Metrics are computed by `.scripts/doc_discovery.py --metrics` using the `metrics` block in [`docs.config.json`](docs.config.json:1): `Code LOC`/`Data LOC` — by **non-blank** lines (SLOC), `Files: N (code/data)` — the sum of the two groups, `Avg code LOC/file` — `Code LOC` / the number of **code** files; `God Files` — `>= god_file_loc` or (at `god_file_loc/10` and above) `>= 15 %` of `Code LOC`. This is a deliberate deviation from counting "all physical lines" (`wc -l`); when recomputing `PROJECT_INDEX.md`, take the numbers from `--metrics` so metrics do not "jump" between runs.
