"""Pin English-only user-facing strings in shipped modules."""

from __future__ import annotations

import io
import tokenize
from pathlib import Path

import pytest

_MODULES = (
    "server/app.py",
    "server/task_runner.py",
    "infra/progress.py",
    "infra/config.py",
    "infra/windows_notify.py",
    "resolvers/ytmusic_client.py",
    "resolvers/ytmusic_resolver.py",
    "main.py",
)

def _has_cyrillic(text: str) -> bool:
    return any(0x0400 <= ord(ch) <= 0x04FF for ch in text)


def _string_literals(path: Path) -> list[str]:
    source = path.read_text(encoding="utf-8")
    tokens = tokenize.generate_tokens(io.StringIO(source).readline)
    return [
        token.string
        for token in tokens
        if token.type == tokenize.STRING
    ]


@pytest.mark.parametrize("module", _MODULES)
def test_ui_modules_have_no_cyrillic_literals(module):
    offenders = [
        literal
        for literal in _string_literals(Path(module))
        if _has_cyrillic(literal)
    ]
    assert offenders == []
