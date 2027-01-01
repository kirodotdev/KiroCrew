"""Nobody reads or hears kiro-cli's raw ``[STEERING steer-…]`` note.

The model writes it into its reply when a message or a refusal reached it in the middle of a turn.
The chat draws it as a chip and keeps it in the stored row, so every other place that shows or
speaks a stored or streamed reply has to leave it out.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import cli_chat, subagent_persistence
from kiro_crew.acp.client import _TOOL_INTERRUPTED_MARKER
from kiro_crew.dashboard import chat_history_search, crew_api_chat_items, ws_side_frames
from kiro_crew.dashboard.chat_persistence import _build_message_entry
from kiro_crew.dashboard.handlers.sessions import message_hits, message_query
from kiro_crew.dashboard.messaging_api import run_views
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.eventlog_hooks import member_message_payload
from kiro_crew.history import ConversationLog
from kiro_crew.llm_helpers import stream_and_collect
from kiro_crew.messaging.steer_ack import strip_steering_acks
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_MODEL_FALLBACK,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    LLMEvent,
)
from kiro_crew.security import redact, redact_exfiltration_urls_then_credentials
from kiro_crew.subagent_parts import run_output
from kiro_crew.voice_reply import split_sentences, strip_markdown, text_to_ssml
from kiro_crew.workflows import store

#: The end of a reply from a routine's run whose call waited for an approval.
ANSWER = "The add step is waiting for your approval. Nothing else is left to do."
NOTE = (
    "[STEERING steer-398b321a-aabf-49a2-83af-efb6f33eac0f: I did not repeat the call or look for "
    "another route. See [the card](https://example.com/c), so I ended the turn.]"
)
REPLY = f"{ANSWER}\n\n{NOTE}"
NOTICE = _TOOL_INTERRUPTED_MARKER
LONG = "[Steering wheel left, " + "then right, " * 1500
#: How the backend cut such a note in a recorded turn (``acp_frames/kiro/steering-live.jsonl``).
CHUNKS = [ANSWER, "\n\n[ST", "EERING steer-398b", "321a: I did not", " repeat the call.]"]


def test_a_spoken_reply_does_not_read_the_note() -> None:
    assert strip_markdown(REPLY) == ANSWER
    assert " ".join(split_sentences(REPLY)) == ANSWER
    assert strip_markdown(NOTE) == ""


@pytest.mark.parametrize(
    ("head", "tail"),
    [
        ("xoxb-" + "123456789012-12", "34567890123-aB3dE5gH7jK9mN1pQ3sT5vW7"),
        ("ghp_" + "aB3dE5gH", "7jK9mN1pQ3sT5vW7yZ2bC416FMO7"),
        ("aws_secret_access_key = wJalrXUtn", "FEMI/K7MDENG/bPxRfiCYq3Zt8LmNpQ"),
        ("password = ", "hunter2ter2xQ"),
        ("https://me:hun", "ter2ter2ter2@example.com/x"),
    ],
)
def test_a_credential_that_a_note_stands_inside_is_covered_before_the_note_leaves(
    head: str, tail: str
) -> None:
    secret = tail.split("@")[0]
    for note in ("[STEERING steer-1a: ok]", NOTE):
        text = redact(f"Use this: {head}{note}{tail} now. Then stop. {NOTE}")
        said = strip_steering_acks(text)
        assert secret not in said and "[REDACTED: credential]" in said
        assert said.startswith("Use this: ") and said.strip().endswith("now. Then stop.")
        assert text.endswith(NOTE)  # a note beside it stays, for the chat's chip
        assert secret not in text_to_ssml(f"Use this: {head}{note}{tail} now.")
    assert redact(REPLY) == REPLY


def _saved_reply(text: str) -> str:
    entry = _build_message_entry({"role": "assistant", "content": text})
    assert entry is not None
    return entry["content"]


def _side_answer(text: str) -> str:
    sent: list[dict[str, str]] = []
    state = SimpleNamespace(broadcast_ws_owners=lambda _event, payload: sent.append(payload))
    ws_side_frames.broadcast_side_result(
        state, slot_key="s", run_id="r", role="assistant", content=text
    )
    return sent[0]["content"]


#: Each masks a text in its own steps; :func:`redact` is the one that takes a single step.
MASKS: dict[str, Callable[[str], str]] = {
    "subagent result": run_views._redact,
    "subagent record": lambda text: subagent_persistence._redact_then_clamp(text, 4096),
    "subagent live text": run_output._redact,
    "crew API": crew_api_chat_items._redacted,
    "saved reply": _saved_reply,
    "side question": _side_answer,
    "workflow record": store._redact,
    "read aloud": text_to_ssml,
    "both steps in one call": redact_exfiltration_urls_then_credentials,
    "one step": redact,
}


@pytest.mark.parametrize(
    ("url", "secret"),
    [
        ("https://example.com/in?user=bo&password=%s", "hunter2ter2xQ"),
        ("https://example.com/cb#access_token=%s", "aB3dE5gH7jK9mN1pQ3sT5vW7yZ2bC4dF6gH8jK0m"),
        ("https://hooks.slack.com/services/T0A1B2C3D/B0A1B2C3D/%s", "aB3dE5gH7jK9mN1pQ3sT5vW7"),
    ],
)
@pytest.mark.parametrize("mask", MASKS.values(), ids=MASKS.keys())
def test_a_url_a_note_stands_in_shows_no_credential_once_the_note_is_out(
    mask: Callable[[str], str], url: str, secret: str
) -> None:
    link = url % secret
    for at in range(len(link) + 1):
        shown = strip_steering_acks(mask(f"See {link[:at]}[STEERING steer-1a: ok]{link[at:]} now."))
        assert secret not in shown, (at, shown)


def test_the_history_search_neither_shows_nor_finds_the_note() -> None:
    row = chat_history_search._read_row({"role": "assistant", "content": REPLY})
    assert row is not None and row.shown.strip() == ANSWER
    assert "STEERING" not in row.match and row.links == []
    note = "[STEERING steer-1: Looked at ![the chart](/tmp/chart.png).]"
    row = chat_history_search._read_row({"role": "assistant", "content": f"{ANSWER} {note}"})
    assert row is not None and row.images == [] and "chart" not in row.match
    messages = [{"role": "assistant", "content": REPLY}, {"role": "user", "content": NOTE}]
    roles = frozenset({"assistant", "user"})
    hits, _ = message_hits(messages, message_query("approval"), roles, None)
    assert [hit["snippet"].strip() for hit in hits] == [ANSWER]
    # What a person wrote is theirs.
    hits, _ = message_hits(messages, message_query("STEERING"), roles, None)
    assert [hit["index"] for hit in hits] == [1]


class _Turn:
    def __init__(self, events: list[LLMEvent]) -> None:
        self._events = events

    async def stream(self, _message: str, **_kw: object) -> AsyncIterator[LLMEvent]:
        for event in self._events:
            yield event


NAMED = {
    "tool": LLMEvent(kind=EVENT_TOOL_CALL, text=""),
    "end": LLMEvent(kind=EVENT_COMPLETE, text=""),
    "refused": LLMEvent(
        kind=EVENT_MODEL_FALLBACK,
        model_fallback=SimpleNamespace(promoted=False, cause="refused", notice=""),  # type: ignore[arg-type]
    ),
    "unavailable": LLMEvent(
        kind=EVENT_MODEL_FALLBACK,
        model_fallback=SimpleNamespace(promoted=False, cause="unavailable", notice=""),  # type: ignore[arg-type]
    ),
}


def _events(parts: list[str]) -> list[LLMEvent]:
    """*parts* as text chunks, or the event a name in :data:`NAMED` stands for."""
    return [NAMED.get(part) or LLMEvent(kind=EVENT_TEXT_CHUNK, text=part) for part in parts]


@pytest.mark.asyncio
async def test_the_command_line_does_not_print_the_note() -> None:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        await cli_chat._send_and_print(_Turn(_events([*CHUNKS, "end"])), "q")  # type: ignore[arg-type]
    assert out.getvalue().strip() == ANSWER


@pytest.mark.parametrize("shown", ["Use items[", "JSON:\n["])
@pytest.mark.asyncio
async def test_the_command_line_prints_a_last_bracket_when_the_turn_is_stopped(
    capsys: pytest.CaptureFixture[str], shown: str
) -> None:
    class _Stopped(_Turn):
        async def stream(self, message: str, **kw: object) -> AsyncIterator[LLMEvent]:
            async for event in super().stream(message, **kw):
                yield event
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await cli_chat._send_and_print(_Stopped(_events([shown])), "q")  # type: ignore[arg-type]
    assert capsys.readouterr().out == shown


@pytest.mark.parametrize(
    ("parts", "shown"),
    [
        ([*CHUNKS, " Bye.", "end"], [ANSWER, "\n\n", " Bye.", "end"]),
        (["see [ST", "ART] here", "end"], ["see ", "[START] here", "end"]),
        (["a [STEERING wheel", "tool", "b", "end"], ["a [STEERING wheel", "tool", "b", "end"]),
        (["a [STEERING steer-1: [x](y)", "tool", "b"], ["a ", "(y)", "tool", "b"]),
        (["a [STEERING steer-1: cut"], ["a "]),
        (["The key is [", "end"], ["The key is ", "[", "end"]),
        (["Type [STEER"], ["Type ", "[STEER"]),
        (["a [STEERING steer-1: I", "refused", "The answer."], ["a ", "refused", "The answer."]),
        (["a [STEERING steer-1: I", NOTICE, "end"], ["a ", NOTICE, "end"]),
        (["a [", NOTICE, "end"], ["a ", "[", NOTICE, "end"]),
        ([LONG, "end"], [LONG, "end"]),
    ],
    ids=[
        "a note",
        "a bracket",
        "prose",
        "never balanced",
        "the turn ends in it",
        "a last bracket",
        "a last word",
        "another model takes over",
        "the backend reports a stopped tool",
        "a last bracket before that report",
        "long prose in one piece",
    ],
)
@pytest.mark.asyncio
async def test_a_streamed_turn_loses_only_the_notes(parts: list[str], shown: list[str]) -> None:
    from kiro_crew.messaging.driver import drop_steering_acks

    names = {id(event): name for name, event in NAMED.items()}
    out = [e async for e in drop_steering_acks(_Turn(_events(parts)).stream(""))]
    assert [names.get(id(e), e.text) for e in out] == shown


@pytest.mark.asyncio
async def test_a_collected_turn_loses_a_whole_note_that_quotes_choices() -> None:
    turn = _Turn(_events(["Done. [STEERING steer-1: I offered [OPTIONS: Retry | Skip]]", "end"]))
    assert await stream_and_collect(turn, "q") == "Done. "  # type: ignore[arg-type]


@pytest.mark.parametrize("cut", ["", ": I looked at [it](x.md) and"])
@pytest.mark.parametrize(
    ("then", "kept"),
    [
        ([NOTICE], NOTICE),
        (["unavailable", "The list lacks its last ] here."], "The list lacks its last ] here."),
        (["tool", "See [the report](r.md)."], "\n\nSee [the report](r.md)."),
    ],
    ids=["the backend's report", "another model's answer", "text after a tool call"],
)
@pytest.mark.asyncio
async def test_a_collected_turn_keeps_what_follows_a_note_that_was_cut(
    cut: str, then: list[str], kept: str
) -> None:
    turn = _Turn(_events([f"Looking. [STEERING steer-1{cut}", *then, "end"]))
    said = await stream_and_collect(turn, "q")  # type: ignore[arg-type]
    assert said.startswith("Looking. ") and said.endswith(kept)
    assert "STEERING" not in said


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("Done.\n\n[STEERING steer-398b", "Done.\n\n"),
        ("Done.\n\n[STEERING steer-", "Done.\n\n"),
        ("Done.\n\n[steering steer-398b: I did", "Done.\n\n"),
        ("a [STEERING steer-1: opened [PR\nThe rest.", "a \nThe rest."),
        ("a [STEERING steer-1: opened\rThe rest.", "a \rThe rest."),
        ("a [STEERING steer-1: ok] b [STEERING steer-2: cu", "a  b "),
    ],
)
def test_a_note_the_turn_was_stopped_in_goes_to_the_end_of_its_line(text: str, kept: str) -> None:
    """Stop, or a lost connection, can end the reply inside it, and it stays that way."""
    assert strip_steering_acks(text) == kept


@pytest.mark.parametrize(
    "prose",
    ["[", "[STEER", "see [STEERING", "the [STEERING steer-1 form", "a [STEERING steer- and an id"],
)
def test_text_that_only_looks_like_the_start_of_a_note_stays(prose: str) -> None:
    assert strip_steering_acks(prose) == prose


@pytest.mark.parametrize(
    ("role", "shown"),
    [("assistant", "Done."), ("user", "Done. [STEERING steer-398b: I stopped")],
)
def test_a_chat_line_drops_a_note_left_open_only_from_a_reply(
    tmp_path: Path, role: str, shown: str
) -> None:
    """A person can paste such a note; the sidebar and the crew list still quote that message."""
    text = "Done.\n\n[STEERING steer-398b: I stopped"
    slot = _ChatSlot("k")
    slot.messages.append({"role": role, "content": text})
    log = ConversationLog(base_dir=tmp_path)
    log.append("k", role, text)
    assert slot.to_dict()["last_message"] == shown
    assert log.last_speech_info("k")[0] == shown
    assert member_message_payload(role, text, None, 1.0, sanitize=str)["preview"] == shown
