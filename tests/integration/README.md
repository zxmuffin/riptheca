<!-- doc-class: living -->
# Integration tests

End-to-end tests wiring the real pipeline layers (Router, Sorter, YTDLPDownloader,
PostProcessor, TaskRegistry, RipthecaServer) with mocked outer boundaries only.

## What is mocked

- `subprocess.Popen` in `downloader.ytdlp_downloader` (downloads)
- `subprocess.run` in resolvers (`--dump-single-json`)
- `urllib.request.urlopen` in `postprocessing.thumbnail_manager` (thumbnails)
- the `ytmusicapi` client object (injected as `Mock`)
  - for the artist pipeline, `client._send_request` returns canned `sectionListRenderer`/`musicShelfRenderer` payloads (with continuation tokens)

Real `config.cfg`, `bin/` and the user `download_folder` are never touched;
everything runs inside pytest `tmp_path`.

## Run

    pytest tests/integration/ -v

Full suite:

    pytest tests/ -v

## Adding a test

Use the `pipeline` fixture from `conftest.py`, then:

    task_id = start_download(pipeline["client"], URL)
    record = wait_for_task(pipeline["server"].tasks, task_id)

Install boundary mocks with `install_popen` / `install_run` from `helpers.py`.
Files created by the mocked downloader are placed under `tmp_dirs["download"]`.
