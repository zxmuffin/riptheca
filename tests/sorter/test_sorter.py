"""Tests for sorter.sorter."""

from __future__ import annotations

import pytest

from core.interfaces import IConfig
from core.models import AudioFormat, DownloadJob, DownloadMode, ReleaseType
from infra.config import DEFAULTS as _DEFAULTS
from sorter.sorter import Sorter


class FakeConfig(IConfig):
    def __init__(self, values=None):
        self._values = {**_DEFAULTS, **(values or {})}

    def get(self, key, default=None):
        return self._values.get(key, default)

    def set(self, key, value):
        self._values[key] = value


def make_job(**overrides):
    data = {
        "url": "https://www.youtube.com/watch?v=abc",
        "mode": DownloadMode.AUDIO,
        "title": "Song",
        "artist": "Artist",
        "audio_format": AudioFormat.MP3,
    }
    data.update(overrides)
    return DownloadJob(**data)


@pytest.fixture()
def base_config(tmp_path):
    # Production defaults to separate_formats=True (infra.config.DEFAULTS), but
    # these layout tests assert the flat layout, so they opt out explicitly.
    return FakeConfig({"download_folder": str(tmp_path), "separate_formats": False})


def test_album_layout(tmp_path, base_config):
    sorter = Sorter(base_config)
    job = make_job(
        release_type=ReleaseType.ALBUM,
        album="Album",
        year=2021,
        track_number=3,
    )
    resolved = sorter.resolve(job)
    assert resolved.output_dir == str(tmp_path / "Artist" / "Albums" / "2021 - Album")
    assert resolved.filename_template == "03 - Song.mp3"


def test_single_layout(tmp_path, base_config):
    sorter = Sorter(base_config)
    job = make_job(release_type=ReleaseType.SINGLE, album="Hit", year=2020)
    resolved = sorter.resolve(job)
    assert resolved.output_dir == str(tmp_path / "Artist" / "Singles" / "2020 - Hit")


def test_ep_layout(tmp_path, base_config):
    sorter = Sorter(base_config)
    job = make_job(release_type=ReleaseType.EP, album="Short", year=2019)
    resolved = sorter.resolve(job)
    assert resolved.output_dir == str(tmp_path / "Artist" / "EPs" / "2019 - Short")


def test_various_without_date(tmp_path, base_config):
    sorter = Sorter(base_config)
    job = make_job(release_type=ReleaseType.VARIOUS, album="Mix", track_number=5)
    resolved = sorter.resolve(job)
    assert resolved.output_dir == str(tmp_path / "Mix")
    assert resolved.filename_template == "05 - Song.mp3"


def test_various_with_release_date(tmp_path):
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "filenames_include_release_date": True,
            "separate_formats": False,
        }
    )
    sorter = Sorter(config)
    job = make_job(
        release_type=ReleaseType.VARIOUS,
        album="Mix",
        upload_date="20211005",
        track_number=5,
    )
    resolved = sorter.resolve(job)
    assert resolved.output_dir == str(tmp_path / "Mix")
    assert resolved.filename_template == "2021.10.05 - Song.mp3"


def test_single_track_without_date(tmp_path, base_config):
    sorter = Sorter(base_config)
    resolved = sorter.resolve(make_job())
    assert resolved.output_dir == str(tmp_path)
    assert resolved.filename_template == "Song.mp3"


def test_single_track_with_release_date(tmp_path):
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "filenames_include_release_date": True,
        }
    )
    sorter = Sorter(config)
    resolved = sorter.resolve(make_job(upload_date="2021-10-05"))
    assert resolved.filename_template == "2021.10.05 - Song.mp3"


def test_separate_formats_video(tmp_path):
    config = FakeConfig(
        {"download_folder": str(tmp_path), "separate_formats": True}
    )
    sorter = Sorter(config)
    resolved = sorter.resolve(
        make_job(mode=DownloadMode.VIDEO, audio_format=None)
    )
    assert resolved.output_dir == str(tmp_path / "video")
    assert resolved.filename_template == "Song.mkv"


def test_separate_formats_opus(tmp_path):
    config = FakeConfig(
        {"download_folder": str(tmp_path), "separate_formats": True}
    )
    sorter = Sorter(config)
    resolved = sorter.resolve(make_job(audio_format=AudioFormat.OPUS))
    assert resolved.output_dir == str(tmp_path / "opus")
    assert resolved.filename_template == "Song.opus"


def test_no_overwrite_adds_suffix(tmp_path):
    (tmp_path / "Song.mp3").write_text("x", encoding="utf-8")
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "overwrite": "no_overwrite",
            "separate_formats": False,
        }
    )
    sorter = Sorter(config)
    resolved = sorter.resolve(make_job())
    assert resolved.filename_template == "Song_1.mp3"


def test_continue_keeps_filename(tmp_path):
    (tmp_path / "Song.mp3").write_text("x", encoding="utf-8")
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "overwrite": "continue",
            "separate_formats": False,
        }
    )
    sorter = Sorter(config)
    resolved = sorter.resolve(make_job())
    assert resolved.filename_template == "Song.mp3"


def test_overwrite_keeps_filename(tmp_path):
    (tmp_path / "Song.mp3").write_text("x", encoding="utf-8")
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "overwrite": "overwrite",
            "separate_formats": False,
        }
    )
    sorter = Sorter(config)
    resolved = sorter.resolve(make_job())
    assert resolved.filename_template == "Song.mp3"


def test_sanitize_full_mode(tmp_path, base_config):
    sorter = Sorter(base_config)
    resolved = sorter.resolve(make_job(title='Song: Part 1/2 "quoted"'))
    assert resolved.filename_template == "Song\uff1a Part 1\u29f82 \u201cquoted\u201d.mp3"


def test_sanitize_strips_control_chars(tmp_path, base_config):
    sorter = Sorter(base_config)
    resolved = sorter.resolve(make_job(title="a\x07b:c"))
    assert resolved.filename_template == "ab\uff1ac.mp3"


def test_sanitize_disabled_keeps_control_chars(tmp_path):
    config = FakeConfig(
        {"download_folder": str(tmp_path), "filenames_sanitize": False}
    )
    sorter = Sorter(config)
    resolved = sorter.resolve(make_job(title="a\x07b:c"))
    assert resolved.filename_template == "a\x07b_c.mp3"


def test_resolve_does_not_mutate_original(base_config):
    sorter = Sorter(base_config)
    job = make_job(release_type=ReleaseType.ALBUM, album="Album", year=2021)
    resolved = sorter.resolve(job)
    assert resolved is not job
    assert job.output_dir is None
    assert job.filename_template is None
    assert resolved.output_dir is not None


def test_unknown_year(tmp_path, base_config):
    sorter = Sorter(base_config)
    resolved = sorter.resolve(make_job(release_type=ReleaseType.ALBUM, album="Album"))
    assert resolved.output_dir == str(tmp_path / "Artist" / "Albums" / "Unknown Year - Album")


def test_missing_track_number_defaults_to_01(tmp_path, base_config):
    sorter = Sorter(base_config)
    resolved = sorter.resolve(
        make_job(release_type=ReleaseType.ALBUM, album="Album", year=2021)
    )
    assert resolved.filename_template == "01 - Song.mp3"


def test_default_separate_formats_true_from_defaults(tmp_path):
    config = FakeConfig({"download_folder": str(tmp_path)})
    assert config.get("separate_formats") is True
    sorter = Sorter(config)
    resolved = sorter.resolve(make_job())
    assert resolved.output_dir == str(tmp_path / "mp3")


def test_artist_folder_article_to_end(tmp_path):
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "separate_formats": False,
            "filenames_article_to_end": True,
        }
    )
    sorter = Sorter(config)
    job = make_job(
        release_type=ReleaseType.ALBUM,
        artist="The Toasters",
        album="The Album",
        year=2021,
        track_number=1,
    )
    resolved = sorter.resolve(job)
    assert resolved.output_dir == str(
        tmp_path / "Toasters, The" / "Albums" / "2021 - The Album"
    )
    assert resolved.filename_template == "01 - Song.mp3"


def test_article_to_end_off_by_default(tmp_path, base_config):
    sorter = Sorter(base_config)
    job = make_job(
        release_type=ReleaseType.ALBUM,
        artist="The Toasters",
        album="Album",
        year=2021,
    )
    resolved = sorter.resolve(job)
    assert resolved.output_dir == str(
        tmp_path / "The Toasters" / "Albums" / "2021 - Album"
    )


def test_article_to_end_ignores_various(tmp_path):
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "separate_formats": False,
            "filenames_article_to_end": True,
        }
    )
    sorter = Sorter(config)
    job = make_job(release_type=ReleaseType.VARIOUS, album="The Mix")
    resolved = sorter.resolve(job)
    assert resolved.output_dir == str(tmp_path / "The Mix")
