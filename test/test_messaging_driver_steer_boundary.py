"""Where the TurnDriver sends a steer's one boundary when its typed event comes first.

KAS sends the typed steer event where the steer enters the turn, and the model's
inline ``[STEERING steer-<id>: ...]`` marker, when it writes one, only after the
text that answers it (``test/fixtures/acp_frames/kas/steering-live.jsonl``).
"""

from __future__ import annotations

import asyncio

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_STEER_CONSUMED, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.messaging import TransportCapabilities, TurnDriver
from kiro_crew.messaging.renderer import Renderer

_PLACEHOLDER = (
    "(No assistant response was recorded for the preceding turn. This "
    "placeholder was inserted automatically to preserve message "
    "alternation — it is not a reply the assistant produced.)"
)


class _Recorder(Renderer):
    def __init__(self) -> None:
        super().__init__(TransportCapabilities())
        self.events: list[tuple[str, str]] = []

    async def on_text_chunk(self, text):
        self.events.append(("text_chunk", text))

    async def on_thinking(self, text):
        pass

    async def on_tool_call(self, tool_call_id, title, tool_kind="", tool_purpose=""):
        pass

    async def on_prompt_choice(
        self, options, request_id, tool_title="", tool_purpose="", tool_input=""
    ):
        pass

    async def on_compaction(self, pct):
        pass

    async def on_done(self, stop_reason=""):
        pass

    async def on_steer_consumed(self, summary=""):
        self.events.append(("steer_consumed", summary))


class _Provider:
    def __init__(self, events):
        self._events = events

    async def stream(self, message):
        for ev in self._events:
            yield ev


def _run(*events: AcpEvent) -> tuple[str, list[tuple[str, str]]]:
    r = _Recorder()
    turn = [*events, AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")]
    out = asyncio.run(TurnDriver(_Provider(turn), r).run("hello"))
    return out, r.events


def _text(text: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text)


def test_a_typed_steer_event_places_the_boundary_before_a_late_marker():
    """The one boundary goes where the typed event came, so a renderer can mark
    where the new message landed, and the late marker sends none."""
    out, events = _run(
        _text("Small changes find your perfect cup."),
        AcpEvent(kind=EVENT_STEER_CONSUMED, text="put water heat at the top"),
        _text("**Water heat:** boiling for black tea."),
        _text("[STEERING steer-7e6a4a0d94314d2db: done]"),
    )
    kinds = [kind for kind, _ in events]
    assert kinds.count("steer_consumed") == 1
    at = kinds.index("steer_consumed")
    before = "".join(text for kind, text in events[:at] if kind == "text_chunk")
    after = "".join(text for kind, text in events[at:] if kind == "text_chunk")
    assert before == "Small changes find your perfect cup.\n"
    assert after.startswith("**Water heat:** boiling for black tea.")
    assert "STEERING" not in out


def test_the_line_the_quoted_marker_filter_holds_stays_ahead_of_the_boundary():
    """A line that could still be a quoted directive marker is held to its newline;
    the steer ends it, as a tool call does, so it is not moved past the boundary."""
    _, events = _run(
        _text("Intro.\n[[KIROCREW"),
        AcpEvent(kind=EVENT_STEER_CONSUMED),
        _text("After."),
    )
    kinds = [kind for kind, _ in events]
    assert kinds.count("steer_consumed") == 1
    before = "".join(text for kind, text in events[: kinds.index("steer_consumed")])
    assert before == "Intro.\n[[KIROCREW\n"


def test_a_typed_steer_before_any_text_keeps_the_placeholder_hold():
    """No text has come yet, so the boundary ends none, and the turn's first text is
    still held while it could be the backend's alternation placeholder."""
    out, events = _run(
        AcpEvent(kind=EVENT_STEER_CONSUMED, text="also check the tests"),
        _text(_PLACEHOLDER),
        _text("\n\nDone."),
    )
    assert out == "Done."
    assert events[0] == ("steer_consumed", "")
