"""One Claude compaction shows as one compaction notice.

claude-agent-acp below 0.75.0 reports a compaction as text. Claude Code can send its
``compacting`` status more than once for one compaction (``@anthropic-ai/claude-agent-sdk``
0.3.232, which 0.70.0 bundles, sends it from several steps of one compaction), and
the adapter writes each status as another ``Compacting...`` chunk, then one
``\\n\\nCompacting completed.``. Each start read as a new compaction, and the dashboard
kept every notice's text beside its own compaction card: one compaction showed
``Compacting...`` five times, the card, then ``Compacting completed.``.

Section 1 drives the real ``ClaudeAcpClient._dispatch_events`` over that adapter's
frames. Section 2 runs real dashboard turns on what the client yields, live and as
saved. Section 3 is the tested 0.115.0, which reports a compaction as
``compaction_update`` frames and writes no text. Section 4 runs the same events
through the channel driver to the Telegram and Discord renderers.
"""

from __future__ import annotations

from typing import Any

import pytest
from discord_helpers import FakeClient as FakeDiscordClient
from telegram_helpers import FakeClient as FakeTelegramClient
from turn_harness import Raise, ScriptedProvider, TurnScript, run_turn

from kiro_crew.acp import client_claude_turn
from kiro_crew.acp.client import AcpClient, AcpError
from kiro_crew.acp.types import (
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_STEER_CONSUMED,
    EVENT_TEXT_CHUNK,
    STOP_REASON_CANCELLED,
    STOP_REASON_END_TURN,
    STOP_REASON_MAX_TOKENS,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_turn import stream_chunks
from kiro_crew.discord.renderer import DiscordRenderer
from kiro_crew.discord.transport import DISCORD_CAPABILITIES
from kiro_crew.messaging.driver import APPROVAL_AUTO, TurnDriver
from kiro_crew.telegram.renderer import TelegramRenderer
from kiro_crew.telegram.transport import TELEGRAM_CAPABILITIES
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

SESSION = "claude-session-notice-once"
#: The user's adapter, which writes compaction notices as text.
TEXT_RELEASE = "0.70.0"
#: The tested adapter, which reports compaction as ``compaction_update``.
TESTED_RELEASE = "0.115.0"
STARTED = "Compacting..."
COMPLETED = "\n\nCompacting completed."
BEFORE = "I'll load the review skill first."
AFTER = "Here is the review."


def _update(update: dict[str, Any]) -> JsonRpcMessage:
    return JsonRpcMessage.from_dict(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {"sessionId": SESSION, "update": update},
        }
    )


def _text(text: str, message_id: str = "") -> JsonRpcMessage:
    """A text chunk; model text names its ``messageId``, an adapter notice none."""
    update: dict[str, Any] = {
        "sessionUpdate": "agent_message_chunk",
        "content": {"type": "text", "text": text},
    }
    if message_id:
        update["messageId"] = message_id
    return _update(update)


def _tool_call(call_id: str) -> JsonRpcMessage:
    return _update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": call_id,
            "title": "Read internal websites",
            "kind": "fetch",
            "status": "pending",
        }
    )


def _native(compaction_id: str, status: str) -> JsonRpcMessage:
    return _update(
        {"sessionUpdate": "compaction_update", "compactionId": compaction_id, "status": status}
    )


def _thought(text: str) -> JsonRpcMessage:
    return _update(
        {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": text}}
    )


def _plan() -> JsonRpcMessage:
    """Claude Code's checklist, which the adapter sends as a ``plan`` update."""
    return _update(
        {
            "sessionUpdate": "plan",
            "entries": [{"content": "Run the tests", "status": "pending", "priority": "medium"}],
        }
    )


#: An automatic compaction in the middle of a turn, as claude-agent-acp 0.70.0 sends
#: it: model text, a tool call, the five ``compacting`` statuses of one compaction
#: (as the report showed), the compact boundary's usage, the ``compact_result``,
#: then the rest of the turn.
SCREENSHOT_TURN = [
    _text(BEFORE, "msg_a"),
    _tool_call("call_1"),
    *[_text(STARTED) for _ in range(5)],
    _update({"sessionUpdate": "usage_update", "used": 12000, "size": 200000}),
    _text(COMPLETED),
    _tool_call("call_2"),
    _text(AFTER, "msg_b"),
]


#: A ``/compact`` Claude Code refuses, as claude-agent-acp 0.70.0 sent it through
#: ``ClaudeAcpClient`` on a real machine: the start, the failure, then Claude Code's own
#: copy of the reason, which it writes as the command's output and the adapter forwards
#: under the SDK message (a uuid) that carried it.
REASON = "Not enough messages to compact"
FAILED_COMPACT = [
    _text(STARTED),
    _text(f"\n\nCompacting failed: {REASON}."),
    _text(f"{REASON}.", "881f0eb5-4043-4d4b-a4df-0898c8a12a10"),
]


def _client(version: str = TEXT_RELEASE) -> AcpClient:
    client = AcpClient(acp_backend=ACP_BACKEND_CLAUDE)
    client._session_id = SESSION
    client._agent_version = version
    return client


async def _turn(
    client: AcpClient, messages: list[JsonRpcMessage], *, stop_reason: str = STOP_REASON_END_TURN
) -> list[AcpEvent]:
    """Run one ``_dispatch_events`` turn over *messages*, then the prompt's answer."""
    frames: list[tuple[str, JsonRpcMessage]] = [("update", msg) for msg in messages]
    frames.append(("complete", JsonRpcMessage(id=1, result={"stopReason": stop_reason})))

    async def _fake_loop(req_id: int, timeout: float) -> Any:
        for frame in frames:
            yield frame

    client._prompt_loop = _fake_loop  # type: ignore[assignment]
    return [
        event async for event in client._dispatch_events(req_id=1, timeout=FALLBACK_TIMEOUT_SECS)
    ]


def _statuses(events: list[AcpEvent]) -> list[str]:
    return [e.text for e in events if e.kind == EVENT_COMPACTION_STATUS]


def _chunks(events: list[AcpEvent]) -> list[AcpEvent]:
    return [e for e in events if e.kind == EVENT_TEXT_CHUNK]


# ── 1. The ACP client ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_one_compaction_reports_one_start_however_often_the_cli_repeats_it() -> None:
    events = await _turn(_client(), SCREENSHOT_TURN)
    assert _statuses(events) == ["started", "completed"]


@pytest.mark.asyncio
async def test_every_notice_is_still_forwarded_and_proven_by_its_frame() -> None:
    chunks = _chunks(await _turn(_client(), SCREENSHOT_TURN))
    assert [c.text for c in chunks] == [BEFORE, *[STARTED] * 5, COMPLETED, AFTER]
    assert [(c.control_notice, c.notice_proven) for c in chunks] == [
        (False, False),
        *[(True, True)] * 6,
        (False, False),
    ]


@pytest.mark.asyncio
async def test_a_chunk_that_names_its_message_is_model_text() -> None:
    """Prose that equals a notice names its message; the adapter's notices never do."""
    events = await _turn(_client(), [_text(STARTED, "msg_a"), _text(COMPLETED, "msg_a")])
    assert _statuses(events) == []
    assert [(c.control_notice, c.notice_proven) for c in _chunks(events)] == [(False, False)] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "output",
    [_text("Still reading.", "msg_b"), _tool_call("call_2")],
    ids=["model-text", "tool-call"],
)
async def test_a_start_after_model_output_is_a_new_compaction(output: JsonRpcMessage) -> None:
    """An older CLI sends no terminal for an automatic compaction, so the second
    compaction of the turn starts while the first is still pending."""
    frames = [_text(BEFORE, "msg_a"), _text(STARTED), _text(STARTED), output, _text(STARTED)]
    events = await _turn(_client(), frames)
    # The second start is a new compaction; the turn's end settles the last one.
    assert _statuses(events) == ["started", "started", "completed"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("version", "proven"),
    [
        ("0.41.0", False),  # names no message on its text
        ("0.42.0", True),
        (TEXT_RELEASE, True),
        ("0.74.0", True),
        ("0.75.0", False),  # writes no compaction text: reports a tool call
        (TESTED_RELEASE, False),
        ("", False),  # reported no version
    ],
)
async def test_a_notice_is_proven_only_on_a_release_that_writes_it(
    version: str, proven: bool
) -> None:
    events = await _turn(_client(version), [_text(BEFORE, "msg_a"), _text(STARTED)])
    notice = _chunks(events)[-1]
    assert (notice.control_notice, notice.notice_proven) == (True, proven)


@pytest.mark.asyncio
async def test_the_copy_claude_code_writes_of_a_failure_is_proven_but_stays_text() -> None:
    """The copy is the command's own output: proven, so the dashboard leaves it out
    beside the failure's card, and no control notice, so every other consumer counts
    it as text that landed."""
    client = _client()
    events = await _turn(client, [_text("ok", "msg_a"), *FAILED_COMPACT])
    assert _statuses(events) == ["started", "failed"]
    assert [(c.control_notice, c.notice_proven) for c in _chunks(events)] == [
        (False, False),
        (True, True),
        (True, True),
        (False, True),
    ]


@pytest.mark.asyncio
async def test_an_unproven_failure_copy_does_not_prove_later_model_text() -> None:
    client = _client()
    assert type(client)._harness_text_notice is client_claude_turn._harness_text_notice
    events = await _turn(client, [*FAILED_COMPACT, _text(STARTED)])
    assert [(c.control_notice, c.notice_proven) for c in _chunks(events)] == [
        (True, False),
        (True, False),
        (False, False),
        (True, False),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "after",
    [
        [_text("Not enough context to answer.", "msg_b")],
        [_text("Reading the logs.", "msg_b"), FAILED_COMPACT[2]],
    ],
    ids=["other-text", "the-reason-after-other-text"],
)
async def test_only_the_next_chunk_can_be_the_failures_copy(after: list[JsonRpcMessage]) -> None:
    events = await _turn(_client(), [_text("ok", "msg_a"), *FAILED_COMPACT[:2], *after])
    assert [(c.control_notice, c.notice_proven) for c in _chunks(events)[3:]] == [
        (False, False)
    ] * len(after)


def _switch_model(client: AcpClient) -> None:
    client._model = "claude-other-model"


def _switch_session(client: AcpClient) -> None:
    client._session_id = "claude-session-new"


def _switch_process(client: AcpClient) -> None:
    # A respawn draws a new instance id, whatever pid the OS hands the new process.
    client._process_instance = "respawned-instance"


@pytest.mark.parametrize(
    "switch", [_switch_model, _switch_session, _switch_process], ids=["model", "session", "process"]
)
def test_a_new_model_session_or_process_proves_nothing_until_its_text_names_a_message(
    switch: Any,
) -> None:
    """Another model, a new session or a respawned adapter can reach an endpoint that
    sends no message id, so the text the old one named proves nothing there."""
    client = _client()
    assert client._harness_text_notice("ok", _text("ok", "msg_a")) is None
    switch(client)
    first = client._harness_text_notice(STARTED, _text(STARTED))
    assert first is not None and first.proven is False
    assert client._harness_text_notice("ok", _text("ok", "msg_b")) is None
    second = client._harness_text_notice(STARTED, _text(STARTED))
    assert second is not None and second.proven is True


@pytest.mark.asyncio
async def test_a_session_that_named_no_message_proves_no_notice() -> None:
    """A model endpoint that sends no message id leaves the model's text unnamed too."""
    events = await _turn(_client(), [_text(BEFORE), _text(STARTED), _text(COMPLETED)])
    assert _statuses(events) == ["started", "completed"]
    assert [(c.control_notice, c.notice_proven) for c in _chunks(events)] == [
        (False, False),
        (True, False),
        (True, False),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("terminal", "status"),
    [(COMPLETED, "completed"), (f"\n\nCompacting failed: {REASON}.", "failed")],
    ids=["completed", "failed"],
)
async def test_a_bare_compaction_terminal_is_not_proven(terminal: str, status: str) -> None:
    client = _client()
    assert type(client)._harness_text_notice is client_claude_turn._harness_text_notice
    await _turn(client, [_text("ok", "msg_a")])
    events = await _turn(client, [_text(STARTED), _text(terminal.strip())])

    assert _statuses(events) == ["started", status]
    assert [(c.control_notice, c.notice_proven) for c in _chunks(events)] == [
        (True, True),
        (True, False),
    ]


@pytest.mark.asyncio
async def test_text_after_a_bare_failure_is_no_copy_of_its_reason() -> None:
    """Claude Code's copy follows only the adapter's own failure notice, so model
    text equal to a bare failure's reason stays model text."""
    client = _client()
    assert type(client)._harness_text_notice is client_claude_turn._harness_text_notice
    await _turn(client, [_text("ok", "msg_a")])
    frames = [_text(STARTED), _text(f"Compacting failed: {REASON}."), _text(f"{REASON}.", "msg_b")]
    events = await _turn(client, frames)

    assert _chunks(events)[-1].text == f"{REASON}."
    assert [(c.control_notice, c.notice_proven) for c in _chunks(events)] == [
        (True, True),
        (True, False),
        (False, False),
    ]


# ── 2. Dashboard turns ─────────────────────────────────────────────────────────


class _ClaudeProvider(ScriptedProvider):
    """A scripted provider whose capabilities are claude's."""

    capabilities = capabilities_for(ACP_BACKEND_CLAUDE)


_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)


async def _dashboard_turn(events: list[AcpEvent], message: str = "review the doc") -> Any:
    script = [e for e in events if e.kind != EVENT_COMPLETE]
    return await run_turn(
        TurnScript(events=[*script, _DONE], provider=_ClaudeProvider, message=message)
    )


def _cards(rows: Any) -> list[str]:
    return [
        row["content"]
        for row in rows
        if row.get("role") == "assistant" and (row.get("meta") or {}).get("kind") == "compaction"
    ]


def _replies(rows: Any) -> list[str]:
    return [
        row["content"]
        for row in rows
        if row.get("role") == "assistant" and (row.get("meta") or {}).get("kind") != "compaction"
    ]


def _streamed(record: Any) -> str:
    return "".join(frame.payload["content"] for frame in record.frames("chat_chunk"))


@pytest.mark.asyncio
async def test_a_bare_compaction_terminal_reply_stays_live_and_saved() -> None:
    client = _client()
    assert type(client)._harness_text_notice is client_claude_turn._harness_text_notice
    await _turn(client, [_text("ok", "msg_a")])
    events = await _turn(client, [_text(STARTED), _text(COMPLETED.strip())])
    record = await _dashboard_turn(events)

    assert COMPLETED.strip() in _streamed(record)
    for rows in (record.history_rows, record.window):
        assert _cards(rows) == ["Conversation compacted."]
        assert _replies(rows) == [COMPLETED.strip()]


@pytest.mark.asyncio
@pytest.mark.parametrize("starts", [1, 3])
async def test_repeated_starts_without_model_text_keep_a_possible_replayed_reply(
    starts: int,
) -> None:
    """A prompt that streamed no model text may end on the reply the adapter replays
    from its result, after all of its output: the latest notice stays, as it came."""
    assert chat_runner._settle_held_before is stream_chunks._settle_held_before
    client = _client()
    await _turn(client, [_text("ok", "msg_a")])
    replayed = f"{STARTED}\n"
    events = await _turn(client, [*[_text(STARTED)] * starts, _text(replayed)])
    record = await _dashboard_turn(events)

    assert _streamed(record) == replayed
    for rows in (record.history_rows, record.window):
        assert _cards(rows) == ["Conversation compacted."]
        assert [reply.strip() for reply in _replies(rows)] == [STARTED]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "between", [[], [_text(AFTER, "msg_b")]], ids=["notice-held", "notice-dropped"]
)
async def test_a_steer_starts_a_turn_whose_result_the_adapter_may_replay(
    between: list[JsonRpcMessage],
) -> None:
    """A steer the turn takes in is the adapter's next turn, which it answers by
    replaying its result as text when that turn delivers none: model text before the
    steer cannot rule that reply out, so the latest notice after it stays."""
    assert chat_runner._settle_held_before is stream_chunks._settle_held_before
    replayed = f"{STARTED}\n"
    frames = [_text(BEFORE, "msg_a"), _text(STARTED), *between, _text(replayed)]
    events = await _turn(_client(), frames)
    at = next(i for i, e in enumerate(events) if e.kind == EVENT_TEXT_CHUNK and e.text == replayed)
    steer = AcpEvent(kind=EVENT_STEER_CONSUMED, text="check the tests too")
    record = await _dashboard_turn([*events[:at], steer, *events[at:]])

    assert _streamed(record).endswith(replayed)
    for rows in (record.history_rows, record.window):
        assert _cards(rows) == ["Conversation compacted."]
        assert "".join(_replies(rows)).rstrip().endswith(STARTED)


@pytest.mark.asyncio
async def test_a_steer_keeps_a_reply_the_turn_before_it_may_have_replayed() -> None:
    """The adapter turn a steer ends may end on its replayed result, so the latest
    notice it held stays before the next turn's text could drop it."""
    assert chat_runner._settle_held_before is stream_chunks._settle_held_before
    client = _client()
    await _turn(client, [_text("ok", "msg_a")])
    replayed = f"{STARTED}\n"
    events = await _turn(client, [_text(STARTED), _text(replayed), _text(AFTER, "msg_b")])
    at = next(i for i, e in enumerate(events) if e.kind == EVENT_TEXT_CHUNK and e.text == AFTER)
    steer = AcpEvent(kind=EVENT_STEER_CONSUMED, text="check the tests too")
    record = await _dashboard_turn([*events[:at], steer, *events[at:]])

    assert _streamed(record) == replayed + AFTER
    for rows in (record.history_rows, record.window):
        assert _cards(rows) == ["Conversation compacted."]
        assert "".join(_replies(rows)).count(STARTED) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "after", [_thought("The tests come next."), _tool_call("call_2")], ids=["thinking", "tool-call"]
)
async def test_output_after_a_notice_leaves_only_the_card_in_a_prompt_with_no_text(
    after: JsonRpcMessage,
) -> None:
    """A replayed reply comes after all of a turn's output, so a notice that thinking
    or a tool call followed is the adapter's, even in a prompt with no model text."""
    assert chat_runner._settle_held_before is stream_chunks._settle_held_before
    client = _client()
    await _turn(client, [_text("ok", "msg_a")])
    record = await _dashboard_turn(await _turn(client, [_text(STARTED), after]))

    assert "Compacting" not in _streamed(record)
    for rows in (record.history_rows, record.window):
        assert _cards(rows) == ["Conversation compacted."]
        assert "Compacting" not in "".join(_replies(rows))


@pytest.mark.asyncio
async def test_a_synthesized_end_hides_one_start_after_model_text() -> None:
    assert chat_runner._settle_held_before is stream_chunks._settle_held_before
    events = await _turn(_client(), [_text(BEFORE, "msg_a"), _text(STARTED)])
    record = await _dashboard_turn(events)

    assert _streamed(record) == BEFORE
    for rows in (record.history_rows, record.window):
        assert _cards(rows) == ["Conversation compacted."]
        assert _replies(rows) == [BEFORE]


@pytest.mark.asyncio
async def test_one_compaction_shows_one_card_live_and_saved() -> None:
    record = await _dashboard_turn(await _turn(_client(), SCREENSHOT_TURN))
    assert "Compacting" not in _streamed(record)
    live_cards = [
        f.payload["content"]
        for f in record.frames("chat_message")
        if (f.payload.get("meta") or {}).get("kind") == "compaction"
    ]
    assert live_cards == ["Conversation compacted."]
    # Saved, and what a reload is served.
    for rows in (record.history_rows, record.window):
        assert _cards(rows) == ["Conversation compacted."]
        assert _replies(rows) == [BEFORE, AFTER]


@pytest.mark.asyncio
async def test_a_failed_compaction_shows_its_reason_once() -> None:
    client = _client()
    await _turn(client, [_text("ok", "msg_a")])  # the session's earlier answer
    record = await _dashboard_turn(await _turn(client, FAILED_COMPACT), message="/compact")
    assert "Compacting" not in _streamed(record)
    assert REASON not in _streamed(record)
    assert _cards(record.history_rows) == [f"Error: Compaction failed: {REASON}"]
    assert _replies(record.history_rows) == []


@pytest.mark.asyncio
async def test_a_manual_compact_shows_one_card() -> None:
    client = _client()
    await _turn(client, [_text("ok", "msg_a")])  # the session's earlier answer
    events = await _turn(client, [_text(STARTED), _text(STARTED), _text(COMPLETED)])
    record = await _dashboard_turn(events, message="/compact")
    assert "Compacting" not in _streamed(record)
    assert _cards(record.history_rows) == ["Conversation compacted."]
    assert _replies(record.history_rows) == []


@pytest.mark.asyncio
async def test_a_hidden_notice_still_ends_the_tool_group_before_it() -> None:
    """Text after a tool call says the call finished, a notice's text included: a
    call that sent no result is closed there, before the card the scan stops at."""
    frames = [_text(BEFORE, "msg_a"), _tool_call("call_1"), _text(STARTED), _text(COMPLETED)]
    record = await _dashboard_turn(await _turn(_client(), [*frames, _text(AFTER, "msg_b")]))
    tools = [row for row in record.history_rows if row.get("role") == "tool"]
    assert [(row.get("meta") or {}).get("done") for row in tools] == [True]
    assert _cards(record.history_rows) == ["Conversation compacted."]


@pytest.mark.asyncio
async def test_a_reply_replayed_from_the_result_equal_to_a_notice_is_kept() -> None:
    """A turn the adapter answers from its result alone names no message id, so a
    reply equal to a notice is proven; no end follows it, so it still shows."""
    client = _client()
    await _turn(client, [_text("ok", "msg_a")])
    events = await _turn(client, [_text(STARTED)])
    assert [(c.control_notice, c.notice_proven) for c in _chunks(events)] == [(True, True)]
    record = await _dashboard_turn(events)
    assert STARTED in _streamed(record)
    assert STARTED in "".join(_replies(record.history_rows))


@pytest.mark.asyncio
async def test_a_held_notice_is_saved_with_the_reply_of_a_turn_that_raised() -> None:
    events = await _turn(_client(), [_text(BEFORE, "msg_a"), _text(STARTED)])
    script = [e for e in events if e.kind not in (EVENT_COMPLETE, EVENT_COMPACTION_STATUS)]
    started = next(e for e in events if e.kind == EVENT_COMPACTION_STATUS)
    record = await run_turn(
        TurnScript(
            events=[script[0], started, script[1], Raise(AcpError("Internal error", -32603))],
            provider=_ClaudeProvider,
        )
    )
    assert STARTED in "".join(_replies(record.history_rows))


@pytest.mark.asyncio
@pytest.mark.parametrize("starts", [1, 3])
@pytest.mark.parametrize(
    "after", [_text(AFTER, "msg_b"), _tool_call("call_2")], ids=["model-text", "tool-call"]
)
async def test_a_compaction_with_no_end_shows_its_card_once_output_follows(
    starts: int, after: JsonRpcMessage
) -> None:
    """An older CLI sends no end for an automatic compaction: the output after its
    notices shows they are the adapter's, and the turn's end draws the one card."""
    frames = [_text(BEFORE, "msg_a"), *[_text(STARTED)] * starts, after]
    record = await _dashboard_turn(await _turn(_client(), frames))
    assert "Compacting" not in _streamed(record)
    assert _cards(record.history_rows) == ["Conversation compacted."]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "after", [_thought("The tests come next."), _plan()], ids=["thinking", "plan"]
)
async def test_thinking_or_a_plan_after_a_notice_shows_it_is_the_adapters(
    after: JsonRpcMessage,
) -> None:
    """A reply the adapter replays from a turn's result comes after the model's last
    output, so the model's thinking or checklist after a notice shows it is not one."""
    frames = [_text(BEFORE, "msg_a"), _text(STARTED), after]
    record = await _dashboard_turn(await _turn(_client(), frames))
    assert "Compacting" not in _streamed(record)
    for rows in (record.history_rows, record.window):
        assert _cards(rows) == ["Conversation compacted."]
        assert "Compacting" not in "".join(_replies(rows))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stop", "lines", "cards"),
    [(STOP_REASON_END_TURN, 1, ["Conversation compacted."]), (STOP_REASON_CANCELLED, 2, [])],
    ids=["end-turn", "stop"],
)
@pytest.mark.parametrize(
    "between",
    [_text("The tests come next.", "msg_b"), _tool_call("call_2")],
    ids=["model-text", "tool-call"],
)
async def test_each_of_two_compactions_in_one_turn_keeps_one_sign(
    between: JsonRpcMessage, stop: str, lines: int, cards: list[str]
) -> None:
    """The client settles only a turn's last compaction, so the card the turn's end
    draws stands for that one: the one before it keeps its line, shown where the next
    one starts."""
    frames = [
        _text(BEFORE, "msg_a"),
        _text(STARTED),
        between,
        _text(STARTED),
        _text(AFTER, "msg_c"),
    ]
    events = await _turn(_client(), frames, stop_reason=stop)
    assert _statuses(events).count("started") == 2
    record = await run_turn(TurnScript(events=events, provider=_ClaudeProvider))
    assert _streamed(record).count(STARTED) == lines
    for rows in (record.history_rows, record.window):
        assert "".join(_replies(rows)).count(STARTED) == lines
        assert _cards(rows) == cards


@pytest.mark.asyncio
async def test_repeated_notices_with_no_end_at_the_turns_end_leave_only_the_card() -> None:
    frames = [_text(BEFORE, "msg_a"), _text(STARTED), _text(STARTED)]
    record = await _dashboard_turn(await _turn(_client(), frames))
    assert _streamed(record) == BEFORE
    assert _cards(record.history_rows) == ["Conversation compacted."]


@pytest.mark.asyncio
async def test_repeated_starts_hold_two_events_without_changing_rendering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held_sizes: list[int] = []
    on_text_chunk = stream_chunks._on_text_chunk
    assert chat_runner._on_text_chunk is on_text_chunk

    async def _capture_hold(turn: Any, event: Any, *args: Any, **kwargs: Any) -> Any:
        result = await on_text_chunk(turn, event, *args, **kwargs)
        held_sizes.append(len(turn._notices_held))
        return result

    monkeypatch.setattr(chat_runner, "_on_text_chunk", _capture_hold)
    frames = [_text(BEFORE, "msg_a"), *[_text(STARTED)] * 50]

    record = await _dashboard_turn(await _turn(_client(), frames))
    assert max(held_sizes) == 2
    assert _streamed(record).count(STARTED) == 0
    assert _cards(record.history_rows) == ["Conversation compacted."]

    held_sizes.clear()
    stopped = await run_turn(
        TurnScript(
            events=await _turn(_client(), frames, stop_reason=STOP_REASON_CANCELLED),
            provider=_ClaudeProvider,
        )
    )
    assert max(held_sizes) == 2
    assert _streamed(stopped).count(STARTED) == 1
    assert _cards(stopped.history_rows) == []


@pytest.mark.asyncio
async def test_a_turn_stopped_mid_compaction_keeps_one_notice_line() -> None:
    frames = [_text(BEFORE, "msg_a"), _text(STARTED), _text(STARTED)]
    events = await _turn(_client(), frames, stop_reason=STOP_REASON_CANCELLED)
    record = await _dashboard_turn(events)
    assert _streamed(record) == BEFORE + STARTED
    assert _cards(record.history_rows) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("after", "stop"),
    [
        (_text(AFTER, "msg_b"), STOP_REASON_CANCELLED),
        (_tool_call("call_2"), STOP_REASON_MAX_TOKENS),
        (_thought("The tests come next."), STOP_REASON_CANCELLED),
    ],
    ids=["text-then-stop", "tool-call-then-limit", "thinking-then-stop"],
)
async def test_a_turn_with_no_card_keeps_one_line_of_a_notice_the_output_dropped(
    after: JsonRpcMessage, stop: str
) -> None:
    """The output after a proven notice drops it, and only an ``end_turn`` draws the
    card of a compaction with no end: a turn that ends otherwise keeps its line. The
    line came before the tool call, so it says nothing of whether the call finished."""
    frames = [_text(BEFORE, "msg_a"), _text(STARTED), after]
    record = await run_turn(
        TurnScript(
            events=await _turn(_client(), frames, stop_reason=stop), provider=_ClaudeProvider
        )
    )
    assert _streamed(record).count(STARTED) == 1
    for rows in (record.history_rows, record.window):
        assert "".join(_replies(rows)).count(STARTED) == 1
        assert _cards(rows) == []
        assert not any((r.get("meta") or {}).get("done") for r in rows if r.get("role") == "tool")


@pytest.mark.asyncio
async def test_a_notice_the_output_dropped_is_saved_with_the_reply_of_a_turn_that_raised() -> None:
    frames = [_text(BEFORE, "msg_a"), _text(STARTED), _text(AFTER, "msg_b")]
    events = await _turn(_client(), frames, stop_reason=STOP_REASON_CANCELLED)
    script: list[Any] = [e for e in events if e.kind != EVENT_COMPLETE]
    record = await run_turn(
        TurnScript(
            events=[*script, Raise(AcpError("Internal error", -32603))], provider=_ClaudeProvider
        )
    )
    live = [
        f.payload["content"]
        for f in record.frames("chat_message")
        if f.payload.get("role") == "assistant"
    ]
    assert "".join(live).count(STARTED) == 1
    for rows in (record.history_rows, record.window):
        assert "".join(_replies(rows)).count(STARTED) == 1
        assert _cards(rows) == []


def _steer_before_output(events: list[AcpEvent]) -> list[AcpEvent]:
    """*events* with a steer the turn took in between the notice and the text after it."""
    at = next(i for i, e in enumerate(events) if e.kind == EVENT_TEXT_CHUNK and e.text == AFTER)
    return [
        *events[:at],
        AcpEvent(kind=EVENT_STEER_CONSUMED, text="check the tests too"),
        *events[at:],
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("frames", "stop", "edit"),
    [
        ([_text(AFTER, "msg_b"), _text(COMPLETED)], STOP_REASON_CANCELLED, None),
        ([_text(AFTER, "msg_b")], STOP_REASON_END_TURN, _steer_before_output),
    ],
    ids=["reported-end-then-stop", "steer-cut-then-end-turn"],
)
async def test_the_card_stands_for_a_notice_the_output_dropped(
    frames: list[JsonRpcMessage], stop: str, edit: Any
) -> None:
    """A compaction's reported end draws its card whatever ends the turn, and the cut
    a steer makes before the text is no turn's end: the card is the one sign."""
    events = await _turn(
        _client(), [_text(BEFORE, "msg_a"), _text(STARTED), *frames], stop_reason=stop
    )
    record = await run_turn(
        TurnScript(events=edit(events) if edit else events, provider=_ClaudeProvider)
    )
    assert "Compacting" not in _streamed(record)
    for rows in (record.history_rows, record.window):
        assert _cards(rows) == ["Conversation compacted."]
        assert "Compacting" not in "".join(_replies(rows))


@pytest.mark.asyncio
async def test_prose_equal_to_a_notice_is_kept() -> None:
    record = await _dashboard_turn(await _turn(_client(), [_text(STARTED, "msg_a")]))
    assert _replies(record.history_rows) == [STARTED]
    assert _cards(record.history_rows) == []


@pytest.mark.asyncio
async def test_a_guessed_notice_keeps_its_text() -> None:
    """With no message id on the session's text, a notice is a guess and stays shown."""
    frames = [_text(BEFORE), _text(STARTED), _text(COMPLETED), _text(AFTER)]
    record = await _dashboard_turn(await _turn(_client(), frames))
    assert STARTED in _streamed(record)
    assert _cards(record.history_rows) == ["Conversation compacted."]


# ── 3. The tested adapter ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_native_compaction_shows_one_card_and_no_text() -> None:
    frames = [
        _text(BEFORE, "msg_a"),
        _native("cmp_1", "in_progress"),
        _native("cmp_1", "in_progress"),
        _native("cmp_1", "completed"),
        _text(AFTER, "msg_b"),
    ]
    events = await _turn(_client(TESTED_RELEASE), frames)
    assert _statuses(events) == ["started", "completed"]
    record = await _dashboard_turn(events)
    assert _cards(record.history_rows) == ["Conversation compacted."]
    assert _replies(record.history_rows) == [BEFORE, AFTER]


# ── 4. The channel renderers ───────────────────────────────────────────────────


class _Replay:
    """A channel provider that streams events the real client yielded."""

    def __init__(self, events: list[AcpEvent]) -> None:
        self._events = events

    async def stream(self, message: str, **kw: Any) -> Any:
        for event in self._events:
            yield event


def _telegram() -> tuple[Any, Any]:
    client = FakeTelegramClient()
    return client, TelegramRenderer(client, 42, TELEGRAM_CAPABILITIES, session_key="telegram:1")


def _discord() -> tuple[Any, Any]:
    client = FakeDiscordClient()
    return client, DiscordRenderer(client, "chan", DISCORD_CAPABILITIES, session_key="sk")


@pytest.mark.asyncio
@pytest.mark.parametrize("bridge", [_telegram, _discord], ids=["telegram", "discord"])
async def test_a_channel_posts_one_notice_for_one_compaction(bridge: Any) -> None:
    events = await _turn(_client(), SCREENSHOT_TURN)
    client, renderer = bridge()
    driver = TurnDriver(_Replay(events), renderer, approval_mode=APPROVAL_AUTO)
    try:
        await driver.run("review the doc")
    finally:
        await renderer.close()
    sent = [text for text, *_ in client.sent]
    assert sum("Compacting context…" in text for text in sent) == 1, sent
