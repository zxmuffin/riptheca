"""Inline integrity checks and forced re-download of broken files."""

from __future__ import annotations

import tempfile

import pytest

from core.failures import FailureCategory
from core.interfaces import IConfig, IProgressReporter
from core.models import AudioFormat, DownloadJob, DownloadMode
from downloader.ytdlp_downloader import (
    YTDLPDownloader,
    _BrokenFileError,
)
from infra import integrity
from infra.binaries import binary_name
from infra.integrity import IntegrityIndex, IntegrityProblem
from server.app import _CATEGORY_LABELS
from server.task_runner import _NON_RETRYABLE


def _config(mocker, **values):
    config = mocker.Mock(spec=IConfig)
    config.get.side_effect = (
        lambda key, default=None: values.get(key, default)
    )
    return config


def _job(tmp_path):
    return DownloadJob(
        url="https://example.com/a",
        mode=DownloadMode.AUDIO,
        title="A",
        audio_format=AudioFormat.MP3,
        output_dir=str(tmp_path),
    )


def _reporter(mocker):
    return mocker.Mock(spec=IProgressReporter)


def _downloader(mocker, tmp_path, **config_values):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / binary_name("ffprobe")).write_text(
        "", encoding="utf-8"
    )
    return YTDLPDownloader(
        bin_dir=str(bin_dir),
        config=_config(mocker, **config_values),
        sleep_fn=lambda seconds: None,
        integrity_index_path=str(tmp_path / "integrity_index.json"),
    )


def _target(tmp_path, name="05 - Destroyer.opus"):
    path = tmp_path / name
    path.write_bytes(b"audio-bytes")
    return path


def _patch_tmp(mocker, final_path):
    created = []

    def fake_make_tmp(suffix):
        handle = tempfile.NamedTemporaryFile(
            mode="w", suffix=suffix, delete=False, encoding="utf-8"
        )
        handle.close()
        created.append(handle.name)
        if suffix == ".files.txt":
            with open(handle.name, "w", encoding="utf-8") as out:
                out.write(f"{final_path}\n")
        if suffix == ".duration.txt":
            with open(handle.name, "w", encoding="utf-8") as out:
                out.write("245\n")
        return handle.name

    mocker.patch.object(
        YTDLPDownloader, "_make_tmp", side_effect=fake_make_tmp
    )
    return created


def _popen_sequence(mocker, sequence):
    procs = []
    for lines, returncode in sequence:
        proc = mocker.Mock()
        proc.stdout = iter(lines)
        proc.returncode = returncode
        proc.wait.return_value = returncode
        procs.append(proc)
    return mocker.patch(
        "downloader.ytdlp_downloader.subprocess.Popen",
        side_effect=procs,
    )


def test_classify_error_broken_file():
    downloader = YTDLPDownloader()
    stderr = (
        "error: postprocessing: warning: "
        "unable to obtain file audio codec with ffprobe"
    )
    exc = downloader._classify_error(
        stderr,
        "ERROR: Postprocessing: WARNING: "
        "unable to obtain file audio codec with ffprobe",
        1,
        "https://x",
    )
    assert isinstance(exc, _BrokenFileError)
    assert exc.category == FailureCategory.BROKEN_FILE


def test_overwrite_args_force_ignores_config(mocker):
    config = _config(mocker, overwrite="no_overwrite")
    downloader = YTDLPDownloader(config=config)
    assert downloader._overwrite_args(force=True) == [
        "--force-overwrites"
    ]
    assert downloader._overwrite_args() == ["--no-overwrites"]


def test_auto_overwrite_broken_defaults_true(mocker, tmp_path):
    assert _downloader(mocker, tmp_path)._auto_overwrite_broken() is True
    off = _downloader(mocker, tmp_path, overwrite_broken=False)
    assert off._auto_overwrite_broken() is False


def test_download_once_includes_duration_print(mocker, tmp_path):
    target = _target(tmp_path)
    _patch_tmp(mocker, str(target))
    popen = _popen_sequence(mocker, [([], 0)])
    downloader = _downloader(mocker, tmp_path)
    downloader.download(_job(tmp_path), _reporter(mocker))
    args = popen.call_args.args[0]
    assert args.count("--print-to-file") == 6
    assert "duration" in args


def test_forced_redownload_uses_force_overwrites_and_succeeds(
    mocker, tmp_path
):
    target = _target(tmp_path)
    _patch_tmp(mocker, str(target))
    popen = _popen_sequence(mocker, [([], 0), ([], 0)])
    checks = mocker.patch.object(
        integrity,
        "check_file",
        side_effect=[
            [IntegrityProblem("L1", "ffprobe: invalid data")],
            [],
        ],
    )
    downloader = _downloader(mocker, tmp_path)
    result = downloader._download_verified(
        _job(tmp_path), _reporter(mocker)
    )
    assert result == str(target)
    assert popen.call_count == 2
    first_args = popen.call_args_list[0].args[0]
    second_args = popen.call_args_list[1].args[0]
    assert "--force-overwrites" not in first_args
    assert "--force-overwrites" in second_args
    assert checks.call_count == 2


def test_classified_broken_file_triggers_forced_redownload(
    mocker, tmp_path
):
    target = _target(tmp_path)
    _patch_tmp(mocker, str(target))
    popen = _popen_sequence(
        mocker,
        [
            (
                [
                    "ERROR: Postprocessing: WARNING: "
                    "unable to obtain file audio codec with "
                    "ffprobe\n"
                ],
                1,
            ),
            ([], 0),
        ],
    )
    mocker.patch.object(integrity, "check_file", return_value=[])
    downloader = _downloader(mocker, tmp_path)
    result = downloader._download_verified(
        _job(tmp_path), _reporter(mocker)
    )
    assert result == str(target)
    assert popen.call_count == 2
    assert "--force-overwrites" in popen.call_args_list[1].args[0]


def test_broken_file_raises_after_forced_retry(mocker, tmp_path):
    target = _target(tmp_path)
    _patch_tmp(mocker, str(target))
    popen = _popen_sequence(mocker, [([], 0), ([], 0)])
    mocker.patch.object(
        integrity,
        "check_file",
        return_value=[IntegrityProblem("L1", "ffprobe: invalid data")],
    )
    downloader = _downloader(mocker, tmp_path)
    with pytest.raises(_BrokenFileError) as info:
        downloader._download_verified(
            _job(tmp_path), _reporter(mocker)
        )
    assert info.value.category == FailureCategory.BROKEN_FILE
    assert popen.call_count == 2


def test_no_auto_overwrite_reports_broken_file(mocker, tmp_path):
    target = _target(tmp_path)
    _patch_tmp(mocker, str(target))
    popen = _popen_sequence(mocker, [([], 0)])
    mocker.patch.object(
        integrity,
        "check_file",
        return_value=[IntegrityProblem("L1", "ffprobe: invalid data")],
    )
    downloader = _downloader(
        mocker, tmp_path, overwrite_broken=False
    )
    with pytest.raises(_BrokenFileError):
        downloader._download_verified(
            _job(tmp_path), _reporter(mocker)
        )
    assert popen.call_count == 1


def test_run_job_safe_reports_broken_file_failure(mocker, tmp_path):
    target = _target(tmp_path)
    _patch_tmp(mocker, str(target))
    _popen_sequence(mocker, [([], 0)])
    mocker.patch.object(
        integrity,
        "check_file",
        return_value=[IntegrityProblem("L1", "ffprobe: invalid data")],
    )
    downloader = _downloader(
        mocker, tmp_path, overwrite_broken=False
    )
    on_failed = mocker.Mock()
    ok, path, msg, category = downloader._run_job_safe(
        _job(tmp_path), _reporter(mocker), None, on_failed
    )
    assert ok is False
    assert path is None
    assert category == FailureCategory.BROKEN_FILE
    assert "integrity check failed" in msg
    on_failed.assert_called_once()
    assert on_failed.call_args.args[2] == FailureCategory.BROKEN_FILE


def test_healthy_download_records_index(mocker, tmp_path):
    target = _target(tmp_path)
    _patch_tmp(mocker, str(target))
    _popen_sequence(mocker, [([], 0)])
    mocker.patch.object(integrity, "check_file", return_value=[])
    downloader = _downloader(mocker, tmp_path)
    result = downloader._download_verified(
        _job(tmp_path), _reporter(mocker)
    )
    assert result == str(target)
    rel = integrity.relative_key(downloader._download_base(), target)
    record = downloader._index.get(rel)
    assert record is not None
    assert record["size"] == target.stat().st_size
    assert record["duration"] == 245.0
    downloader._index.flush()
    reloaded = IntegrityIndex(tmp_path / "integrity_index.json")
    assert reloaded.get(rel)["duration"] == 245.0


def test_inline_check_uses_fresh_duration_not_stale_record(
    mocker, tmp_path
):
    target = _target(tmp_path)
    _patch_tmp(mocker, str(target))
    _popen_sequence(mocker, [([], 0)])
    check = mocker.patch.object(
        integrity, "check_file", return_value=[]
    )
    downloader = _downloader(mocker, tmp_path)
    rel = integrity.relative_key(
        downloader._download_base(), target
    )
    downloader._index.record(
        rel, duration=999.0, size=999_999
    )

    downloader._download_verified(
        _job(tmp_path), _reporter(mocker)
    )

    assert check.call_args.kwargs["expected"] == {
        "duration": 245.0,
        "size": target.stat().st_size,
    }
    assert downloader._index.get(rel) == {
        "size": target.stat().st_size,
        "duration": 245.0,
    }


def test_inline_check_without_duration_passes_no_expectation(
    mocker, tmp_path
):
    target = _target(tmp_path)
    _patch_tmp(mocker, str(target))
    _popen_sequence(mocker, [([], 0)])
    check = mocker.patch.object(
        integrity, "check_file", return_value=[]
    )
    downloader = _downloader(mocker, tmp_path)
    mocker.patch.object(downloader, "_store_duration")

    downloader._download_verified(
        _job(tmp_path), _reporter(mocker)
    )

    assert check.call_args.kwargs["expected"] is None


def test_integrity_skipped_when_ffprobe_missing(mocker, tmp_path):
    target = _target(tmp_path)
    _patch_tmp(mocker, str(target))
    _popen_sequence(mocker, [([], 0)])
    downloader = YTDLPDownloader(
        bin_dir=str(tmp_path / "empty_bin"),
        config=_config(mocker, overwrite_broken=False),
        sleep_fn=lambda seconds: None,
        integrity_index_path=str(
            tmp_path / "integrity_index.json"
        ),
    )
    check = mocker.patch.object(integrity, "check_file")
    result = downloader._download_verified(
        _job(tmp_path), _reporter(mocker)
    )
    assert result == str(target)
    check.assert_not_called()
    assert downloader._integrity_skip_warned is True


def test_broken_file_is_non_retryable_and_labelled():
    assert FailureCategory.BROKEN_FILE in _NON_RETRYABLE
    assert (
        _CATEGORY_LABELS[FailureCategory.BROKEN_FILE]
        == "broken file"
    )
