"""Tests for infra.ytdlp_cli."""

from __future__ import annotations

import os

import pytest

from core.interfaces import IConfig
from core.models import DownloadMode
from infra import ytdlp_cli
from infra.binaries import binary_name


def make_config(mocker, **values):
    config = mocker.Mock(spec=IConfig)
    config.get.side_effect = (
        lambda key, default=None: values.get(key, default)
    )
    return config


# -------------------------------------------------- node_available
def test_node_available_true(tmp_path):
    (tmp_path / binary_name("node")).write_text("")
    assert ytdlp_cli.node_available(tmp_path) is True


def test_node_available_false(tmp_path):
    assert ytdlp_cli.node_available(tmp_path) is False


# ------------------------------------------------------- base_args
def test_base_args_without_node(tmp_path):
    assert ytdlp_cli.base_args(tmp_path) == [
        "--remote-components",
        "ejs:npm",
    ]


def test_base_args_with_node(tmp_path):
    (tmp_path / binary_name("node")).write_text("")
    assert ytdlp_cli.base_args(tmp_path) == [
        "--remote-components",
        "ejs:npm",
        "--js-runtime",
        "node",
    ]


def test_base_args_injected_probe_true(tmp_path):
    assert ytdlp_cli.base_args(
        tmp_path, node_available=lambda: True
    ) == [
        "--remote-components",
        "ejs:npm",
        "--js-runtime",
        "node",
    ]


def test_base_args_injected_probe_false(tmp_path):
    (tmp_path / binary_name("node")).write_text("")
    assert ytdlp_cli.base_args(
        tmp_path, node_available=lambda: False
    ) == ["--remote-components", "ejs:npm"]


# ----------------------------------------------------- client_args
def test_client_args_without_config():
    assert ytdlp_cli.client_args(None) == [
        "--extractor-args",
        "youtube:player_client=default",
    ]


def test_client_args_custom_default():
    assert ytdlp_cli.client_args(None, default="android") == [
        "--extractor-args",
        "youtube:player_client=android",
    ]


@pytest.mark.parametrize(
    "values,mode,expected",
    [
        ({}, None, "default"),
        ({}, DownloadMode.AUDIO, "default"),
        ({"youtube_client": "android"}, None, "android"),
        (
            {"youtube_client": "android"},
            DownloadMode.AUDIO,
            "android",
        ),
        ({"youtube_audio_client": "x"}, DownloadMode.AUDIO, "x"),
        (
            {"youtube_client": "android"},
            DownloadMode.VIDEO,
            "android",
        ),
        (
            {"youtube_audio_client": "x"},
            DownloadMode.VIDEO,
            "default",
        ),
        (
            {"youtube_video_client": "vid"},
            DownloadMode.VIDEO,
            "vid",
        ),
        (
            {"youtube_audio_client": ""},
            DownloadMode.AUDIO,
            "default",
        ),
    ],
)
def test_client_args(mocker, values, mode, expected):
    config = make_config(mocker, **values)
    assert ytdlp_cli.client_args(config, mode) == [
        "--extractor-args",
        f"youtube:player_client={expected}",
    ]


# ----------------------------------------------------- cookie_args
def test_cookie_args_none():
    assert ytdlp_cli.cookie_args(None) == []


@pytest.mark.parametrize(
    "values,expected",
    [
        ({}, []),
        ({"ytdlp_cookies_source": "browser"}, []),
        (
            {
                "ytdlp_cookies_source": "browser",
                "ytdlp_cookies_browser": "",
            },
            [],
        ),
        (
            {
                "ytdlp_cookies_source": "browser",
                "ytdlp_cookies_browser": "firefox",
            },
            ["--cookies-from-browser", "firefox"],
        ),
        ({"ytdlp_cookies_source": "file"}, []),
        (
            {
                "ytdlp_cookies_source": "file",
                "ytdlp_cookies_file": "/tmp/c.txt",
            },
            ["--cookies", "/tmp/c.txt"],
        ),
        (
            {
                "ytdlp_cookies_source": "invalid",
                "ytdlp_cookies_browser": "firefox",
            },
            [],
        ),
    ],
)
def test_cookie_args(mocker, values, expected):
    config = make_config(mocker, **values)
    assert ytdlp_cli.cookie_args(config) == expected


# ------------------------------------------- cookies_source_missing
@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({}, True),
        ({"ytdlp_cookies_source": ""}, True),
        ({"ytdlp_cookies_source": "   "}, True),
        ({"ytdlp_cookies_source": "browser"}, False),
        (
            {
                "ytdlp_cookies_source": "browser",
                "ytdlp_cookies_browser": "firefox",
            },
            False,
        ),
        (
            {
                "ytdlp_cookies_source": "file",
                "ytdlp_cookies_file": "/tmp/c.txt",
            },
            False,
        ),
        ({"ytdlp_cookies_source": "invalid"}, False),
    ],
)
def test_cookies_source_missing(mocker, values, expected):
    config = make_config(mocker, **values)
    assert ytdlp_cli.cookies_source_missing(config) is expected


def test_cookies_source_missing_none_config():
    assert ytdlp_cli.cookies_source_missing(None) is False


# ------------------------------------------------------------ env
def test_env_utf8_flags(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONUTF8", "0")
    monkeypatch.setenv("PYTHONIOENCODING", "latin-1")
    result = ytdlp_cli.env(tmp_path)
    assert result["PYTHONUTF8"] == "1"
    assert result["PYTHONIOENCODING"] == "utf-8"
    assert result["PATH"].startswith(
        str(tmp_path) + os.pathsep
    )


def test_env_path_only(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    result = ytdlp_cli.env(tmp_path, utf8=False)
    assert "PYTHONUTF8" not in result
    assert "PYTHONIOENCODING" not in result
    assert result["PATH"].startswith(
        str(tmp_path) + os.pathsep
    )
