"""Smoke tests for core.interfaces."""

from __future__ import annotations

import inspect

import pytest

from core.interfaces import (
    IConfig,
    IDownloader,
    IMetadataInjector,
    IPostProcessor,
    IProgressReporter,
    IResolver,
    IThumbnailManager,
)


@pytest.mark.parametrize(
    "abc_cls",
    [
        IConfig,
        IDownloader,
        IMetadataInjector,
        IPostProcessor,
        IProgressReporter,
        IThumbnailManager,
    ],
)
def test_abcs_declare_abstract_methods(abc_cls: type) -> None:
    assert abc_cls.__abstractmethods__


def test_resolver_enrich_video_is_not_abstract() -> None:
    assert "enrich_video" not in IResolver.__abstractmethods__


def test_resolver_enrich_video_returns_empty_dict() -> None:
    class _StubResolver(IResolver):
        def resolve(
            self, url, mode, quality, *, video_sort=None, release_filter=None
        ):
            return []

    assert _StubResolver().enrich_video("/fake") == {}


def test_resolver_resolve_declares_release_filter() -> None:
    params = inspect.signature(IResolver.resolve).parameters
    assert params["release_filter"].default is None
