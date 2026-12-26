"""Tests for :func:`kiro_crew.dashboard.handlers.side_queue_body.read_side_queue_body`.

Each refusal a side-queue edit can meet returns its own 400 code, and a valid body
returns the trimmed content.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.dashboard.handlers.side_queue_body import read_side_queue_body

_NO_BODY = object()


class _StubRequest:
    """Only what ``read_side_queue_body`` reads: ``body_exists`` and ``json()``."""

    def __init__(self, payload: object = _NO_BODY, *, malformed: bool = False) -> None:
        self.body_exists = payload is not _NO_BODY or malformed
        self._payload = payload
        self._malformed = malformed

    async def json(self) -> object:
        if self._malformed:
            raise json.JSONDecodeError("Expecting value", "{", 0)
        return self._payload


def _code(response: object) -> str:
    raw = response.body  # type: ignore[attr-defined]
    return json.loads(raw.decode("utf-8"))["code"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_", "code"),
    (
        (_StubRequest(), "missing_body"),
        (_StubRequest(malformed=True), "invalid_body"),
        (_StubRequest(["content"]), "invalid_body"),
        (_StubRequest({"content": 7}), "invalid_content"),
        (_StubRequest({}), "invalid_content"),
        (_StubRequest({"content": "   \n"}), "empty_content"),
        (_StubRequest({"content": "é" * 6}), "content_too_long"),
        (_StubRequest({"content": "hi \ud83d"}), "content_not_encodable"),
    ),
    ids=(
        "no-body",
        "bad-json",
        "not-object",
        "not-string",
        "absent",
        "blank",
        "too-long",
        "lone-surrogate",
    ),
)
async def test_a_refused_edit_names_its_reason(request_: _StubRequest, code: str) -> None:
    response = await read_side_queue_body(request_, max_bytes=10)  # type: ignore[arg-type]

    assert not isinstance(response, str)
    assert response.status == 400
    assert _code(response) == code


@pytest.mark.asyncio
async def test_a_valid_edit_returns_its_trimmed_content() -> None:
    request_ = _StubRequest({"content": "  é" * 3 + "  "})

    assert await read_side_queue_body(request_, max_bytes=10) == "é  é  é"  # type: ignore[arg-type]
