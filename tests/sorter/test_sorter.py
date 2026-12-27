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
    # Production defaults to subfolder_formats=True (infra.config.DEFAULTS), but
    # these layout tests assert the flat layout, so they opt out explicitly.
    return FakeConfig({"download_folder": str(tmp_path), "subfolder_formats": False})


def test_album_layout_flat_by_default(tmp_path, base_config):
    sorter = Sorter(base_config)
    job = make_job(
        release_type=ReleaseType.ALBUM,
        album="Album",
        year=2021,
        track_number=3,
    )
    resolved = sorter.resolve(job)
    assert resolved.output_dir == str(tmp_path / "Artist" / "2021 - Album")
    assert resolved.filename_template == "03 - Song.mp3"


def test_album_layout_with_kind_folder(tmp_path):
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "subfolder_formats": False,
            "subfolder_albums": True,
        }
    )
    resolved = Sorter(config).resolve(
        make_job(
            release_type=ReleaseType.ALBUM,
            album="Album",
            year=2021,
            track_number=3,
        )
    )
    assert resolved.output_dir == str(
        tmp_path / "Artist" / "Albums" / "2021 - Album"
    )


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


def test_release_types_merge_into_artist_folder(tmp_path):
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "subfolder_formats": False,
            "subfolder_albums": False,
            "subfolder_eps": False,
            "subfolder_singles": False,
        }
    )
    sorter = Sorter(config)
    job = make_job(
        release_type=ReleaseType.ALBUM,
        album="Album",
        year=2021,
        track_number=3,
    )
    resolved = sorter.resolve(job)
    assert resolved.output_dir == str(tmp_path / "Artist" / "2021 - Album")
    assert resolved.filename_template == "03 - Song.mp3"


def test_release_types_merge_ignores_kind(tmp_path):
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "subfolder_formats": False,
            "subfolder_albums": False,
            "subfolder_eps": False,
            "subfolder_singles": False,
        }
    )
    sorter = Sorter(config)
    for release_type, album, year in (
        (ReleaseType.SINGLE, "Hit", 2020),
        (ReleaseType.EP, "Short", 2019),
    ):
        resolved = sorter.resolve(
            make_job(release_type=release_type, album=album, year=year)
        )
        assert resolved.output_dir == str(
            tmp_path / "Artist" / f"{year} - {album}"
        )


def test_default_layout_nests_ep_and_single_only(tmp_path):
    config = FakeConfig(
        {"download_folder": str(tmp_path), "subfolder_formats": False}
    )
    sorter = Sorter(config)
    album = sorter.resolve(
        make_job(release_type=ReleaseType.ALBUM, album="Album", year=2021)
    )
    ep = sorter.resolve(
        make_job(release_type=ReleaseType.EP, album="Short", year=2019)
    )
    single = sorter.resolve(
        make_job(release_type=ReleaseType.SINGLE, album="Hit", year=2020)
    )
    assert album.output_dir == str(tmp_path / "Artist" / "2021 - Album")
    assert ep.output_dir == str(tmp_path / "Artist" / "EPs" / "2019 - Short")
    assert single.output_dir == str(
        tmp_path / "Artist" / "Singles" / "2020 - Hit"
    )


def test_various_without_date(tmp_path, base_config):
    sorter = Sorter(base_config)
    job = make_job(release_type=ReleaseType.VARIOUS, album="Mix", track_number=5)
    resolved = sorter.resolve(job)
    assert resolved.output_dir == str(tmp_path / "Mix")
    assert resolved.filename_template == "05 - Song.mp3"


def test_various_track_number_ignores_date_keys(tmp_path):
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "video_date_prefix_standalone": True,
            "subfolder_formats": False,
        }
    )
    sorter = Sorter(config)
    job = make_job(
        release_type=ReleaseType.VARIOUS,
        album="Mix",
        upload_date="20211005",
        track_number=5,
        is_playlist=True,
    )
    resolved = sorter.resolve(job)
    assert resolved.output_dir == str(tmp_path / "Mix")
    assert resolved.filename_template == "05 - Song.mp3"


def test_playlist_date_prefix_default_on(tmp_path):
    config = FakeConfig(
        {"download_folder": str(tmp_path), "subfolder_formats": False}
    )
    sorter = Sorter(config)
    job = make_job(
        release_type=ReleaseType.VARIOUS,
        album="Mix",
        upload_date="20211005",
        is_playlist=True,
    )
    assert sorter.resolve(job).filename_template == "2021.10.05 - Song.mp3"


def test_playlist_date_prefix_off(tmp_path):
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "subfolder_formats": False,
            "video_date_prefix_playlist": False,
        }
    )
    sorter = Sorter(config)
    job = make_job(
        release_type=ReleaseType.VARIOUS,
        album="Mix",
        upload_date="20211005",
        is_playlist=True,
    )
    assert sorter.resolve(job).filename_template == "Song.mp3"


def test_channel_video_has_no_number_or_date(tmp_path):
    config = FakeConfig(
        {"download_folder": str(tmp_path), "subfolder_formats": False}
    )
    sorter = Sorter(config)
    job = make_job(
        release_type=ReleaseType.VARIOUS,
        album="Channel",
        upload_date="20211005",
        is_playlist=False,
    )
    assert sorter.resolve(job).filename_template == "Song.mp3"


def test_channel_video_date_prefix_by_standalone_key(tmp_path):
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "subfolder_formats": False,
            "video_date_prefix_standalone": True,
        }
    )
    sorter = Sorter(config)
    job = make_job(
        release_type=ReleaseType.VARIOUS,
        album="Channel",
        upload_date="20211005",
    )
    assert sorter.resolve(job).filename_template == "2021.10.05 - Song.mp3"


def test_single_track_without_date(tmp_path, base_config):
    sorter = Sorter(base_config)
    resolved = sorter.resolve(make_job())
    assert resolved.output_dir == str(tmp_path)
    assert resolved.filename_template == "Song.mp3"


def test_single_track_with_release_date(tmp_path):
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "video_date_prefix_standalone": True,
        }
    )
    sorter = Sorter(config)
    resolved = sorter.resolve(make_job(upload_date="2021-10-05"))
    assert resolved.filename_template == "2021.10.05 - Song.mp3"


def test_subfolder_formats_video(tmp_path):
    config = FakeConfig(
        {"download_folder": str(tmp_path), "subfolder_formats": True}
    )
    sorter = Sorter(config)
    resolved = sorter.resolve(
        make_job(mode=DownloadMode.VIDEO, audio_format=None)
    )
    assert resolved.output_dir == str(tmp_path / "video")
    assert resolved.filename_template == "Song.mkv"


def test_subfolder_formats_opus(tmp_path):
    config = FakeConfig(
        {"download_folder": str(tmp_path), "subfolder_formats": True}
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
            "subfolder_formats": False,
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
            "subfolder_formats": False,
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
            "subfolder_formats": False,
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
        {"download_folder": str(tmp_path), "general_sanitize_names": False}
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
    assert resolved.output_dir == str(tmp_path / "Artist" / "Unknown Year - Album")


def test_missing_track_number_defaults_to_01(tmp_path, base_config):
    sorter = Sorter(base_config)
    resolved = sorter.resolve(
        make_job(release_type=ReleaseType.ALBUM, album="Album", year=2021)
    )
    assert resolved.filename_template == "01 - Song.mp3"


def test_default_subfolder_formats_true_from_defaults(tmp_path):
    config = FakeConfig({"download_folder": str(tmp_path)})
    assert config.get("subfolder_formats") is True
    sorter = Sorter(config)
    resolved = sorter.resolve(make_job())
    assert resolved.output_dir == str(tmp_path / "mp3")


def test_artist_folder_article_to_end(tmp_path):
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "subfolder_formats": False,
            "folder_article_to_end": True,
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
        tmp_path / "Toasters, The" / "2021 - The Album"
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
        tmp_path / "The Toasters" / "2021 - Album"
    )


def test_article_to_end_ignores_various(tmp_path):
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "subfolder_formats": False,
            "folder_article_to_end": True,
        }
    )
    sorter = Sorter(config)
    job = make_job(release_type=ReleaseType.VARIOUS, album="The Mix")
    resolved = sorter.resolve(job)
    assert resolved.output_dir == str(tmp_path / "The Mix")


def test_no_overwrite_hash_fallback_past_cap(tmp_path, monkeypatch):
    monkeypatch.setattr("sorter.sorter.OVERWRITE_INDEX_MAX", 2)
    for name in ("Song.mp3", "Song_1.mp3", "Song_2.mp3"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "overwrite": "no_overwrite",
            "subfolder_formats": False,
        }
    )
    sorter = Sorter(config)
    resolved = sorter.resolve(make_job())
    name = resolved.filename_template
    assert name.startswith("Song_")
    assert name.endswith(".mp3")
    assert name not in ("Song_1.mp3", "Song_2.mp3")
    assert len(name) == len("Song_") + 8 + len(".mp3")


def test_sanitize_reserved_windows_device_names(tmp_path, base_config):
    sorter = Sorter(base_config)
    for title in ("CON", "nul", "COM1"):
        resolved = sorter.resolve(make_job(title=title))
        assert resolved.filename_template == f"{title}_.mp3"


def test_sanitize_reserved_name_with_dot_suffix(tmp_path, base_config):
    sorter = Sorter(base_config)
    resolved = sorter.resolve(make_job(title="CON.things"))
    assert resolved.filename_template == "CON_.things.mp3"


def test_sanitize_minimal_guards_reserved_names(tmp_path):
    config = FakeConfig(
        {
            "download_folder": str(tmp_path),
            "general_sanitize_names": False,
        }
    )
    sorter = Sorter(config)
    resolved = sorter.resolve(make_job(title="CON"))
    assert resolved.filename_template == "CON_.mp3"
