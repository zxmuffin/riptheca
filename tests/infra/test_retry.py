from __future__ import annotations

import socket
import urllib.error

import pytest

import infra.retry as retry_module
from infra.retry import is_transient_http, retry_call


def test_success_first_attempt():
    calls: list[int] = []

    def func():
        calls.append(1)
        return "ok"

    assert retry_call(func, sleep=lambda delay: None) == "ok"
    assert len(calls) == 1


def test_two_failures_then_success():
    calls: list[int] = []
    delays: list[float] = []

    def func():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("boom")
        return "ok"

    assert (
        retry_call(
            func, attempts=3, sleep=delays.append, retry_if=lambda _: True
        )
        == "ok"
    )
    assert len(calls) == 3
    assert delays == [0.5, 1.0]


def test_all_attempts_fail_raises_last():
    with pytest.raises(ValueError, match="nope"):
        retry_call(
            lambda: (_ for _ in ()).throw(ValueError("nope")),
            attempts=3,
            sleep=lambda delay: None,
        )


def test_default_retry_if_skips_deterministic():
    calls: list[int] = []

    def func():
        calls.append(1)
        raise ValueError("deterministic")

    with pytest.raises(ValueError, match="deterministic"):
        retry_call(func, attempts=3, sleep=lambda _: None)
    assert len(calls) == 1


def test_default_retry_if_retries_transient():
    calls: list[int] = []

    def func():
        calls.append(1)
        if len(calls) < 3:
            raise socket.timeout()
        return "ok"

    assert retry_call(func, attempts=3, sleep=lambda _: None) == "ok"
    assert len(calls) == 3


def test_attempts_below_one_raises():
    with pytest.raises(ValueError, match="attempts must be >= 1"):
        retry_call(lambda: 1, attempts=0)


def test_default_sleep_uses_time_sleep(mocker):
    sleep_calls: list[float] = []
    mocker.patch.object(retry_module.time, "sleep", side_effect=sleep_calls.append)
    calls: list[int] = []

    def func():
        calls.append(1)
        if len(calls) < 2:
            raise RuntimeError("x")
        return 42

    assert retry_call(func, attempts=2, retry_if=lambda _: True) == 42
    assert sleep_calls == [0.5]


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("u", code, "msg", None, None)


def test_is_transient_http_statuses():
    for code in (408, 425, 429, 500, 502, 503, 504):
        assert is_transient_http(_http_error(code)) is True
    for code in (400, 403, 404):
        assert is_transient_http(_http_error(code)) is False


def test_is_transient_http_urlerror_and_timeouts():
    assert is_transient_http(urllib.error.URLError("net")) is True
    assert is_transient_http(socket.timeout()) is True
    assert is_transient_http(TimeoutError()) is True
    assert is_transient_http(ConnectionError()) is True
    assert is_transient_http(ValueError()) is False


def test_retry_call_retry_if_skips_non_transient(mocker):
    func = mocker.Mock(side_effect=ValueError("x"))
    with pytest.raises(ValueError):
        retry_call(
            func,
            attempts=3,
            retry_if=is_transient_http,
            sleep=lambda _: None,
        )
    assert func.call_count == 1


def test_retry_call_retry_if_retries_transient(mocker):
    func = mocker.Mock(
        side_effect=[_http_error(504), _http_error(504), "ok"]
    )
    assert retry_call(
        func,
        attempts=3,
        retry_if=is_transient_http,
        sleep=lambda _: None,
    ) == "ok"
    assert func.call_count == 3
