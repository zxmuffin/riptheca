"""Tests for postprocessing.metadata_injector."""

from __future__ import annotations

import pytest

from core.models import AudioFormat, DownloadJob, DownloadMode
from postprocessing.metadata_injector import MetadataInjector


MODULE = "postprocessing.metadata_injector"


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


def test_read_title_mp3_returns_tit2(mocker):
    tags = mocker.patch(f"{MODULE}.ID3").return_value
    frame = mocker.Mock()
    frame.text = ["HEAVENLY JUMPSTYLE (Ultra Slowed)"]
    tags.get.return_value = frame
    assert MetadataInjector().read_title("song.mp3") == (
        "HEAVENLY JUMPSTYLE (Ultra Slowed)"
    )


def test_read_title_mp3_without_title_frame(mocker):
    tags = mocker.patch(f"{MODULE}.ID3").return_value
    tags.get.return_value = None
    assert MetadataInjector().read_title("song.mp3") is None


def test_read_title_mp3_swallows_bad_file(mocker):
    mocker.patch(f"{MODULE}.ID3", side_effect=ValueError("bad"))
    assert MetadataInjector().read_title("song.mp3") is None


def test_read_title_opus_returns_value(mocker):
    audio = mocker.patch(f"{MODULE}.OggOpus").return_value
    audio.tags = {}
    audio.get.return_value = ["Real Title"]
    assert MetadataInjector().read_title("song.opus") == "Real Title"


def test_read_title_opus_without_tags(mocker):
    audio = mocker.patch(f"{MODULE}.OggOpus").return_value
    audio.tags = None
    assert MetadataInjector().read_title("song.opus") is None


def test_read_title_video_and_unknown_extensions(mocker):
    injector = MetadataInjector()
    assert injector.read_title("clip.mkv") is None
    assert injector.read_title("song.flac") is None


def test_mp3_injects_all_tags(mocker):
    tags = mocker.patch(f"{MODULE}.ID3").return_value
    tit2 = mocker.patch(f"{MODULE}.TIT2")
    tpe1 = mocker.patch(f"{MODULE}.TPE1")
    tpe2 = mocker.patch(f"{MODULE}.TPE2")
    talb = mocker.patch(f"{MODULE}.TALB")
    tdrc = mocker.patch(f"{MODULE}.TDRC")
    trck = mocker.patch(f"{MODULE}.TRCK")

    job = make_job(
        album="Album",
        album_artist="Various Artists",
        year=2021,
        track_number=3,
        artists=["Artist"],
    )
    MetadataInjector().inject("song.mp3", job)

    tit2.assert_called_once_with(encoding=3, text="Song")
    tpe1.assert_called_once_with(encoding=3, text=["Artist"])
    tpe2.assert_called_once_with(encoding=3, text="Various Artists")
    talb.assert_called_once_with(encoding=3, text="Album")
    tdrc.assert_called_once_with(encoding=3, text="2021")
    trck.assert_called_once_with(encoding=3, text="3")

    tags.add.assert_any_call(tit2.return_value)
    tags.add.assert_any_call(tpe1.return_value)
    tags.add.assert_any_call(tpe2.return_value)
    tags.add.assert_any_call(talb.return_value)
    tags.add.assert_any_call(tdrc.return_value)
    tags.add.assert_any_call(trck.return_value)
    tags.save.assert_called_once_with("song.mp3", v2_version=4)


def test_mp3_skips_optional_tags(mocker):
    mocker.patch(f"{MODULE}.ID3")
    mocker.patch(f"{MODULE}.TIT2")
    mocker.patch(f"{MODULE}.TPE1")
    mocker.patch(f"{MODULE}.TPE2")
    talb = mocker.patch(f"{MODULE}.TALB")
    tdrc = mocker.patch(f"{MODULE}.TDRC")
    trck = mocker.patch(f"{MODULE}.TRCK")

    MetadataInjector().inject("song.mp3", make_job())

    talb.assert_not_called()
    tdrc.assert_not_called()
    trck.assert_not_called()


def test_opus_sets_tags(mocker):
    audio = mocker.patch(f"{MODULE}.OggOpus").return_value
    audio.tags = {}

    job = make_job(
        audio_format=AudioFormat.OPUS,
        album="Album",
        album_artist="VA",
        year=1999,
        track_number=2,
        artists=["Artist"],
    )
    MetadataInjector().inject("song.opus", job)

    audio.__setitem__.assert_any_call("title", ["Song"])
    audio.__setitem__.assert_any_call("artist", ["Artist"])
    audio.__setitem__.assert_any_call("albumartist", ["VA"])
    audio.__setitem__.assert_any_call("album", ["Album"])
    audio.__setitem__.assert_any_call("date", ["1999"])
    audio.__setitem__.assert_any_call("tracknumber", ["2"])
    audio.save.assert_called_once_with()


def test_opus_adds_tags_when_missing(mocker):
    audio = mocker.patch(f"{MODULE}.OggOpus").return_value
    audio.tags = None

    MetadataInjector().inject("song.opus", make_job(audio_format=AudioFormat.OPUS))

    audio.add_tags.assert_called_once_with()


@pytest.mark.parametrize("filename", ["clip.mkv", "clip.mp4", "clip.webm"])
def test_video_containers_are_noop(mocker, filename):
    id3 = mocker.patch(f"{MODULE}.ID3")
    ogg = mocker.patch(f"{MODULE}.OggOpus")

    MetadataInjector().inject(filename, make_job())

    id3.assert_not_called()
    ogg.assert_not_called()


def test_unknown_extension_raises(mocker):
    mocker.patch(f"{MODULE}.ID3")
    with pytest.raises(ValueError):
        MetadataInjector().inject("song.flac", make_job())


def test_empty_extension_is_noop(mocker):
    id3 = mocker.patch(f"{MODULE}.ID3")
    ogg = mocker.patch(f"{MODULE}.OggOpus")

    MetadataInjector().inject("justfile", make_job())

    id3.assert_not_called()
    ogg.assert_not_called()


def _featured_config(mocker, enabled):
    config = mocker.Mock()
    config.get.side_effect = (
        lambda key, default=None: (
            enabled if key == "music_embed_featured_artists" else default
        )
    )
    return config


def test_featured_artists_enabled_writes_all_mp3_values(mocker):
    mocker.patch(f"{MODULE}.ID3")
    tpe1 = mocker.patch(f"{MODULE}.TPE1")
    job = make_job(artist="A/B", artists=["A", "B"])
    MetadataInjector(_featured_config(mocker, True)).inject(
        "song.mp3", job
    )
    tpe1.assert_called_once_with(encoding=3, text=["A", "B"])


def test_featured_artists_disabled_keeps_primary(mocker):
    mocker.patch(f"{MODULE}.ID3")
    tpe1 = mocker.patch(f"{MODULE}.TPE1")
    job = make_job(artist="A/B", artists=["A", "B"])
    MetadataInjector(_featured_config(mocker, False)).inject(
        "song.mp3", job
    )
    tpe1.assert_called_once_with(encoding=3, text=["A"])


def test_primary_falls_back_to_album_artist(mocker):
    mocker.patch(f"{MODULE}.ID3")
    tpe1 = mocker.patch(f"{MODULE}.TPE1")
    job = make_job(artist="Artist", album_artist="Owner")
    MetadataInjector(_featured_config(mocker, False)).inject(
        "song.mp3", job
    )
    tpe1.assert_called_once_with(encoding=3, text=["Owner"])


def test_opus_keeps_slash_inside_one_artist(mocker):
    audio = mocker.patch(f"{MODULE}.OggOpus").return_value
    audio.tags = {}
    job = make_job(
        audio_format=AudioFormat.OPUS,
        artist="AC/DC",
        artists=["AC/DC"],
    )
    MetadataInjector(_featured_config(mocker, True)).inject(
        "song.opus", job
    )
    audio.__setitem__.assert_any_call("artist", ["AC/DC"])


def _sort_config(mocker, enabled):
    config = mocker.Mock()
    config.get.side_effect = (
        lambda key, default=None: (
            enabled if key == "music_embed_sort_tags" else default
        )
    )
    return config


def test_sort_tags_disabled_by_default(mocker):
    mocker.patch(f"{MODULE}.ID3")
    tsop = mocker.patch(f"{MODULE}.TSOP")
    MetadataInjector().inject("song.mp3", make_job(artist="The Toasters"))
    tsop.assert_not_called()


def test_sort_tags_mp3_move_leading_article(mocker):
    mocker.patch(f"{MODULE}.ID3")
    tpe1 = mocker.patch(f"{MODULE}.TPE1")
    tsop = mocker.patch(f"{MODULE}.TSOP")
    tso2 = mocker.patch(f"{MODULE}.TSO2")
    job = make_job(artist="The Toasters", artists=["The Toasters"])
    MetadataInjector(_sort_config(mocker, True)).inject("song.mp3", job)
    tsop.assert_called_once_with(encoding=3, text="Toasters, The")
    tso2.assert_called_once_with(encoding=3, text="Toasters, The")
    tpe1.assert_called_once_with(encoding=3, text=["The Toasters"])


def test_sort_tags_opus_move_leading_article(mocker):
    audio = mocker.patch(f"{MODULE}.OggOpus").return_value
    audio.tags = {}
    job = make_job(
        audio_format=AudioFormat.OPUS,
        artist="The Toasters",
        artists=["The Toasters"],
    )
    MetadataInjector(_sort_config(mocker, True)).inject("song.opus", job)
    audio.__setitem__.assert_any_call("artistsort", ["Toasters, The"])
    audio.__setitem__.assert_any_call("albumartistsort", ["Toasters, The"])
    audio.__setitem__.assert_any_call("artist", ["The Toasters"])
