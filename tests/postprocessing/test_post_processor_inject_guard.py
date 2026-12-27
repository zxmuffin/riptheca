"""Metadata write failures must not discard a downloaded track."""

from __future__ import annotations

import pytest
from mutagen import MutagenError

from core.interfaces import IConfig
from core.models import AudioFormat, DownloadJob, DownloadMode
from postprocessing.post_processor import PostProcessor

THUMB_URL = "https://i.ytimg.com/vi/abc/hq.jpg"


class FakeConfig(IConfig):
    def __init__(self, values=None):
        self._values = dict(values or {})

    def get(self, key, default=None):
        return self._values.get(key, default)

    def set(self, key, value):
        self._values[key] = value


def make_job(**overrides):
    data = {
        "url": "https://www.youtube.com/watch?v=abc",
        "mode": DownloadMode.AUDIO,
        "title": "Song",
        "audio_format": AudioFormat.MP3,
        "thumbnail_url": THUMB_URL,
    }
    data.update(overrides)
    return DownloadJob(**data)


def make_processor(mocker, values=None):
    injector = mocker.Mock()
    thumbnails = mocker.Mock()
    thumbnails.get_or_fetch.return_value = b"thumb"
    config = FakeConfig(values or {})
    return PostProcessor(injector, thumbnails, config), injector, thumbnails


def test_inject_oserror_becomes_warning_and_cover_still_embeds(mocker, caplog):
    processor, injector, thumbnails = make_processor(mocker)
    injector.inject.side_effect = FileNotFoundError(
        2, "No such file or directory", "song.mp3"
    )

    with caplog.at_level("WARNING"):
        processor.process("song.mp3", make_job(), set())

    assert "Cannot write metadata into" in caplog.text
    thumbnails.embed_into_file.assert_called_once_with("song.mp3", b"thumb")


def test_inject_value_error_still_propagates(mocker):
    processor, injector, _thumbnails = make_processor(mocker)
    injector.inject.side_effect = ValueError("unsupported")

    with pytest.raises(ValueError):
        processor.process("song.mp3", make_job(), set())


def test_inject_mutagen_error_becomes_warning(mocker, caplog):
    processor, injector, thumbnails = make_processor(mocker)
    injector.inject.side_effect = MutagenError("corrupt tags")

    with caplog.at_level("WARNING"):
        processor.process("song.mp3", make_job(), set())

    assert "Cannot write metadata into" in caplog.text
    thumbnails.embed_into_file.assert_called_once_with("song.mp3", b"thumb")


def test_embed_mutagen_error_becomes_warning(mocker, caplog):
    processor, _injector, thumbnails = make_processor(mocker)
    thumbnails.embed_into_file.side_effect = MutagenError("corrupt tags")

    with caplog.at_level("WARNING"):
        processor.process("song.mp3", make_job(), set())

    assert "Cannot embed thumbnail into" in caplog.text
