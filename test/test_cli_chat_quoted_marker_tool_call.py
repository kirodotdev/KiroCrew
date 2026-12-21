"""``kirocrew chat`` drops a directive marker the model quotes just before its next tool call.

A directive tool's result ends in a ``[[KIROCREW_SESSION_DIRECTIVE]]`` marker with no
newline after it, so a reply that repeats the result and then calls another tool leaves
the marker as the held, unfinished line. The text after the call usually opens with no
newline, so unless the call ends the held line the two run together: the line does not
read as a marker, and the protocol JSON is printed and handed to ``--json``. The channel
``TurnDriver`` ends the line at a tool call; these tests drive the real
``cli_chat._send_and_print`` in both output modes.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace

import pytest

from kiro_crew import cli_chat, session_directive
from kiro_crew.cli_chat_result import ChatResult
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_MODEL_FALLBACK,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    LLMEvent,
)

_RESULT = session_directive.encode("chat_rename", {"title": "Q3 plan"}, "Renamed the chat.")
# Not a directive: held to the end of its line all the same, and shown as written.
_KEPT = f"{session_directive.SENTINEL} is the tag."


def _turn(before_call: str, after_call: str) -> list[LLMEvent]:
    return [
        LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done:\n"),
        LLMEvent(kind=EVENT_TEXT_CHUNK, text=before_call),
        LLMEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="Reading notes.md"),
        LLMEvent(kind=EVENT_TEXT_CHUNK, text=after_call),
        LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
    ]


class _Scripted:
    def __init__(self, events: list[LLMEvent]) -> None:
        self._events = events

    async def stream(self, message: str, **_kw) -> AsyncIterator[LLMEvent]:
        for event in self._events:
            yield event


async def _shown(events: list[LLMEvent], mode: str, capsys) -> str:
    result = ChatResult() if mode == "json" else None
    await cli_chat._send_and_print(_Scripted(events), "q", result=result)  # type: ignore[arg-type]
    printed = capsys.readouterr().out
    return printed if result is None else "".join(result.parts)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["plain", "json"])
async def test_marker_quoted_before_a_tool_call_is_not_shown(capsys, mode):
    shown = await _shown(_turn(_RESULT, "The notes list three goals."), mode, capsys)
    assert session_directive.SENTINEL not in shown
    assert shown.rstrip("\n") == "Done:\nRenamed the chat.\nThe notes list three goals."


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["plain", "json"])
@pytest.mark.parametrize(
    ("before_call", "after_call"),
    [
        ("Looking.", "Found it."),  # ordinary text runs on into the next, as streamed
        ("[docs](https://x.y)", " Found it."),  # a link line is never held past its '[d'
        (_KEPT, "Found it."),  # a held line that is not a marker is kept, in place
    ],
    ids=["prose", "link", "held-kept"],
)
async def test_other_text_around_a_tool_call_reads_as_it_streamed(
    capsys, mode, before_call, after_call
):
    shown = await _shown(_turn(before_call, after_call), mode, capsys)
    expected = "Done:\n" + session_directive.strip_quoted_markers(before_call + after_call)
    assert shown.rstrip("\n") == expected.rstrip("\n")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["plain", "json"])
async def test_marker_whose_line_a_newline_after_the_call_ends_stays_dropped(capsys, mode):
    """Dropped whether or not the call ends the line. Ended at the call, the newline then
    opens a blank line, as the channel driver shows it; only the blank line count may
    differ."""
    shown = await _shown(_turn(_RESULT, "\nNext."), mode, capsys)
    assert session_directive.SENTINEL not in shown
    assert [line for line in shown.split("\n") if line] == ["Done:", "Renamed the chat.", "Next."]


def _refused_after_call(before_call: str) -> list[LLMEvent]:
    """The model after the call is refused; the hop cuts its text back to the call."""
    hop = SimpleNamespace(promoted=False, cause="refused")
    events = _turn(before_call, "refused words")
    return [
        *events[:-1],
        LLMEvent(kind=EVENT_MODEL_FALLBACK, model_fallback=hop),
        LLMEvent(kind=EVENT_TEXT_CHUNK, text="The notes list three goals."),
        events[-1],
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("before_call", "expected"),
    [
        (_RESULT, "Done:\nRenamed the chat.\nThe notes list three goals."),
        (_KEPT, f"Done:\n{_KEPT}The notes list three goals."),  # kept and joined, as streamed
    ],
    ids=["marker-dropped", "held-kept"],
)
async def test_json_text_rebuilt_after_a_refusal_hop_ends_the_line_at_the_call(
    capsys, before_call, expected
):
    """``--json`` rebuilds its text when a hop cuts the refused model's words back to
    the last tool call; that rebuilt text ends where the call ended the line."""
    assert await _shown(_refused_after_call(before_call), "json", capsys) == expected
