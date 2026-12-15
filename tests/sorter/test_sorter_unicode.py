"""Tests for NFKC folding of on-disk names in sorter."""

from __future__ import annotations

from core.models import DownloadJob, DownloadMode
from sorter.sorter import Sorter


def make_config(mocker, **values):
    config = mocker.Mock()
    config.get.side_effect = (
        lambda key, default=None: values.get(key, default)
    )
    return config


def make_job(title):
    return DownloadJob(
        url="https://example.com/a",
        mode=DownloadMode.AUDIO,
        title=title,
    )


def _math_bold_italic(text: str) -> str:
    """Render ASCII capitals as Mathematical Sans-Serif Bold Italic."""
    return "".join(
        chr(0x1D63C + ord(char) - ord("A")) if "A" <= char <= "Z" else char
        for char in text
    )


def test_fold_collapses_math_alphanumerics_then_escapes(mocker):
    sorter = Sorter(make_config(mocker, download_folder="dl"))
    title = _math_bold_italic("HEAVENLY") + " \uff5c edit"
    resolved = sorter.resolve(make_job(title))
    # NFKC turns the fullwidth bar into "|", the forbidden-char
    # map escapes it back to the fullwidth form.
    assert resolved.filename_template == "HEAVENLY \uff5c edit.mp3"


def test_fold_keeps_escaped_separator_stable(mocker):
    sorter = Sorter(make_config(mocker, download_folder="dl"))
    resolved = sorter.resolve(make_job("A\uff1aB"))
    assert resolved.filename_template == "A\uff1aB.mp3"


def test_fold_disabled_keeps_original_glyphs(mocker):
    sorter = Sorter(
        make_config(
            mocker, download_folder="dl", filenames_force_unicode=False
        )
    )
    title = _math_bold_italic("HEAVENLY")
    resolved = sorter.resolve(make_job(title))
    assert resolved.filename_template == f"{title}.mp3"
