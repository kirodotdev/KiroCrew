"""An MCP tool result made only of images shows no base64 and redacts none.

``_mcp_content_text`` skips an image block beside text, so the row shows the
text, not the base64 (the browser screenshot op's ``inline: true``). An envelope
of ONLY image blocks has no text, and the two MCP-envelope seats in
``_build_tool_result_event`` (kiro-cli's ``rawOutput.items[].Json`` and
codex-acp's ``rawOutput.result``) fell back to serialising the whole envelope:
the base64 went through the redactor and the digest, into the row's Output tab
and the hook copy. These tests COUNT the characters the redactor is handed; no
clock is read.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from kiro_crew.acp import _dispatch
from kiro_crew.acp._dispatch import _build_tool_result_event
from kiro_crew.acp._dispatch_parts import tool_result_events

# 16 KB of synthetic base64; a real screenshot is up to the relay's inline budget.
_B64 = "iVBORw0KGgo" + "QUJD" * 4_000
_IMAGE = {"type": "image", "data": _B64, "mimeType": "image/png"}
_SMALL = {"type": "image", "data": "QUJD", "mimeType": "image/png"}
_TEXT = {"type": "text", "text": "Screenshot saved: /s/a.png"}
_LINK = {"type": "resource_link", "uri": "file:///s/a.png", "name": "a.png"}


@pytest.fixture
def redacted_chars(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The length of every text the builder hands its redactor."""
    seen: list[int] = []
    real = _dispatch._redact

    def counting(text: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append(len(text or ""))
        return real(text, *args, **kwargs)

    # Through the facade, which re-binds every owner holding the name.
    monkeypatch.setattr(_dispatch, "_redact", counting)
    return seen


def _codex(content: list, **result: Any) -> dict:
    # codex-acp's MCP result shape, as recorded in test/fixtures/acp_frames/codex/.
    envelope = {"content": content, "structuredContent": None, "_meta": None, **result}
    return {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "call_shot_1",
        "status": "completed",
        "rawOutput": {"result": envelope, "error": None},
    }


def _kiro(content: list, **result: Any) -> dict:
    # kiro-cli's rawOutput.items[].Json wrapper around the same MCP envelope.
    return {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "call_shot_2",
        "status": "completed",
        "rawOutput": {"items": [{"Json": {"content": content, **result}}]},
    }


_SEATS = pytest.mark.parametrize("build", [_codex, _kiro], ids=["codex", "kiro"])


@_SEATS
@pytest.mark.parametrize("images", [1, 2], ids=["one-image", "two-images"])
def test_an_image_only_result_shows_nothing_and_redacts_nothing(
    build: Callable[..., dict], images: int, redacted_chars: list[int]
) -> None:
    event = _build_tool_result_event(build([dict(_IMAGE) for _ in range(images)]))

    assert event is not None
    assert event.tool_status == "completed" and event.tool_final
    assert event.tool_output == ""
    assert "QUJD" not in event.hook_tool_output
    assert sum(redacted_chars) == 0, redacted_chars


@_SEATS
def test_text_beside_the_image_is_still_the_row(
    build: Callable[..., dict], redacted_chars: list[int]
) -> None:
    event = _build_tool_result_event(build([_TEXT, _IMAGE]))

    assert event is not None
    assert event.tool_output == _TEXT["text"]
    assert sum(redacted_chars) < 1_000, redacted_chars


@_SEATS
def test_structured_content_beside_the_images_is_still_serialised(
    build: Callable[..., dict],
) -> None:
    event = _build_tool_result_event(build([_SMALL], structuredContent={"width": 8}))

    assert event is not None
    assert '"width": 8' in event.tool_output


def test_an_image_beside_another_non_text_block_is_still_serialised() -> None:
    event = _build_tool_result_event(_codex([_SMALL, _LINK]))

    assert event is not None
    assert "resource_link" in event.tool_output


def test_a_codex_error_is_still_serialised() -> None:
    update = _codex([_SMALL])
    update["rawOutput"]["error"] = {"message": "tool failed"}

    event = _build_tool_result_event(update)

    assert event is not None
    assert "tool failed" in event.tool_output


def test_an_object_that_is_not_an_envelope_is_still_serialised() -> None:
    update = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "call_shot_3",
        "status": "completed",
        "rawOutput": {"result": ["not", "an", "envelope"], "error": None},
    }

    event = _build_tool_result_event(update)

    assert event is not None
    assert "envelope" in event.tool_output


def test_an_acp_image_content_block_still_shows_nothing(redacted_chars: list[int]) -> None:
    # The shape the fix copies: an image ContentBlock already yields no output.
    update = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "call_shot_4",
        "status": "completed",
        "content": [{"type": "content", "content": dict(_IMAGE)}],
    }

    event = _build_tool_result_event(update)

    assert event is not None
    assert event.tool_output == ""
    assert sum(redacted_chars) == 0, redacted_chars


def test_the_text_extractor_still_answers_none_for_images_alone() -> None:
    # The callers changed, not the extractor its other readers rely on.
    assert tool_result_events._mcp_content_text({"content": [dict(_IMAGE)]}) is None
