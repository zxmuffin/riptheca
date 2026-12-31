"""Tests for downloader.ytdlp_downloader."""

from __future__ import annotations

import os
import subprocess
import threading
import time

import pytest

from core.failures import FailureCategory
from core.interfaces import IConfig, IProgressReporter
from core.models import (
    AudioFormat,
    DownloadJob,
    DownloadMode,
    ReleaseGroup,
    ReleaseType,
    VideoQuality,
)
from downloader.pacing import PacingBudget, RateLimitError
from downloader.ytdlp_downloader import (
    DownloadGate,
    YTDLPDownloader,
    _BatchAbortedError,
    _BotDetectionError,
    _CancelledError,
    _ConversionError,
    _DrainedError,
    _FormatUnavailableError,
    _GeoBlockedError,
    _JSChallengeError,
    _RetryableDownloadError,
    _StallWatchdog,
    _effective_percent,
    _job_tag,
    _progress_percent,
)


# ---------------------------------------------------------------- helpers
def make_config(mocker, **values):
    config = mocker.Mock(spec=IConfig)
    config.get.side_effect = (
        lambda key, default=None: values.get(key, default)
    )
    return config


def make_audio_job(**kwargs):
    defaults = dict(
        url="https://example.com/a",
        mode=DownloadMode.AUDIO,
        title="A",
        audio_format=AudioFormat.MP3,
    )
    defaults.update(kwargs)
    return DownloadJob(**defaults)


def make_video_job(**kwargs):
    defaults = dict(
        url="https://example.com/v",
        mode=DownloadMode.VIDEO,
        title="V",
        video_quality=VideoQuality.BEST,
    )
    defaults.update(kwargs)
    return DownloadJob(**defaults)


def make_reporter(mocker):
    return mocker.Mock(spec=IProgressReporter)


def make_group(jobs):
    return ReleaseGroup(
        type=ReleaseType.ALBUM,
        title="X",
        artist="Y",
        jobs=jobs,
    )


def write_file(path, content):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(content)


def patch_tmp(mocker, files_content=""):
    import tempfile

    created = []

    def fake_make_tmp(suffix):
        handle = tempfile.NamedTemporaryFile(
            mode="w", suffix=suffix, delete=False, encoding="utf-8"
        )
        handle.close()
        created.append(handle.name)
        if suffix == ".files.txt":
            with open(handle.name, "w", encoding="utf-8") as out:
                out.write(files_content)
        return handle.name

    mocker.patch.object(
        YTDLPDownloader, "_make_tmp", side_effect=fake_make_tmp
    )
    return created


def patch_popen(mocker, lines, returncode=0):
    proc = mocker.Mock()
    proc.stdout = iter(lines)
    proc.returncode = returncode
    proc.wait.return_value = returncode
    popen = mocker.patch(
        "downloader.ytdlp_downloader.subprocess.Popen",
        return_value=proc,
    )
    return popen, proc


class ImmediateTimer:
    def __init__(self, interval, function, args=()):
        self.interval = interval
        self.function = function
        self.args = args
        self.daemon = False

    def start(self):
        self.function(*self.args)

    def cancel(self):
        pass


# ------------------------------------------------ common args / clients
def test_common_args_audio_defaults(mocker):
    config = make_config(mocker)
    downloader = YTDLPDownloader(config=config)
    mocker.patch.object(downloader, "_node_available", return_value=False)
    args = downloader._common_args(make_audio_job())
    for flag in [
        "--newline", "--remote-components",
        "ejs:npm", "--geo-bypass", "--sleep-requests", "0.5",
        "--sleep-interval", "1", "--max-sleep-interval", "2",
        "--extractor-retries", "2", "--retry-sleep", "5",
        "--cache-dir", "--retries", "3",
    ]:
        assert flag in args
    assert "-N" not in args
    assert "youtube:player_client=default" in args
    assert "--embed-metadata" not in args
    assert "--embed-chapters" not in args


def test_audio_selector_prefers_dash_over_hls():
    downloader = YTDLPDownloader()
    args = downloader._mode_args(
        make_audio_job(audio_format=AudioFormat.OPUS)
    )
    selector = args[args.index("-f") + 1]
    assert selector.startswith("ba[acodec=opus][protocol!=m3u8]")
    assert selector.endswith("/ba[acodec=opus]/ba/best")


def test_common_args_limits_fragment_retries(mocker):
    config = make_config(mocker)
    downloader = YTDLPDownloader(config=config)
    mocker.patch.object(downloader, "_node_available", return_value=False)
    args = downloader._common_args(make_audio_job())
    assert args[args.index("--fragment-retries") + 1] == "3"


def test_common_args_caches_player_js(mocker):
    config = make_config(mocker)
    downloader = YTDLPDownloader(config=config)
    mocker.patch.object(downloader, "_node_available", return_value=False)
    args = downloader._common_args(make_audio_job())
    cache_dir = args[args.index("--cache-dir") + 1]
    assert cache_dir.replace("\\", "/").endswith(".cache/ytdlp")


def test_common_args_js_runtime_when_node_exists(mocker):
    config = make_config(mocker)
    downloader = YTDLPDownloader(config=config)
    mocker.patch.object(downloader, "_node_available", return_value=True)
    args = downloader._common_args(make_audio_job())
    assert args[args.index("--js-runtime") + 1] == "node"


def test_common_args_video_embeds_metadata_only(mocker):
    config = make_config(mocker)
    downloader = YTDLPDownloader(config=config)
    mocker.patch.object(downloader, "_node_available", return_value=False)
    args = downloader._common_args(make_video_job())
    assert "--embed-metadata" in args
    assert "--embed-chapters" in args
    assert "--embed-thumbnail" not in args


def test_common_args_audio_client_override(mocker):
    config = make_config(mocker, youtube_audio_client="android")
    downloader = YTDLPDownloader(config=config)
    mocker.patch.object(downloader, "_node_available", return_value=False)
    args = downloader._common_args(make_audio_job())
    assert "youtube:player_client=android" in args


def test_common_args_video_ignores_audio_client(mocker):
    config = make_config(mocker, youtube_audio_client="android")
    downloader = YTDLPDownloader(config=config)
    mocker.patch.object(downloader, "_node_available", return_value=False)
    args = downloader._common_args(make_video_job())
    assert "youtube:player_client=default" in args


def test_common_args_audio_client_multi_list(mocker):
    config = make_config(
        mocker, youtube_audio_client="android,ios"
    )
    downloader = YTDLPDownloader(config=config)
    mocker.patch.object(downloader, "_node_available", return_value=False)
    args = downloader._common_args(make_audio_job())
    idx = args.index("--extractor-args")
    assert args[idx + 1] == "youtube:player_client=android,ios"


def test_common_args_audio_client_web_embedded_falls_back(mocker):
    config = make_config(
        mocker, youtube_audio_client="web_embedded,visionos"
    )
    downloader = YTDLPDownloader(config=config)
    mocker.patch.object(downloader, "_node_available", return_value=False)
    args = downloader._common_args(make_audio_job())
    idx = args.index("--extractor-args")
    assert args[idx + 1] == "youtube:player_client=default"


def test_cookie_args_browser(mocker):
    config = make_config(
        mocker,
        ytdlp_cookies_source="browser",
        ytdlp_cookies_browser="firefox",
    )
    downloader = YTDLPDownloader(config=config)
    assert downloader._cookie_args() == [
        "--cookies-from-browser",
        "firefox",
    ]


def test_cookie_args_file(mocker):
    config = make_config(
        mocker,
        ytdlp_cookies_source="file",
        ytdlp_cookies_file="/path/cookies.txt",
    )
    downloader = YTDLPDownloader(config=config)
    assert downloader._cookie_args() == [
        "--cookies",
        "/path/cookies.txt",
    ]


def test_cookie_args_empty(mocker):
    config = make_config(mocker)
    downloader = YTDLPDownloader(config=config)
    assert downloader._cookie_args() == []


# ------------------------------------------------------------- mode args
def test_mode_args_audio_mp3(mocker):
    downloader = YTDLPDownloader()
    args = downloader._mode_args(
        make_audio_job(audio_format=AudioFormat.MP3)
    )
    assert args == [
        "-x", "--audio-quality", "0", "--audio-format", "mp3",
        "-f", "ba[protocol!=m3u8]/ba/best", "-N", "1",
    ]


def test_mode_args_audio_opus(mocker):
    downloader = YTDLPDownloader()
    args = downloader._mode_args(
        make_audio_job(audio_format=AudioFormat.OPUS)
    )
    assert "-x" in args
    assert args[args.index("--audio-format") + 1] == "opus"


def test_mode_args_audio_opus_forces_opus_source(mocker):
    downloader = YTDLPDownloader()
    job = make_audio_job(audio_format=AudioFormat.OPUS)
    args = downloader._mode_args(job)
    assert "-f" in args
    idx = args.index("-f")
    assert args[idx + 1] == (
        "ba[acodec=opus][protocol!=m3u8]/ba[protocol!=m3u8]"
        "/ba[acodec=opus]/ba/best"
    )
    assert args[args.index("-N") + 1] == "1"


def test_mode_args_audio_opus_has_best_fallback(mocker):
    downloader = YTDLPDownloader()
    job = make_audio_job(audio_format=AudioFormat.OPUS)
    args = downloader._mode_args(job)
    idx = args.index("-f")
    assert args[idx + 1].endswith("/best")


def test_mode_args_audio_mp3_uses_dash_filter(mocker):
    downloader = YTDLPDownloader()
    job = make_audio_job(audio_format=AudioFormat.MP3)
    args = downloader._mode_args(job)
    assert args[args.index("-f") + 1] == "ba[protocol!=m3u8]/ba/best"
    assert args[args.index("-N") + 1] == "1"


def test_mode_args_video_best(mocker):
    config = make_config(mocker)
    downloader = YTDLPDownloader(config=config)
    job = make_video_job(
        video_quality=VideoQuality.BEST, filename_template=None
    )
    args = downloader._mode_args(job)
    assert args[0] == "-f"
    assert args[1] == "bestvideo+bestaudio/best"
    assert "--remux-video" in args
    assert "mkv" in args
    assert "--merge-output-format" in args
    assert "--embed-thumbnail" in args
    assert args[args.index("-N") + 1] == "8"


def test_video_fragments_share_budget(mocker):
    downloader = YTDLPDownloader(config=make_config(mocker))
    downloader._gate.in_use = lambda: 12
    args = downloader._mode_args(make_video_job())
    assert args[args.index("-N") + 1] == "3"


def test_video_fragments_respect_ceiling(mocker):
    downloader = YTDLPDownloader(
        config=make_config(
            mocker,
            fragment_budget=48,
            max_fragments_per_file=4,
        )
    )
    downloader._gate.in_use = lambda: 1
    args = downloader._mode_args(make_video_job())
    assert args[args.index("-N") + 1] == "4"


def test_mode_args_video_1080(mocker):
    downloader = YTDLPDownloader()
    job = make_video_job(video_quality=VideoQuality.Q1080)
    args = downloader._mode_args(job)
    assert (
        "bestvideo[height<=1080]+bestaudio/"
        "best[height<=1080]/best"
    ) in args
    assert "-N" in args


def test_mode_args_video_sort(mocker):
    downloader = YTDLPDownloader()
    job = make_video_job(video_sort="res,br")
    args = downloader._mode_args(job)
    assert args[args.index("-S") + 1] == "res,br"
    assert "-N" in args


def test_mode_args_no_embed_thumbnail(mocker):
    config = make_config(mocker, music_embed_thumbnail_mp3=False)
    downloader = YTDLPDownloader(config=config)
    args = downloader._mode_args(make_video_job())
    assert "--embed-thumbnail" not in args
    assert "-N" in args


def test_remux_extension_from_template(mocker):
    job = make_video_job(filename_template="track.mp4")
    assert YTDLPDownloader._remux_extension(job) == "mp4"


def test_remux_extension_default(mocker):
    job = make_video_job(filename_template=None)
    assert YTDLPDownloader._remux_extension(job) == "mkv"


# --------------------------------------------------------------- overwrite
@pytest.mark.parametrize(
    "mode,flag",
    [
        ("overwrite", "--force-overwrites"),
        ("no_overwrite", "--no-overwrites"),
        ("continue", "--continue"),
    ],
)
def test_overwrite_args(mocker, mode, flag):
    config = make_config(mocker, overwrite=mode)
    downloader = YTDLPDownloader(config=config)
    assert downloader._overwrite_args() == [flag]


def test_overwrite_args_unknown_mode_falls_back_to_continue(mocker):
    # Unknown values must never escalate to --force-overwrites.
    config = make_config(mocker, overwrite="merge")
    downloader = YTDLPDownloader(config=config)
    assert downloader._overwrite_args() == ["--continue"]


# ----------------------------------------------------------- download path
def test_progress_row_waits_for_the_download_slot(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/path/to/Track.mp3\n")
    patch_popen(
        mocker,
        ["[download] 50.0%\n", "[download] 100.0%\n"],
        returncode=0,
    )
    downloader = YTDLPDownloader(bin_dir=str(tmp_path / "bin"))
    rows_at_slot: list[int] = []

    def probe(stop_event):
        rows_at_slot.append(reporter.start_task.call_count)

    mocker.patch.object(
        downloader._gate, "acquire", side_effect=probe
    )
    job = make_audio_job(output_dir=str(tmp_path))
    result = downloader.download(job, reporter)
    assert result == "/path/to/Track.mp3"
    assert rows_at_slot == [0]
    expected_id = YTDLPDownloader._task_id(job)
    reporter.start_task.assert_called_once_with(
        expected_id, job.title
    )


def test_download_success_returns_final_path(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/path/to/Track.mp3\n")
    patch_popen(
        mocker,
        ["[download] 50.0%\n", "[download] 100.0%\n"],
        returncode=0,
    )
    downloader = YTDLPDownloader(bin_dir=str(tmp_path / "bin"))
    job = make_audio_job(output_dir=str(tmp_path))
    result = downloader.download(job, reporter)
    assert result == "/path/to/Track.mp3"
    expected_id = YTDLPDownloader._task_id(job)
    reporter.start_task.assert_called_once_with(expected_id, job.title)
    reporter.update_task.assert_any_call(expected_id, 50.0)
    reporter.update_task.assert_any_call(expected_id, 100.0)
    reporter.finish_task.assert_called_once_with(
        expected_id, outcome="done"
    )


@pytest.mark.parametrize(
    "line,expected",
    [
        ("[download] 50.0%", 50.0),
        (
            "[download] 100.0% of ~   1.00KiB at 487.69B/s "
            "ETA Unknown (frag 0/39)",
            0.0,
        ),
        (
            "[download]   4.3% of ~  39.00KiB at 487.69B/s "
            "ETA Unknown (frag 0/39)",
            0.0,
        ),
        (
            "[download]  53.9% of ~ 276.41MiB at 6.76MiB/s "
            "ETA 00:25 (frag 20/39)",
            100.0 * 20 / 39,
        ),
        (
            "[download]  53.9% of ~ 276.41MiB at 6.76MiB/s "
            "ETA 00:25",
            53.9,
        ),
        (
            "[download] 100.0% of ~ 500.00KiB at 1MiB/s "
            "ETA Unknown",
            None,
        ),
        (
            "[download] 100.0% of ~   2.00MiB at 1MiB/s "
            "ETA Unknown",
            100.0,
        ),
    ],
)
def test_effective_percent(line, expected):
    result = _effective_percent(line)
    if expected is None:
        assert result is None
    else:
        assert result == pytest.approx(expected)


def test_download_ignores_tiny_total_fragment_spike(
    mocker, tmp_path
):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/path/to/Track.mp3\n")
    patch_popen(
        mocker,
        [
            "[download] 100.0% of ~   1.00KiB at 487.69B/s "
            "ETA Unknown (frag 0/39)\n",
            "[download]   4.3% of ~  39.00KiB at 487.69B/s "
            "ETA Unknown (frag 0/39)\n",
            "[download]  53.9% of ~ 276.41MiB at 6.76MiB/s "
            "ETA 00:25 (frag 20/39)\n",
        ],
        returncode=0,
    )
    downloader = YTDLPDownloader(
        bin_dir=str(tmp_path / "bin")
    )
    job = make_audio_job(output_dir=str(tmp_path))
    downloader.download(job, reporter)
    percents = [
        call.args[1]
        for call in reporter.update_task.call_args_list
    ]
    assert percents[0] == 0.0
    assert all(value < 99.0 for value in percents)
    assert any(
        value == pytest.approx(100.0 * 20 / 39)
        for value in percents
    )


def test_debug_lines_carry_job_tag(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/path/to/Track.mp3\n")
    patch_popen(
        mocker,
        ["[download] 50.0%\n"],
        returncode=0,
    )
    ytdlp_log = mocker.Mock()
    mocker.patch(
        "downloader.ytdlp_downloader.get_logger",
        return_value=ytdlp_log,
    )
    downloader = YTDLPDownloader(
        bin_dir=str(tmp_path / "bin"),
        config=make_config(mocker, debug=True),
    )
    job = make_audio_job(output_dir=str(tmp_path))
    downloader.download(job, reporter)
    tag = _job_tag(YTDLPDownloader._task_id(job))
    ytdlp_log.debug.assert_any_call(
        "[%s] START %s", tag, job.url
    )
    ytdlp_log.debug.assert_any_call(
        "[%s] %s", tag, "[download] 50.0%"
    )


def test_progress_percent_bytes():
    vcodec, pct = _progress_percent(
        "RIPT|downloading|606|avc1|none|100|200|150|NA|NA"
    )
    assert vcodec == "avc1"
    assert pct == pytest.approx(50.0)


def test_progress_percent_fragments_win():
    vcodec, pct = _progress_percent(
        "RIPT|downloading|606|avc1|none|1000|2000|NA|20|40"
    )
    assert vcodec == "avc1"
    assert pct == pytest.approx(50.0)


def test_progress_percent_audio_codec():
    vcodec, pct = _progress_percent(
        "RIPT|downloading|140|none|mp4a|50|100|NA|NA|NA"
    )
    assert vcodec == "none"
    assert pct == pytest.approx(50.0)


def test_progress_percent_unknown_fields():
    vcodec, pct = _progress_percent(
        "RIPT|downloading|NA|NA|NA|NA|NA|NA|NA|NA"
    )
    assert vcodec == "NA"
    assert pct is None


def test_progress_percent_ignores_other_lines():
    assert _progress_percent("[download] 50.0%") == ("", None)


def test_common_args_includes_progress_template(mocker):
    downloader = YTDLPDownloader()
    args = downloader._common_args(make_audio_job())
    idx = args.index("--progress-template")
    template = args[idx + 1]
    assert "RIPT|" in template
    assert "%(info.vcodec)s" in template
    assert "%(progress.fragment_index)s" in template


def test_video_skips_audio_template_progress(
    mocker, tmp_path
):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/path/to/V.mkv\n")
    patch_popen(
        mocker,
        [
            "RIPT|downloading|606|avc1|none|100|200|NA|NA|NA\n",
            "RIPT|downloading|140|none|mp4a|90|100|NA|NA|NA\n",
        ],
        returncode=0,
    )
    downloader = YTDLPDownloader(
        bin_dir=str(tmp_path / "bin")
    )
    job = make_video_job(output_dir=str(tmp_path))
    downloader.download(job, reporter)
    percents = [
        call.args[1]
        for call in reporter.update_task.call_args_list
    ]
    assert pytest.approx(50.0) in percents
    assert pytest.approx(90.0) not in percents


def test_video_waits_for_video_template(
    mocker, tmp_path
):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/path/to/V.mkv\n")
    patch_popen(
        mocker,
        [
            "RIPT|downloading|140|none|mp4a|50|100|NA|NA|NA\n",
            "RIPT|downloading|606|avc1|none|80|200|NA|NA|NA\n",
        ],
        returncode=0,
    )
    downloader = YTDLPDownloader(
        bin_dir=str(tmp_path / "bin")
    )
    job = make_video_job(output_dir=str(tmp_path))
    downloader.download(job, reporter)
    percents = [
        call.args[1]
        for call in reporter.update_task.call_args_list
    ]
    assert pytest.approx(40.0) in percents
    assert pytest.approx(50.0) not in percents


def test_audio_mode_shows_template_progress(
    mocker, tmp_path
):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/path/to/A.mp3\n")
    patch_popen(
        mocker,
        [
            "RIPT|downloading|140|none|mp4a|50|100|NA|NA|NA\n",
        ],
        returncode=0,
    )
    downloader = YTDLPDownloader(
        bin_dir=str(tmp_path / "bin")
    )
    job = make_audio_job(output_dir=str(tmp_path))
    downloader.download(job, reporter)
    percents = [
        call.args[1]
        for call in reporter.update_task.call_args_list
    ]
    assert pytest.approx(50.0) in percents


def test_download_includes_print_to_file_args(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/x.mp3\n")
    popen, _ = patch_popen(mocker, [], returncode=0)
    downloader = YTDLPDownloader()
    job = make_audio_job(output_dir=str(tmp_path))
    downloader.download(job, reporter)
    args = popen.call_args.args[0]
    assert "--print-to-file" in args
    assert "after_move:filepath" in args
    assert "upload_date" in args
    assert "release_date" in args
    assert "release_year" in args
    assert "playlist_title" not in args
    assert "after_move:title" in args
    assert args.count("--print-to-file") == 6
    assert args[-1] == job.url
    assert "encoding" not in popen.call_args.kwargs


def test_download_once_does_not_create_playlist_title_tmp(
    mocker, tmp_path
):
    created = patch_tmp(mocker, files_content="/x.mp3\n")
    patch_popen(mocker, [], returncode=0)
    downloader = YTDLPDownloader()
    job = make_audio_job(output_dir=str(tmp_path))
    downloader._download_once(job, make_reporter(mocker), "task-1")
    assert not any(
        path.endswith(".playlist_title.txt") for path in created
    )


def test_ytdlp_args_do_not_include_playlist_title(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/x.mp3\n")
    popen, _ = patch_popen(mocker, [], returncode=0)
    downloader = YTDLPDownloader()
    job = make_audio_job(output_dir=str(tmp_path))
    downloader._download_once(job, reporter, "task-1")
    args = popen.call_args.args[0]
    assert args.count("--print-to-file") == 6
    assert "playlist_title" not in args


def test_download_cleans_temp_files_on_success(mocker, tmp_path):
    reporter = make_reporter(mocker)
    created = patch_tmp(mocker, files_content="/x.mp3\n")
    patch_popen(mocker, [], returncode=0)
    downloader = YTDLPDownloader()
    job = make_audio_job(output_dir=str(tmp_path))
    downloader.download(job, reporter)
    for path in created:
        assert not os.path.exists(path)


# ------------------------------------------------------------------ errors
def test_download_returncode_failure(mocker, tmp_path):
    reporter = make_reporter(mocker)
    created = patch_tmp(mocker, files_content="/x.mp3\n")
    popen, _ = patch_popen(mocker, [], returncode=1)
    downloader = YTDLPDownloader()
    job = make_audio_job(output_dir=str(tmp_path))
    with pytest.raises(RuntimeError, match="returncode 1"):
        downloader.download(job, reporter)
    assert popen.call_count == 1
    reporter.finish_task.assert_called_once_with(
        YTDLPDownloader._task_id(job), outcome="failed"
    )
    for path in created:
        assert not os.path.exists(path)


def install_popen_sequence(mocker, sequence):
    procs = []
    for lines, returncode in sequence:
        proc = mocker.Mock()
        proc.stdout = iter(lines)
        proc.returncode = returncode
        proc.wait.return_value = returncode
        procs.append(proc)
    popen = mocker.patch(
        "downloader.ytdlp_downloader.subprocess.Popen",
        side_effect=procs,
    )
    return popen, procs


# ------------------------------------------------------- retry logic
def test_download_403_retries_and_succeeds(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/retry/Track.mp3\n")
    popen, _ = install_popen_sequence(
        mocker,
        [
            (["ERROR: HTTP Error 403: Forbidden\n"], 1),
            (["[download] 100.0%\n"], 0),
        ],
    )
    config = make_config(
        mocker, job_retries=2, job_retry_sleep_seconds=0
    )
    downloader = YTDLPDownloader(config=config)
    job = make_audio_job(output_dir=str(tmp_path))
    result = downloader.download(job, reporter)
    assert result == "/retry/Track.mp3"
    assert popen.call_count == 2
    reporter.finish_task.assert_called_once_with(
        YTDLPDownloader._task_id(job), outcome="done"
    )


def test_download_403_retries_exhausted(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/x.mp3\n")
    failure = (["ERROR: HTTP Error 403: Forbidden\n"], 1)
    popen, _ = install_popen_sequence(mocker, [failure, failure, failure])
    config = make_config(
        mocker, job_retries=2, job_retry_sleep_seconds=0
    )
    downloader = YTDLPDownloader(config=config)
    job = make_audio_job(output_dir=str(tmp_path))
    with pytest.raises(_RetryableDownloadError, match="403") as info:
        downloader.download(job, reporter)
    assert info.value.category == FailureCategory.HTTP_403
    assert popen.call_count == 3
    reporter.finish_task.assert_called_once_with(
        YTDLPDownloader._task_id(job), outcome="failed"
    )


def test_download_failure_discards_produced_output(mocker, tmp_path):
    reporter = make_reporter(mocker)
    target = tmp_path / "Track.opus"
    target.write_bytes(b"partial")
    patch_tmp(mocker, files_content=f"{target}\n")
    popen, _ = install_popen_sequence(
        mocker,
        [(["ERROR: [download] Got error: 0 bytes read\n"], 1)],
    )
    config = make_config(
        mocker, job_retries=0, job_retry_sleep_seconds=0
    )
    downloader = YTDLPDownloader(config=config)
    job = make_audio_job(output_dir=str(tmp_path))
    with pytest.raises(_RetryableDownloadError):
        downloader.download(job, reporter)
    assert not target.exists()
    assert popen.call_count == 1


def test_download_429_retries(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/r/Track.mp3\n")
    popen, _ = install_popen_sequence(
        mocker,
        [
            (["ERROR: HTTP Error 429: Too Many Requests\n"], 1),
            (["[download] 100.0%\n"], 0),
        ],
    )
    config = make_config(
        mocker, job_retries=2, job_retry_sleep_seconds=0
    )
    downloader = YTDLPDownloader(config=config)
    job = make_audio_job(output_dir=str(tmp_path))
    result = downloader.download(job, reporter)
    assert result == "/r/Track.mp3"
    assert popen.call_count == 2


def test_download_socket_timeout_retries(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/t/Track.mp3\n")
    popen, _ = install_popen_sequence(
        mocker,
        [
            (["ERROR: Read timed out\n"], 1),
            (["[download] 100.0%\n"], 0),
        ],
    )
    config = make_config(
        mocker, job_retries=2, job_retry_sleep_seconds=0
    )
    downloader = YTDLPDownloader(config=config)
    job = make_audio_job(output_dir=str(tmp_path))
    result = downloader.download(job, reporter)
    assert result == "/t/Track.mp3"
    assert popen.call_count == 2


def test_classify_error_bot_detection():
    downloader = YTDLPDownloader()
    stderr = "error: sign in to confirm you're not a bot."
    exc = downloader._classify_error(stderr, "last", 1, "https://x")
    assert isinstance(exc, _BotDetectionError)
    assert not isinstance(exc, _RetryableDownloadError)
    assert exc.category == FailureCategory.BOT


def test_classify_error_format_unavailable():
    downloader = YTDLPDownloader()
    stderr = "error: requested format is not available"
    exc = downloader._classify_error(stderr, "last", 1, "https://x")
    assert isinstance(exc, _FormatUnavailableError)
    assert exc.category == FailureCategory.FORMAT_UNAVAILABLE


def test_classify_error_no_data_blocks_is_network():
    downloader = YTDLPDownloader()
    stderr = "error: did not get any data blocks"
    exc = downloader._classify_error(
        stderr, "ERROR: Did not get any data blocks", 1, "https://x"
    )
    assert isinstance(exc, _RetryableDownloadError)
    assert exc.category == FailureCategory.NETWORK


def test_classify_error_only_images_is_format_unavailable():
    downloader = YTDLPDownloader()
    stderr = "warning: only images are available for download"
    exc = downloader._classify_error(stderr, "last", 1, "https://x")
    assert exc.category == FailureCategory.FORMAT_UNAVAILABLE


def test_classify_error_js_challenge_is_js_runtime():
    downloader = YTDLPDownloader()
    stderr = "warning: n challenge solving failed: some formats may be missing"
    exc = downloader._classify_error(stderr, "last", 1, "https://x")
    assert isinstance(exc, _JSChallengeError)
    assert exc.category == FailureCategory.JS_RUNTIME


def test_last_error_line_prefers_error_over_print_notice():
    from downloader.ytdlp_downloader import _last_error_line

    lines = [
        "ERROR: Did not get any data blocks",
        "[info] Writing '%(title)s' to: C:\\tmp\\x.title.txt",
    ]
    assert _last_error_line(lines) == "ERROR: Did not get any data blocks"
    assert _last_error_line([]) == ""


def test_common_args_keeps_ytdlp_warnings(mocker):
    config = make_config(mocker)
    downloader = YTDLPDownloader(config=config)
    mocker.patch.object(downloader, "_node_available", return_value=False)
    args = downloader._common_args(make_audio_job())
    assert "--no-warnings" not in args


def test_classify_error_conversion():
    downloader = YTDLPDownloader()
    stderr = "error: postprocessing: audio conversion failed"
    exc = downloader._classify_error(stderr, "last", 1, "https://x")
    assert isinstance(exc, _ConversionError)
    assert exc.category == FailureCategory.CONVERSION


def test_classify_error_timeout_category():
    downloader = YTDLPDownloader()
    stderr = "error: read timed out"
    exc = downloader._classify_error(stderr, "last", 1, "https://x")
    assert isinstance(exc, _RetryableDownloadError)
    assert exc.category == FailureCategory.TIMEOUT


def test_classify_error_geo_blocked_is_typed():
    downloader = YTDLPDownloader()
    error_line = (
        "ERROR: [youtube] Gqrfluh2LUM: The uploader has not made "
        "this video available in your country"
    )
    stderr = (
        error_line.lower()
        + "\nthis video is available in andorra, united arab emirates.\n"
        "you might want to use a vpn or a proxy server (with --proxy) "
        "to workaround."
    )
    exc = downloader._classify_error(
        stderr, error_line, 1, "https://x"
    )
    assert isinstance(exc, _GeoBlockedError)
    assert exc.category is FailureCategory.GEO_BLOCKED
    assert not isinstance(exc, _RetryableDownloadError)


def test_classify_error_geo_blocked_ignores_country_list():
    downloader = YTDLPDownloader()
    countries = ", ".join(
        f"country {index}" for index in range(1, 300)
    )
    stderr = (
        "error: [youtube] abc: the uploader has not made this video "
        "available in your country\n"
        f"this video is available in {countries}.\n"
        "you might want to use a vpn or a proxy server (with --proxy) "
        "to workaround."
    )
    exc = downloader._classify_error(stderr, "last", 1, "https://x")
    assert isinstance(exc, _GeoBlockedError)


def test_classify_error_connection_reset_is_network():
    downloader = YTDLPDownloader()
    last_line = (
        "WARNING: [youtube] 7sHapo_Ls-A: Download of e03ac44d-tv "
        "failed: ('Connection aborted.', ConnectionResetError(10054, "
        "'\\ufffd\\ufffd\\ufffd \\ufffd\\ufffd\\ufffd', None, 10054, None))"
    )
    exc = downloader._classify_error(
        last_line.lower(), last_line, 1, "https://x"
    )
    assert isinstance(exc, _RetryableDownloadError)
    assert exc.category is FailureCategory.NETWORK
    assert downloader._sleep_escalated is False


def test_download_bot_detection_no_retry(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker)
    popen, _ = install_popen_sequence(
        mocker,
        [(["ERROR: Sign in to confirm you're not a bot.\n"], 1)],
    )
    config = make_config(
        mocker, job_retries=2, job_retry_sleep_seconds=0
    )
    downloader = YTDLPDownloader(config=config)
    job = make_audio_job(output_dir=str(tmp_path))
    with pytest.raises(_BotDetectionError):
        downloader.download(job, reporter)
    assert popen.call_count == 1


def test_download_video_unavailable_no_retry(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/x.mp3\n")
    popen, _ = install_popen_sequence(
        mocker, [(["ERROR: Video unavailable\n"], 1)]
    )
    config = make_config(
        mocker, job_retries=2, job_retry_sleep_seconds=0
    )
    downloader = YTDLPDownloader(config=config)
    job = make_audio_job(output_dir=str(tmp_path))
    with pytest.raises(RuntimeError, match="returncode 1"):
        downloader.download(job, reporter)
    assert popen.call_count == 1


def test_download_cancelled_during_sleep(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/x.mp3\n")
    popen, _ = install_popen_sequence(
        mocker, [(["ERROR: HTTP Error 403: Forbidden\n"], 1)]
    )
    config = make_config(
        mocker, job_retries=2, job_retry_sleep_seconds=1
    )
    downloader = YTDLPDownloader(config=config)

    def fake_sleep(_seconds):
        downloader._stop_event.set()

    mocker.patch(
        "downloader.ytdlp_downloader.time.sleep", side_effect=fake_sleep
    )
    job = make_audio_job(output_dir=str(tmp_path))
    with pytest.raises(_CancelledError, match="Download cancelled"):
        downloader.download(job, reporter)
    assert popen.call_count == 1


def test_download_cancelled_before_retry(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/x.mp3\n")
    config = make_config(
        mocker, job_retries=2, job_retry_sleep_seconds=0
    )
    downloader = YTDLPDownloader(config=config)
    proc = mocker.Mock()
    proc.stdout = iter(["ERROR: HTTP Error 403: Forbidden\n"])
    proc.returncode = 1

    def _wait():
        downloader._stop_event.set()
        return 1

    proc.wait.side_effect = _wait
    popen = mocker.patch(
        "downloader.ytdlp_downloader.subprocess.Popen",
        return_value=proc,
    )
    job = make_audio_job(output_dir=str(tmp_path))
    with pytest.raises(_CancelledError, match="Download cancelled"):
        downloader.download(job, reporter)
    assert popen.call_count == 1


def test_retry_attempts_from_config(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/x.mp3\n")
    popen, _ = install_popen_sequence(
        mocker, [(["ERROR: HTTP Error 403: Forbidden\n"], 1)]
    )
    config = make_config(
        mocker, job_retries=0, job_retry_sleep_seconds=0
    )
    downloader = YTDLPDownloader(config=config)
    job = make_audio_job(output_dir=str(tmp_path))
    with pytest.raises(RuntimeError, match="403"):
        downloader.download(job, reporter)
    assert popen.call_count == 1


def test_retry_sleep_from_config(mocker, tmp_path):
    import time as _time

    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/s/Track.mp3\n")
    popen, _ = install_popen_sequence(
        mocker,
        [
            (["ERROR: HTTP Error 403: Forbidden\n"], 1),
            (["[download] 100.0%\n"], 0),
        ],
    )
    config = make_config(
        mocker, job_retries=1, job_retry_sleep_seconds=0
    )
    downloader = YTDLPDownloader(config=config)
    job = make_audio_job(output_dir=str(tmp_path))
    start = _time.monotonic()
    result = downloader.download(job, reporter)
    elapsed = _time.monotonic() - start
    assert result == "/s/Track.mp3"
    assert elapsed < 2.0
    assert popen.call_count == 2


def test_retry_sleep_seconds_reads_config(mocker):
    config = make_config(mocker, job_retry_sleep_seconds=7)
    downloader = YTDLPDownloader(config=config)
    assert downloader._retry_sleep_seconds() == 7


def test_retry_sleep_seconds_clamped(mocker):
    config = make_config(mocker, job_retry_sleep_seconds=999)
    downloader = YTDLPDownloader(config=config)
    assert downloader._retry_sleep_seconds() == 60


def test_ytdlp_retry_sleep_seconds_in_args(mocker):
    config = make_config(mocker, ytdlp_retry_sleep_seconds=9)
    downloader = YTDLPDownloader(config=config)
    args = downloader._common_args(make_audio_job())
    assert args[args.index("--retry-sleep") + 1] == "9"


def test_retry_attempts_clamped(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/x.mp3\n")
    failure = (["ERROR: HTTP Error 403: Forbidden\n"], 1)
    popen, _ = install_popen_sequence(mocker, [failure] * 6)
    config = make_config(
        mocker, job_retries=10, job_retry_sleep_seconds=0
    )
    downloader = YTDLPDownloader(config=config)
    job = make_audio_job(output_dir=str(tmp_path))
    with pytest.raises(RuntimeError, match="403"):
        downloader.download(job, reporter)
    assert popen.call_count == 6


def test_download_missing_final_path(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="")
    patch_popen(mocker, [], returncode=0)
    downloader = YTDLPDownloader()
    job = make_audio_job(output_dir=str(tmp_path))
    with pytest.raises(
        RuntimeError, match="did not output final file path"
    ):
        downloader.download(job, reporter)


def test_download_stall_raises(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/x.mp3\n")
    patch_popen(mocker, [], returncode=0)

    class _InstantWatchdog:
        def __init__(self, proc, on_stall, stall_seconds, **kwargs):
            self._on_stall = on_stall

        def start(self):
            self._on_stall()

        def touch(self, line):
            return None

        def stop(self):
            return None

    mocker.patch(
        "downloader.ytdlp_downloader._StallWatchdog",
        _InstantWatchdog,
    )
    downloader = YTDLPDownloader()
    job = make_audio_job(output_dir=str(tmp_path))
    with pytest.raises(RuntimeError, match="stalled"):
        downloader.download(job, reporter)


def test_download_uses_configured_stall(mocker, tmp_path):
    watchdog = mocker.patch(
        "downloader.ytdlp_downloader._StallWatchdog"
    )
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/x.mp3\n")
    patch_popen(mocker, [], returncode=0)
    config = make_config(mocker, download_stall_timeout=42)
    downloader = YTDLPDownloader(config=config)
    job = make_audio_job(output_dir=str(tmp_path))
    downloader.download(job, reporter)
    assert watchdog.call_args.args[2] == 42.0


def test_stall_timeout_disabled_creates_no_watchdog(mocker, tmp_path):
    watchdog = mocker.patch(
        "downloader.ytdlp_downloader._StallWatchdog"
    )
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/x.mp3\n")
    patch_popen(mocker, [], returncode=0)
    config = make_config(mocker, download_stall_timeout=0)
    downloader = YTDLPDownloader(config=config)
    job = make_audio_job(output_dir=str(tmp_path))
    downloader.download(job, reporter)
    watchdog.assert_not_called()


@pytest.mark.parametrize("value", ["garbage", -1])
def test_stall_timeout_seconds_invalid(mocker, value):
    config = make_config(mocker, download_stall_timeout=value)
    downloader = YTDLPDownloader(config=config)
    with pytest.raises(ValueError):
        downloader._stall_timeout_seconds()


def test_stall_timeout_seconds_default():
    downloader = YTDLPDownloader()
    assert downloader._stall_timeout_seconds() == 120


def test_on_timeout_sets_event_and_kills(mocker):
    event = threading.Event()
    proc = mocker.Mock()
    downloader = YTDLPDownloader()
    terminate = mocker.patch.object(YTDLPDownloader, "_terminate_proc")
    downloader._on_timeout(proc, event)
    assert event.is_set()
    # Timeout must use the same tree-kill path as stop() (P1).
    terminate.assert_called_once_with(proc)


def test_stall_watchdog_stalls_after_silence(mocker):
    watch = _StallWatchdog(mocker.Mock(), lambda: None, 0.01)
    watch.touch("[download]  1.0%")
    assert watch.stalled() is False
    time.sleep(0.03)
    assert watch.stalled() is True


def test_stall_watchdog_touch_resets_window(mocker):
    watch = _StallWatchdog(mocker.Mock(), lambda: None, 0.05)
    time.sleep(0.03)
    watch.touch("[download]  12.5%")
    assert watch.stalled() is False


def test_stall_watchdog_startup_window(mocker):
    watch = _StallWatchdog(
        mocker.Mock(), lambda: None, 0.01, startup_seconds=5.0
    )
    time.sleep(0.03)
    assert watch.stalled() is False


def test_stall_watchdog_postprocess_window(mocker):
    watch = _StallWatchdog(
        mocker.Mock(), lambda: None, 0.01, postprocess_seconds=5.0
    )
    watch.touch("[download]  50.0%")
    watch.touch("[Merger] Merging formats")
    time.sleep(0.03)
    assert watch.stalled() is False


# -------------------------------------------------------------- stop event
def test_is_stopped_reflects_stop_event():
    downloader = YTDLPDownloader()
    assert downloader.is_stopped() is False
    downloader.stop()
    assert downloader.is_stopped() is True


def test_stop_terminates_active_proc(mocker):
    downloader = YTDLPDownloader()
    proc = mocker.Mock()
    proc.poll.return_value = None
    downloader._active_procs = {proc}
    terminate = mocker.patch.object(
        YTDLPDownloader, "_terminate_proc"
    )

    downloader.stop()

    terminate.assert_called_once_with(proc)


def test_stop_without_active_proc_does_not_terminate(mocker):
    downloader = YTDLPDownloader()
    terminate = mocker.patch.object(
        YTDLPDownloader, "_terminate_proc"
    )

    downloader.stop()

    terminate.assert_not_called()


def test_stop_skips_process_that_already_exited(mocker):
    downloader = YTDLPDownloader()
    proc = mocker.Mock()
    proc.poll.return_value = 0
    downloader._active_procs = {proc}
    terminate = mocker.patch.object(
        YTDLPDownloader, "_terminate_proc"
    )

    downloader.stop()

    terminate.assert_not_called()


def test_stop_terminates_all_active_procs(mocker):
    downloader = YTDLPDownloader()
    proc_a = mocker.Mock()
    proc_a.poll.return_value = None
    proc_b = mocker.Mock()
    proc_b.poll.return_value = None
    downloader._active_procs = {proc_a, proc_b}
    terminate = mocker.patch.object(
        YTDLPDownloader, "_terminate_proc"
    )

    downloader.stop()

    assert terminate.call_count == 2
    assert {c.args[0] for c in terminate.call_args_list} == {
        proc_a, proc_b
    }


def test_stop_sets_stopping_flag():
    downloader = YTDLPDownloader()
    assert downloader._stopping is False
    downloader.stop()
    assert downloader._stopping is True


def test_download_once_terminates_if_stopping_after_popen(
    mocker, tmp_path
):
    downloader = YTDLPDownloader()
    reporter = make_reporter(mocker)
    patch_tmp(mocker)
    popen, proc = patch_popen(mocker, [], returncode=0)
    terminate = mocker.patch.object(
        downloader, "_terminate_proc"
    )

    def _stop_after_popen(*args, **kwargs):
        downloader._stopping = True
        downloader._stop_event.set()
        return proc

    popen.side_effect = _stop_after_popen
    job = make_audio_job(output_dir=str(tmp_path))

    with pytest.raises(_CancelledError, match="Download cancelled"):
        downloader._download_once(job, reporter, "tid")

    terminate.assert_called_once_with(proc)


def test_download_once_cancelled_even_if_terminate_fails(
    mocker, tmp_path
):
    downloader = YTDLPDownloader()
    reporter = make_reporter(mocker)
    patch_tmp(mocker)
    patch_popen(mocker, [], returncode=0)
    mocker.patch.object(
        downloader,
        "_terminate_proc",
        side_effect=TypeError("terminate boom"),
    )
    downloader._stopping = True
    job = make_audio_job(output_dir=str(tmp_path))

    with pytest.raises(_CancelledError, match="Download cancelled"):
        downloader._download_once(job, reporter, "tid")

    assert downloader._active_procs == set()


def test_terminate_proc_windows_uses_taskkill(mocker):
    mocker.patch("downloader.ytdlp_downloader.os.name", "nt")
    run = mocker.patch(
        "downloader.ytdlp_downloader.subprocess.run"
    )
    proc = mocker.Mock()
    proc.pid = 1234

    YTDLPDownloader._terminate_proc(proc)

    args = run.call_args.args[0]
    assert args[:4] == ["taskkill", "/F", "/T", "/PID"]
    assert args[4] == "1234"


def test_terminate_proc_unix_terminates_then_kills(mocker):
    mocker.patch("downloader.ytdlp_downloader.os.name", "posix")
    proc = mocker.Mock()
    proc.wait.side_effect = subprocess.TimeoutExpired(
        cmd="yt-dlp", timeout=3
    )

    YTDLPDownloader._terminate_proc(proc)

    proc.terminate.assert_called_once_with()
    proc.kill.assert_called_once_with()


def test_download_raises_cancelled_after_wait_when_stopped(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/x.mp3\n")
    patch_popen(mocker, [], returncode=0)
    downloader = YTDLPDownloader()
    mocker.patch.object(downloader, "_terminate_proc")
    downloader._stop_event.set()
    job = make_audio_job(output_dir=str(tmp_path))

    with pytest.raises(_CancelledError, match="Download cancelled"):
        downloader._download_once(job, reporter, "tid")

    assert downloader._active_procs == set()




@pytest.mark.parametrize(
    "mn,mx,expected",
    [
        (-5, 3, (0.0, 3.0)),
        (5, 2, (5.0, 5.0)),
    ],
)
def test_sleep_bounds_clamp(mocker, mn, mx, expected):
    config = make_config(
        mocker, min_sleep_interval=mn, max_sleep_interval=mx
    )
    downloader = YTDLPDownloader(config=config)
    assert downloader._sleep_bounds() == expected


def test_sleep_bounds_garbage_falls_back(mocker):
    config = make_config(
        mocker, min_sleep_interval="garbage", max_sleep_interval=5
    )
    downloader = YTDLPDownloader(config=config)
    assert downloader._sleep_bounds() == (1.0, 5.0)


# ------------------------------------------------- title mismatch
def test_title_mismatch_detects_different_titles():
    downloader = YTDLPDownloader()
    assert downloader._title_mismatch(
        "HEAVENLY JUMPSTYLE (Ultra Slowed)",
        "HEAVENLY JUMPSTYLE | CHEL x KOKUSHIBO | TIKTOK EDIT",
    ) is True


def test_title_mismatch_ignores_decorations_and_missing():
    downloader = YTDLPDownloader()
    assert downloader._title_mismatch(
        "Song", "Song (Official Video)"
    ) is False
    assert downloader._title_mismatch("Song", "") is False
    assert downloader._title_mismatch("Song", None) is False
    assert downloader._title_mismatch("Song", "song") is False


def test_title_mismatch_logs_to_file_not_panel(
    mocker, tmp_path, caplog
):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/path/to/Track.mp3\n")
    patch_popen(
        mocker,
        ["[download] 50.0%\n", "[download] 100.0%\n"],
        returncode=0,
    )
    downloader = YTDLPDownloader(bin_dir=str(tmp_path / "bin"))
    real_read = YTDLPDownloader._read_first_line

    def read_first_line(path):
        if path.endswith(".title.txt"):
            return "Downloaded Title"
        return real_read(path)

    mocker.patch.object(
        YTDLPDownloader,
        "_read_first_line",
        side_effect=read_first_line,
    )
    job = make_audio_job(
        title="Resolved Title", output_dir=str(tmp_path)
    )
    with caplog.at_level(
        "WARNING", logger="downloader.ytdlp_downloader"
    ):
        result = downloader.download(job, reporter)
    assert result == "/path/to/Track.mp3"
    reporter.log.assert_not_called()
    assert any(
        "title mismatch" in record.getMessage().lower()
        for record in caplog.records
    )


# ------------------------------------------------------------ date rename
def test_date_prefix_renames_placeholder(mocker, tmp_path):
    config = make_config(mocker, video_date_prefix_standalone=True)
    downloader = YTDLPDownloader(config=config)
    file_path = tmp_path / "0000.00.00 - Title.mp3"
    file_path.write_text("x")
    upload = tmp_path / "up.txt"
    write_file(upload, "20210810\n")
    release = tmp_path / "rel.txt"
    write_file(release, "")
    year = tmp_path / "yr.txt"
    write_file(year, "")
    result = downloader._maybe_apply_date_prefix(
        str(file_path), str(upload), str(release), str(year)
    )
    assert result == str(tmp_path / "2021.08.10 - Title.mp3")
    assert (tmp_path / "2021.08.10 - Title.mp3").exists()
    assert not file_path.exists()


def test_date_prefix_skips_real_date(mocker, tmp_path):
    config = make_config(mocker, video_date_prefix_standalone=True)
    downloader = YTDLPDownloader(config=config)
    file_path = tmp_path / "2021.08.10 - Title.mp3"
    file_path.write_text("x")
    result = downloader._maybe_apply_date_prefix(
        str(file_path), "a", "b", "c"
    )
    assert result == str(file_path)


def test_date_prefix_year_only_not_renamed(mocker, tmp_path):
    config = make_config(mocker, video_date_prefix_standalone=True)
    downloader = YTDLPDownloader(config=config)
    file_path = tmp_path / "0000.00.00 - Title.mp3"
    file_path.write_text("x")
    upload = tmp_path / "up.txt"
    write_file(upload, "")
    release = tmp_path / "rel.txt"
    write_file(release, "")
    year = tmp_path / "yr.txt"
    write_file(year, "2021")
    result = downloader._maybe_apply_date_prefix(
        str(file_path), str(upload), str(release), str(year)
    )
    assert result == str(file_path)


def test_date_prefix_disabled(mocker, tmp_path):
    config = make_config(mocker, video_date_prefix_standalone=False)
    downloader = YTDLPDownloader(config=config)
    file_path = tmp_path / "0000.00.00 - Title.mp3"
    file_path.write_text("x")
    result = downloader._maybe_apply_date_prefix(
        str(file_path), "a", "b", "c"
    )
    assert result == str(file_path)


def test_date_prefix_playlist_key_renames_placeholder(mocker, tmp_path):
    config = make_config(
        mocker,
        video_date_prefix_standalone=False,
        video_date_prefix_playlist=True,
    )
    downloader = YTDLPDownloader(config=config)
    file_path = tmp_path / "0000.00.00 - Title.mkv"
    file_path.write_text("x")
    upload = tmp_path / "up.txt"
    write_file(upload, "20210810\n")
    release = tmp_path / "rel.txt"
    write_file(release, "")
    year = tmp_path / "yr.txt"
    write_file(year, "")
    result = downloader._maybe_apply_date_prefix(
        str(file_path), str(upload), str(release), str(year),
        is_playlist=True,
    )
    assert result == str(tmp_path / "2021.08.10 - Title.mkv")


def test_date_prefix_playlist_key_off_skips(mocker, tmp_path):
    config = make_config(
        mocker,
        video_date_prefix_standalone=True,
        video_date_prefix_playlist=False,
    )
    downloader = YTDLPDownloader(config=config)
    file_path = tmp_path / "0000.00.00 - Title.mkv"
    file_path.write_text("x")
    result = downloader._maybe_apply_date_prefix(
        str(file_path), "a", "b", "c", is_playlist=True
    )
    assert result == str(file_path)


def test_date_prefix_skips_na_uses_release(mocker, tmp_path):
    config = make_config(mocker, video_date_prefix_standalone=True)
    downloader = YTDLPDownloader(config=config)
    file_path = tmp_path / "0000.00.00 - Title.mp3"
    file_path.write_text("x")
    upload = tmp_path / "up.txt"
    write_file(upload, "NA\n")
    release = tmp_path / "rel.txt"
    write_file(release, "20210809\n")
    year = tmp_path / "yr.txt"
    write_file(year, "")
    result = downloader._maybe_apply_date_prefix(
        str(file_path), str(upload), str(release), str(year)
    )
    assert result == str(tmp_path / "2021.08.09 - Title.mp3")


def test_first_valid_date_dashed(mocker, tmp_path):
    path = tmp_path / "d.txt"
    write_file(path, "2021-08-10\n")
    assert (
        YTDLPDownloader._first_valid_date(str(path)) == "2021.08.10"
    )


def test_first_valid_date_garbage(mocker, tmp_path):
    path = tmp_path / "g.txt"
    write_file(path, "garbage\n")
    assert YTDLPDownloader._first_valid_date(str(path)) is None


def test_first_valid_date_priority(mocker, tmp_path):
    first = tmp_path / "a.txt"
    write_file(first, "20210810\n")
    second = tmp_path / "b.txt"
    write_file(second, "2021-08-09\n")
    assert (
        YTDLPDownloader._first_valid_date(str(first), str(second))
        == "2021.08.10"
    )


# ---------------------------------------------------------------- utilities
def test_read_first_line_missing(tmp_path):
    assert (
        YTDLPDownloader._read_first_line(str(tmp_path / "none.txt"))
        is None
    )


def test_read_first_line_skips_blank(tmp_path):
    path = tmp_path / "f.txt"
    write_file(path, "\n\nhello\n")
    assert YTDLPDownloader._read_first_line(str(path)) == "hello"


def test_read_first_line_skips_na(tmp_path):
    path = tmp_path / "f.txt"
    write_file(path, "NA\n")
    assert YTDLPDownloader._read_first_line(str(path)) is None


# ------------------------------------------------ download concurrency
def test_audio_sleep_profile_is_short(mocker):
    downloader = YTDLPDownloader(config=make_config(mocker))
    args = downloader._common_args(make_audio_job())
    assert args[args.index("--sleep-requests") + 1] == "0.5"
    assert args[args.index("--sleep-interval") + 1] == "1"
    assert args[args.index("--max-sleep-interval") + 1] == "2"


def test_video_keeps_configured_sleep(mocker):
    downloader = YTDLPDownloader(
        config=make_config(
            mocker,
            sleep_requests=0.5,
            min_sleep_interval=1,
            max_sleep_interval=5,
        )
    )
    args = downloader._common_args(make_video_job())
    assert args[args.index("--sleep-requests") + 1] == "0.5"
    assert args[args.index("--max-sleep-interval") + 1] == "5"


def test_403_escalates_audio_sleep_profile(mocker):
    downloader = YTDLPDownloader(
        config=make_config(
            mocker,
            sleep_requests=0.5,
            min_sleep_interval=1,
            max_sleep_interval=5,
        )
    )
    downloader._classify_error(
        "error: http error 403 forbidden", "403", 1, "u"
    )
    args = downloader._common_args(make_audio_job())
    assert args[args.index("--sleep-requests") + 1] == "0.5"
    assert args[args.index("--max-sleep-interval") + 1] == "5"


def test_max_concurrent_downloads_default(mocker):
    config = make_config(mocker)
    downloader = YTDLPDownloader(config=config)
    assert downloader._max_concurrent_downloads() == 12


@pytest.mark.parametrize(
    "value,expected",
    [(16, 16), (0, 1), (-3, 1), ("garbage", 12), (100, 16)],
)
def test_max_concurrent_downloads_clamped(mocker, value, expected):
    config = make_config(mocker, max_concurrent_downloads=value)
    downloader = YTDLPDownloader(config=config)
    assert downloader._max_concurrent_downloads() == expected


def test_gate_limits_concurrent_popen(mocker):
    import time

    downloader = YTDLPDownloader(
        config=make_config(mocker, max_concurrent_downloads=1)
    )
    peak = [0]
    current = [0]
    lock = threading.Lock()

    def worker():
        with downloader._gate.slot(threading.Event()):
            with lock:
                current[0] += 1
                peak[0] = max(peak[0], current[0])
            time.sleep(0.05)
            with lock:
                current[0] -= 1

    threads = [threading.Thread(target=worker) for _ in range(2)]
    start = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert peak[0] == 1
    assert time.monotonic() - start >= 0.09






# ---------------------------------------------- download_group_resilient
def test_download_group_resilient_success(mocker):
    config = make_config(mocker, max_concurrent_downloads=1)
    downloader = YTDLPDownloader(
        config=config, sleep_fn=lambda seconds: None
    )
    reporter = make_reporter(mocker)
    mocker.patch.object(
        downloader, "download",
        side_effect=lambda job, rep: f"/{job.url}",
    )
    jobs = [make_audio_job(url=f"u{i}") for i in range(3)]
    on_complete = mocker.Mock()

    paths, failures = downloader.download_group_resilient(
        make_group(jobs), reporter, on_job_complete=on_complete
    )

    assert paths == ["/u0", "/u1", "/u2"]
    assert failures == []
    assert on_complete.call_count == 3


def test_download_group_resilient_collects_failures(mocker):
    config = make_config(mocker, max_concurrent_downloads=1)
    downloader = YTDLPDownloader(
        config=config, sleep_fn=lambda seconds: None
    )
    reporter = make_reporter(mocker)

    def fake_download(job, rep):
        if job.url == "u1":
            raise RuntimeError("boom")
        return f"/{job.url}"

    mocker.patch.object(
        downloader, "download", side_effect=fake_download
    )
    jobs = [make_audio_job(url=f"u{i}") for i in range(3)]
    on_failed = mocker.Mock()

    paths, failures = downloader.download_group_resilient(
        make_group(jobs), reporter, on_job_failed=on_failed
    )

    assert paths == ["/u0", "/u2"]
    assert len(failures) == 1
    assert failures[0][0].url == "u1"
    assert failures[0][1] == "boom"
    assert failures[0][2] == FailureCategory.UNKNOWN
    on_failed.assert_called_once()
    assert on_failed.call_args.args[2] == FailureCategory.UNKNOWN


def test_download_group_resilient_parallel(mocker):
    config = make_config(mocker, max_concurrent_downloads=2)
    downloader = YTDLPDownloader(
        config=config, sleep_fn=lambda seconds: None
    )
    reporter = make_reporter(mocker)

    def fake_download(job, rep):
        if job.url == "u2":
            raise RuntimeError("boom")
        return f"/{job.url}"

    mocker.patch.object(
        downloader, "download", side_effect=fake_download
    )
    jobs = [make_audio_job(url=f"u{i}") for i in range(4)]

    paths, failures = downloader.download_group_resilient(
        make_group(jobs), reporter
    )

    assert len(paths) + len(failures) == 4
    assert paths == ["/u0", "/u1", "/u3"]
    assert [job.url for job, _, _c in failures] == ["u2"]


def test_download_group_resilient_cancel_propagates(mocker):
    config = make_config(mocker, max_concurrent_downloads=1)
    downloader = YTDLPDownloader(
        config=config, sleep_fn=lambda seconds: None
    )
    reporter = make_reporter(mocker)

    def fake_download(job, rep):
        if job.url == "u0":
            downloader._stop_event.set()
        return f"/{job.url}"

    mocker.patch.object(
        downloader, "download", side_effect=fake_download
    )
    jobs = [make_audio_job(url=f"u{i}") for i in range(2)]

    with pytest.raises(_CancelledError, match="Download cancelled"):
        downloader.download_group_resilient(
            make_group(jobs), reporter
        )


def test_download_group_resilient_on_complete_exception_becomes_postprocess_failure(mocker):
    config = make_config(mocker, max_concurrent_downloads=1)
    downloader = YTDLPDownloader(
        config=config, sleep_fn=lambda seconds: None
    )
    reporter = make_reporter(mocker)
    mocker.patch.object(
        downloader, "download",
        side_effect=lambda job, rep: f"/{job.url}",
    )
    jobs = [make_audio_job(url=f"u{i}") for i in range(2)]
    on_complete = mocker.Mock(side_effect=RuntimeError("cb boom"))
    on_failed = mocker.Mock()

    paths, failures = downloader.download_group_resilient(
        make_group(jobs), reporter,
        on_job_complete=on_complete,
        on_job_failed=on_failed,
    )

    assert paths == []
    assert len(failures) == 2
    assert on_complete.call_count == 2
    assert on_failed.call_count == 2
    for _job, msg, cat in failures:
        assert msg.startswith("postprocess:")
        assert "cb boom" in msg
        assert cat == FailureCategory.POSTPROCESS


def test_download_group_resilient_empty_group(mocker):
    downloader = YTDLPDownloader(
        config=make_config(mocker, max_concurrent_downloads=1)
    )
    reporter = make_reporter(mocker)

    assert downloader.download_group_resilient(
        make_group([]), reporter
    ) == ([], [])


def test_download_group_resilient_cancelled_error_not_collected(mocker):
    config = make_config(mocker, max_concurrent_downloads=1)
    downloader = YTDLPDownloader(
        config=config, sleep_fn=lambda seconds: None
    )
    reporter = make_reporter(mocker)
    on_failed = mocker.Mock()

    def fake_download(job, rep):
        raise _CancelledError("Download cancelled")

    mocker.patch.object(
        downloader, "download", side_effect=fake_download
    )
    jobs = [make_audio_job(url="u0")]

    with pytest.raises(_CancelledError, match="Download cancelled"):
        downloader.download_group_resilient(
            make_group(jobs), reporter, on_job_failed=on_failed
        )
    on_failed.assert_not_called()


def test_download_group_resilient_sleep_per_max_downloads(mocker):
    config = make_config(mocker, max_concurrent_downloads=2)
    sleep = mocker.Mock()
    downloader = YTDLPDownloader(config=config, sleep_fn=sleep)
    reporter = make_reporter(mocker)
    mocker.patch.object(
        downloader, "download",
        side_effect=lambda job, rep: f"/{job.url}",
    )
    jobs = [make_audio_job(url=f"u{i}") for i in range(5)]

    paths, failures = downloader.download_group_resilient(
        make_group(jobs), reporter
    )

    assert paths == [f"/u{i}" for i in range(5)]
    assert failures == []
    assert sleep.call_count == 2


def test_stop_shuts_down_download_pool(mocker):
    downloader = YTDLPDownloader()
    pool = mocker.patch.object(downloader, "_download_pool")

    downloader.stop()

    pool.shutdown.assert_called_once_with(
        wait=False, cancel_futures=True
    )


def test_cancelled_error_is_typed(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/x.mp3\n")
    patch_popen(mocker, [], returncode=0)
    downloader = YTDLPDownloader()
    mocker.patch.object(downloader, "_terminate_proc")
    downloader._stop_event.set()
    job = make_audio_job(output_dir=str(tmp_path))

    with pytest.raises(_CancelledError, match="Download cancelled"):
        downloader._download_once(job, reporter, "tid")

    assert downloader._active_procs == set()


def test_runtime_error_with_cancel_text_not_classified_as_cancel(mocker):
    config = make_config(mocker, max_concurrent_downloads=1)
    downloader = YTDLPDownloader(
        config=config, sleep_fn=lambda seconds: None
    )
    reporter = make_reporter(mocker)
    on_failed = mocker.Mock()

    def fake_download(job, rep):
        raise RuntimeError("upstream says cancelled for other reason")

    mocker.patch.object(
        downloader, "download", side_effect=fake_download
    )
    jobs = [make_audio_job(url="u0")]

    paths, failures = downloader.download_group_resilient(
        make_group(jobs), reporter, on_job_failed=on_failed
    )

    assert paths == []
    assert len(failures) == 1
    assert failures[0][0].url == "u0"
    on_failed.assert_called_once()


def test_download_retry_resets_start_task(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker, files_content="/retry/Track.mp3\n")
    popen, _ = install_popen_sequence(
        mocker,
        [
            (["ERROR: HTTP Error 403: Forbidden\n"], 1),
            (["[download] 100.0%\n"], 0),
        ],
    )
    config = make_config(
        mocker, job_retries=2, job_retry_sleep_seconds=0
    )
    downloader = YTDLPDownloader(config=config)
    job = make_audio_job(output_dir=str(tmp_path))
    result = downloader.download(job, reporter)
    assert result == "/retry/Track.mp3"
    assert popen.call_count == 2
    assert reporter.start_task.call_count == 2


# ------------------------------------------------------------- task_id
def test_task_id_audio_mp3():
    job = make_audio_job(url="https://example.com/a")
    assert (
        YTDLPDownloader._task_id(job)
        == "https://example.com/a#audio#mp3"
    )


def test_task_id_audio_opus():
    job = make_audio_job(url="u", audio_format=AudioFormat.OPUS)
    assert YTDLPDownloader._task_id(job) == "u#audio#opus"


def test_task_id_video_bestp():
    job = make_video_job(url="v")
    assert YTDLPDownloader._task_id(job) == "v#video#BESTp"


def test_task_id_video_1080p():
    job = make_video_job(url="v", video_quality=VideoQuality.Q1080)
    assert YTDLPDownloader._task_id(job) == "v#video#1080p"


def test_task_id_same_url_different_quality_distinct():
    audio = make_audio_job(url="u")
    video = make_video_job(url="u")
    assert (
        YTDLPDownloader._task_id(audio)
        != YTDLPDownloader._task_id(video)
    )


def test_download_gate_pause_blocks_until_resume():
    gate = DownloadGate()
    gate.pause()
    assert gate.is_paused()
    done = threading.Event()

    def worker():
        gate.wait(threading.Event())
        done.set()

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert not done.wait(0.2)
        gate.resume()
        assert done.wait(1.0)
    finally:
        gate.resume()
        thread.join(1.0)


def test_download_gate_stop_unblocks_waiter():
    gate = DownloadGate()
    gate.pause()
    stop = threading.Event()
    errors = []

    def worker():
        try:
            gate.wait(stop)
        except _CancelledError:
            errors.append("cancelled")

    thread = threading.Thread(target=worker)
    thread.start()
    stop.set()
    thread.join(1.0)
    assert errors == ["cancelled"]


def test_downloader_pause_resume_delegates(mocker):
    downloader = YTDLPDownloader(config=make_config(mocker))
    assert downloader.is_paused() is False
    downloader.pause()
    assert downloader.is_paused() is True
    downloader.resume()
    assert downloader.is_paused() is False


def test_downloader_concurrency_is_live(mocker):
    config = make_config(mocker, max_concurrent_downloads=2)
    downloader = YTDLPDownloader(config=config)
    assert downloader.concurrency() == 2
    downloader.set_concurrency(5)
    assert downloader.concurrency() == 5


def test_refresh_pacing_reapplies_the_profile(mocker):
    config = make_config(mocker, max_concurrent_downloads=12)
    downloader = YTDLPDownloader(config=config)
    assert downloader.concurrency() == 12
    overrides = {
        "max_concurrent_downloads": 2,
        "max_downloads_per_hour": 300,
        "download_burst_minutes": 5,
    }
    config.get.side_effect = (
        lambda key, default=None: overrides.get(key, default)
    )
    downloader.refresh_pacing()
    assert downloader.concurrency() == 2
    assert downloader._pacing.capacity() == 25.0


def test_download_gate_limit_clamps():
    from infra.config import HARD_MAX_CONCURRENT_DOWNLOADS

    gate = DownloadGate(4)
    gate.set_limit(100)
    assert gate.limit() == HARD_MAX_CONCURRENT_DOWNLOADS
    gate.set_limit(0)
    assert gate.limit() == 1


def test_download_gate_raise_wakes_waiter():
    gate = DownloadGate(1)
    stop = threading.Event()
    gate.acquire(stop)
    done = threading.Event()

    def worker():
        gate.acquire(stop)
        done.set()
        gate.release()

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert not done.wait(0.2)
        gate.set_limit(2)
        assert done.wait(1.0)
    finally:
        gate.set_limit(2)
        gate.release()
        thread.join(1.0)


def test_download_gate_lowering_waits_for_in_flight():
    gate = DownloadGate(2)
    stop = threading.Event()
    gate.acquire(stop)
    gate.acquire(stop)
    gate.set_limit(1)
    done = threading.Event()

    def worker():
        gate.acquire(stop)
        done.set()
        gate.release()

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert not done.wait(0.2)
        gate.release()
        assert not done.wait(0.2)
        gate.release()
        assert done.wait(1.0)
    finally:
        gate.set_limit(2)
        gate.release()
        thread.join(1.0)


def test_download_gate_drain_blocks_new_work():
    gate = DownloadGate(2)
    gate.drain()
    assert gate.is_draining() is True
    with pytest.raises(_DrainedError):
        gate.wait(threading.Event())
    with pytest.raises(_DrainedError):
        gate.acquire(threading.Event())


def test_downloader_drain_delegates(mocker):
    downloader = YTDLPDownloader(
        config=make_config(mocker)
    )
    assert downloader.is_draining() is False
    downloader.drain()
    assert downloader.is_draining() is True


def test_run_job_safe_skips_drained_job(mocker):
    downloader = YTDLPDownloader(
        config=make_config(mocker)
    )
    mocker.patch.object(
        downloader,
        "download",
        side_effect=_DrainedError("drained"),
    )
    result = downloader._run_job_safe(
        make_audio_job(),
        make_reporter(mocker),
        None,
        None,
    )
    assert result == (False, None, None, None)


def test_download_group_resilient_skips_drained_jobs(mocker):
    downloader = YTDLPDownloader(
        config=make_config(
            mocker, max_concurrent_downloads=1
        )
    )
    mocker.patch.object(
        downloader,
        "download",
        side_effect=_DrainedError("drained"),
    )
    jobs = [
        make_audio_job(url=f"u{i}") for i in range(2)
    ]
    paths, failures = (
        downloader.download_group_resilient(
            make_group(jobs), make_reporter(mocker)
        )
    )
    assert paths == []
    assert failures == []


# ------------------------------------------------- rate-limit guard
RATE_LIMIT_STDERR = (
    "ERROR: [youtube] x: Video unavailable. This content isn't "
    "available, try again later. Your account has been rate-limited "
    "by YouTube for up to an hour."
)


def test_classify_error_rate_limit_is_typed():
    downloader = YTDLPDownloader()
    exc = downloader._classify_error(
        RATE_LIMIT_STDERR.lower(), RATE_LIMIT_STDERR, 1, "u"
    )
    assert isinstance(exc, RateLimitError)
    assert exc.category is FailureCategory.RATE_LIMIT
    assert downloader._sleep_escalated is True
    assert downloader.is_rate_limited() is True


def test_classify_error_rate_limit_beats_timeout():
    downloader = YTDLPDownloader()
    stderr = "error: read timed out\nrate-limited by youtube"
    exc = downloader._classify_error(stderr, stderr, 1, "u")
    assert isinstance(exc, RateLimitError)


def test_classify_error_rate_limit_phrase_pair():
    downloader = YTDLPDownloader()
    stderr = (
        "error: video unavailable. this content isn't available, "
        "try again later"
    )
    exc = downloader._classify_error(stderr, stderr, 1, "u")
    assert isinstance(exc, RateLimitError)


def test_rate_limit_cooldown_ladder_clamps():
    downloader = YTDLPDownloader()
    now = time.time()
    deadlines = [downloader._note_rate_limit() for _ in range(4)]
    assert deadlines[0] == pytest.approx(now + 1200, abs=5)
    assert deadlines[1] == pytest.approx(now + 2400, abs=5)
    assert deadlines[2] == pytest.approx(now + 3600, abs=5)
    assert deadlines[3] == pytest.approx(now + 3600, abs=5)


def test_download_gate_budget_blocks_after_burst():
    gate = DownloadGate(4)
    gate._pacing.set_budget(6)
    stop = threading.Event()
    gate.acquire(stop)
    done = threading.Event()

    def worker():
        try:
            gate.acquire(stop)
        except _CancelledError:
            return
        done.set()

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert not done.wait(0.3)
    finally:
        stop.set()
        gate.release()
        thread.join(1.0)


def test_download_gate_budget_zero_disables():
    gate = DownloadGate(2)
    gate._pacing.set_budget(0)
    stop = threading.Event()
    gate.acquire(stop)
    gate.acquire(stop)
    assert gate.in_use() == 2


def test_rate_limit_hit_blocks_with_budget_disabled(mocker):
    downloader = YTDLPDownloader(
        config=make_config(mocker, max_downloads_per_hour=0)
    )
    downloader._note_rate_limit()
    assert downloader.is_rate_limited() is True


def test_downloads_per_hour_default_and_override(mocker):
    assert YTDLPDownloader()._downloads_per_hour() == 1250
    config = make_config(mocker, max_downloads_per_hour=0)
    assert YTDLPDownloader(config=config)._downloads_per_hour() == 0


def test_successful_download_resets_rate_limit_ladder(mocker, tmp_path):
    patch_tmp(mocker, files_content="/x.mp3\n")
    patch_popen(mocker, [], returncode=0)
    downloader = YTDLPDownloader()
    downloader._rate_limit_hits = 2
    downloader.download(
        make_audio_job(output_dir=str(tmp_path)),
        make_reporter(mocker),
    )
    assert downloader._rate_limit_hits == 0


def test_pacing_state_survives_restart(mocker, tmp_path):
    path = tmp_path / "pacing_state.json"
    first = YTDLPDownloader(
        config=make_config(mocker, max_downloads_per_hour=3600),
        pacing_path=str(path),
    )
    first._note_rate_limit()
    assert path.exists()
    second = YTDLPDownloader(
        config=make_config(mocker, max_downloads_per_hour=3600),
        pacing_path=str(path),
    )
    assert second.is_rate_limited() is True
    assert second._pacing.tokens() < 1.0


# ------------------------------------------------- F3 probe
def test_stop_persists_pacing_state(mocker, tmp_path):
    path = tmp_path / "pacing_state.json"
    first = YTDLPDownloader(
        config=make_config(mocker, max_downloads_per_hour=60),
        pacing_path=str(path),
    )
    assert first._pacing.allow() is True
    first.stop()
    assert path.exists()
    second = YTDLPDownloader(
        config=make_config(mocker, max_downloads_per_hour=60),
        pacing_path=str(path),
    )
    assert second._pacing.tokens() < second._pacing.capacity()


def test_clear_block_persists_pacing_state(mocker, tmp_path):
    path = tmp_path / "pacing_state.json"
    first = YTDLPDownloader(
        config=make_config(mocker, max_downloads_per_hour=3600),
        pacing_path=str(path),
    )
    first._note_rate_limit()
    assert first.is_rate_limited() is True
    first._finish_rate_limit_pause(make_reporter(mocker))
    second = YTDLPDownloader(
        config=make_config(mocker, max_downloads_per_hour=3600),
        pacing_path=str(path),
    )
    assert second.is_rate_limited() is False


def test_pacing_arm_probe_allows_one_start():
    budget = PacingBudget()
    budget.set_budget(3600)
    budget.rate_limit_hit(60)
    assert budget.is_blocked() is True
    assert budget.arm_probe() is True
    assert budget.allow() is True
    assert budget.allow() is False


def test_pacing_arm_probe_noop_when_not_blocked():
    budget = PacingBudget()
    budget.set_budget(3600)
    assert budget.arm_probe() is False


def test_pacing_clear_block_lifts_cooldown():
    budget = PacingBudget()
    # Bucket disabled: the cooldown is independent of the token
    # bucket, and rate_limit_hit() leaves the bucket drained.
    budget.set_budget(0)
    budget.rate_limit_hit(60)
    assert budget.is_blocked() is True
    budget.clear_block()
    assert budget.is_blocked() is False
    assert budget.allow() is True


def test_force_resume_arms_one_probe():
    downloader = YTDLPDownloader()
    assert downloader.force_resume() is False
    downloader._note_rate_limit()
    assert downloader.force_resume() is True
    assert downloader.force_resume() is False
    assert downloader._pacing.allow() is True
    assert downloader._pacing.allow() is False


def test_probe_failure_does_not_escalate_ladder():
    downloader = YTDLPDownloader()
    first = downloader._note_rate_limit()
    probe = downloader._note_rate_limit(probe=True)
    assert probe == pytest.approx(first, abs=5)
    assert downloader._rate_limit_hits == 1


def test_rate_limit_message_mentions_f3_try_now(mocker):
    downloader = YTDLPDownloader()
    reporter = make_reporter(mocker)
    downloader._note_rate_limit()
    downloader._announce_rate_limit(reporter)
    text = reporter.log.call_args.args[1]
    assert "press F3 to try now" in text


def test_probe_failure_announces_still_rate_limited(mocker):
    downloader = YTDLPDownloader()
    reporter = make_reporter(mocker)
    downloader._note_rate_limit()
    downloader._announce_rate_limit(reporter, probe=True)
    assert "Still rate-limited" in reporter.log.call_args.args[1]


def test_probe_success_lifts_cooldown(mocker, tmp_path):
    patch_tmp(mocker, files_content="/x.mp3\n")
    patch_popen(mocker, [], returncode=0)
    downloader = YTDLPDownloader()
    downloader._note_rate_limit()
    assert downloader.force_resume() is True
    downloader.download(
        make_audio_job(output_dir=str(tmp_path)),
        make_reporter(mocker),
    )
    assert downloader.is_rate_limited() is False
    assert downloader._probe_in_flight is False


# ------------------------------------------------- bot / 429 breaker
def test_soft_block_keeps_tokens_and_blocks():
    budget = PacingBudget()
    budget.set_budget(3600)
    before = budget.tokens()
    deadline = budget.soft_block(60)
    assert budget.is_blocked() is True
    assert deadline == pytest.approx(time.time() + 60, abs=5)
    assert budget.tokens() == before


def test_download_bot_detection_pauses_gate_once(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker)
    popen, _ = install_popen_sequence(
        mocker,
        [(["ERROR: Sign in to confirm you're not a bot.\n"], 1)],
    )
    config = make_config(
        mocker, job_retries=2, job_retry_sleep_seconds=0
    )
    downloader = YTDLPDownloader(config=config)
    job = make_audio_job(output_dir=str(tmp_path))
    with pytest.raises(_BotDetectionError):
        downloader.download(job, reporter)
    assert popen.call_count == 1
    assert downloader.is_rate_limited() is True
    assert downloader._rate_limit_hits == 0
    assert "flagged us as a bot" in reporter.log.call_args.args[1].lower()
    downloader._announce_bot_detection(reporter)
    assert reporter.log.call_count == 1


def test_bot_detection_aborts_batch_admission(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker)
    popen, _ = install_popen_sequence(
        mocker,
        [(["ERROR: Sign in to confirm you're not a bot.\n"], 1)],
    )
    config = make_config(
        mocker, job_retries=2, job_retry_sleep_seconds=0
    )
    downloader = YTDLPDownloader(config=config)
    job = make_audio_job(output_dir=str(tmp_path))
    with pytest.raises(_BotDetectionError):
        downloader.download(job, reporter)
    assert popen.call_count == 1
    assert downloader._bot_abort.is_set() is True
    assert downloader._sleep_escalated is True
    # A queued job of the same batch is rejected at the gate and the
    # worker reports it as skipped, not as another failure.
    with pytest.raises(_BatchAbortedError):
        downloader._gate.acquire(downloader._stop_event)
    assert downloader._run_job_safe(job, reporter, None, None) == (
        False,
        None,
        None,
        None,
    )
    assert popen.call_count == 1


def test_bot_detection_escalates_audio_sleep_args(mocker):
    downloader = YTDLPDownloader(
        config=make_config(
            mocker,
            sleep_requests=0.5,
            min_sleep_interval=1,
            max_sleep_interval=5,
        )
    )
    job = make_audio_job()
    assert downloader._sleep_args(job)[-1] == "2"
    downloader._note_bot_detection()
    assert downloader._sleep_args(job)[-1] == "5"


def test_bot_pause_ladder_grows_once_per_wave(mocker):
    downloader = YTDLPDownloader(config=make_config(mocker))
    first = downloader._note_bot_detection()
    second = downloader._note_bot_detection()
    assert downloader._bot_hits == 1
    assert second == pytest.approx(first, abs=1)
    downloader._bot_pause_until = 0.0
    deadline = downloader._note_bot_detection()
    assert downloader._bot_hits == 2
    assert deadline == pytest.approx(time.time() + 300, abs=5)


def test_successful_download_resets_bot_ladder(mocker, tmp_path):
    patch_tmp(mocker, files_content="/x.mp3\n")
    patch_popen(mocker, [], returncode=0)
    downloader = YTDLPDownloader()
    downloader._note_bot_detection()
    assert downloader._bot_hits == 1
    downloader._pacing.clear_block()
    downloader.download(
        make_audio_job(output_dir=str(tmp_path)),
        make_reporter(mocker),
    )
    assert downloader._bot_hits == 0
    assert downloader._bot_abort.is_set() is False


def test_download_429_exhaustion_opens_breaker(mocker, tmp_path):
    reporter = make_reporter(mocker)
    patch_tmp(mocker)
    popen, _ = install_popen_sequence(
        mocker,
        [
            (["ERROR: HTTP Error 429: Too Many Requests\n"], 1),
            (["ERROR: HTTP Error 429: Too Many Requests\n"], 1),
        ],
    )
    config = make_config(
        mocker, job_retries=1, job_retry_sleep_seconds=0
    )
    downloader = YTDLPDownloader(config=config)
    job = make_audio_job(output_dir=str(tmp_path))
    with pytest.raises(_RetryableDownloadError) as info:
        downloader.download(job, reporter)
    assert info.value.category is FailureCategory.HTTP_429
    assert popen.call_count == 2
    assert downloader.is_rate_limited() is True
    assert downloader._rate_limit_hits == 1


def test_is_rate_limit_text_extended_markers():
    assert YTDLPDownloader._is_rate_limit_text(
        "error: too many requests"
    )
    assert YTDLPDownloader._is_rate_limit_text("http error 429")
    assert YTDLPDownloader._is_rate_limit_text("rate limit exceeded")


def test_audio_sleep_args_read_audio_profile(mocker):
    config = make_config(
        mocker,
        audio_sleep_requests=1.5,
        audio_min_sleep_interval=3,
        audio_max_sleep_interval=10,
    )
    downloader = YTDLPDownloader(config=config)
    args = downloader._sleep_args(make_audio_job())
    assert args[args.index("--sleep-requests") + 1] == "1.5"
    assert args[args.index("--sleep-interval") + 1] == "3"
    assert args[args.index("--max-sleep-interval") + 1] == "10"


def test_audio_sleep_args_raise_inverted_bounds(mocker):
    config = make_config(
        mocker,
        audio_min_sleep_interval=9,
        audio_max_sleep_interval=2,
    )
    downloader = YTDLPDownloader(config=config)
    args = downloader._sleep_args(make_audio_job())
    assert args[args.index("--max-sleep-interval") + 1] == "9"


def test_burst_minutes_scale_bucket_capacity():
    budget = PacingBudget()
    budget.set_budget(1250, burst_minutes=10)
    assert budget.capacity() == pytest.approx(208.33, abs=0.5)
    budget.set_budget(1250, burst_minutes=1)
    assert budget.capacity() == pytest.approx(20.83, abs=0.5)


def test_bot_cooldown_ladder_reads_config(mocker):
    config = make_config(mocker, bot_cooldown_minutes="2,4")
    downloader = YTDLPDownloader(config=config)
    first = downloader._note_bot_detection()
    assert first == pytest.approx(time.time() + 120, abs=5)
    downloader._bot_pause_until = 0.0
    second = downloader._note_bot_detection()
    assert second == pytest.approx(time.time() + 240, abs=5)


def test_rate_limit_ladder_reads_config(mocker):
    config = make_config(mocker, rate_limit_cooldown_minutes="5")
    downloader = YTDLPDownloader(config=config)
    now = time.time()
    assert downloader._note_rate_limit() == pytest.approx(
        now + 300, abs=5
    )


def test_common_args_read_ytdlp_retries(mocker):
    config = make_config(
        mocker,
        ytdlp_retries=1,
        ytdlp_fragment_retries=2,
        ytdlp_extractor_retries=0,
    )
    downloader = YTDLPDownloader(config=config)
    mocker.patch.object(
        downloader, "_node_available", return_value=False
    )
    args = downloader._common_args(make_audio_job())
    assert args[args.index("--retries") + 1] == "1"
    assert args[args.index("--fragment-retries") + 1] == "2"
    assert args[args.index("--extractor-retries") + 1] == "0"


def test_claim_output_blocks_a_second_holder():
    downloader = YTDLPDownloader()
    job = make_video_job(
        output_dir="/out", filename_template="Song.mkv"
    )
    claim = downloader._claim_output(job)
    assert claim
    assert downloader._claim_output(job) is None
    downloader._release_output(claim)
    assert downloader._claim_output(job) is not None


def test_run_job_safe_skips_a_claimed_path(mocker):
    downloader = YTDLPDownloader()
    job = make_video_job(
        output_dir="/out", filename_template="Song.mkv"
    )
    downloader._claim_output(job)
    download = mocker.patch.object(downloader, "_download_verified")
    assert downloader._run_job_safe(
        job, make_reporter(mocker), None, None
    ) == (False, None, None, None)
    download.assert_not_called()


def test_run_job_safe_releases_the_claim(mocker):
    downloader = YTDLPDownloader()
    job = make_video_job(
        output_dir="/out", filename_template="Song.mkv"
    )
    mocker.patch.object(
        downloader, "_download_verified",
        return_value="/out/Song.mkv",
    )
    ok, path, _err, _category = downloader._run_job_safe(
        job, make_reporter(mocker), None, None
    )
    assert ok is True
    assert path == "/out/Song.mkv"
    assert downloader._claim_output(job) is not None
