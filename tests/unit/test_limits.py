"""Usage-limit helpers: retry-after extraction and rate-limit sniffing."""

from __future__ import annotations

import pytest

from codex_orchestrator.codex.limits import (
    extract_retry_after_seconds,
    looks_like_rate_limit,
    parse_json_error_body,
)


class _FakeResponse:
    headers = {"retry-after": "42"}  # noqa: RUF012 - fixed test fixture


class _FakeError(Exception):
    def __init__(self, message, response=None, body=None):
        super().__init__(message)
        self.response = response
        self.body = body


def test_numeric_attribute_wins() -> None:
    assert extract_retry_after_seconds(_FakeError("x")) is None

    class WithAttr(_FakeError):
        retry_after = 12.5

    assert extract_retry_after_seconds(WithAttr("x")) == 12.5


def test_header_style_extraction() -> None:
    assert extract_retry_after_seconds(_FakeError("x", response=_FakeResponse())) == 42.0


@pytest.mark.parametrize(
    "message, expected",
    [
        ("Error 429: Too Many Requests, retry after 30 seconds", 30.0),
        ("rate limited; retry_after=7", 7.0),
        (" quota exceeded ", None),
    ],
)
def test_text_extraction(message, expected) -> None:
    assert extract_retry_after_seconds(_FakeError(message)) == expected


def test_json_body_extraction() -> None:
    error = _FakeError("boom", body={"retry_after": 90})
    assert extract_retry_after_seconds(error) == 90.0


@pytest.mark.parametrize(
    "message, expected",
    [
        ("HTTP 429 Too Many Requests", True),
        ("rate limit reached", True),
        ("quota exceeded for model", True),
        ("connection refused", False),
    ],
)
def test_rate_limit_sniffing(message, expected) -> None:
    assert looks_like_rate_limit(_FakeError(message)) is expected


def test_parse_json_error_body() -> None:
    assert parse_json_error_body('{"error": "nope"}') == {"error": "nope"}
    assert parse_json_error_body("plain text") == {}