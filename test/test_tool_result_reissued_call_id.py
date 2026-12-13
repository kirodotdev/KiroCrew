"""A tool result is written to the rows of the call that produced it.

``tool_call_id`` names a call within one backend session, and nothing keeps it apart
from an earlier session's ids. When a session ends and the transcript stays (a reset,
a crash and respawn), the next session can issue a call an id that an earlier row
already holds. That row describes an earlier session's call: the new call's result
must not mark it done, replace its output or withdraw its read mark. Rows of one
session that share an id are one call's, and a ``session/load`` keeps the session id,
so a call with rows in two turns still gets its result on all of them.

These drive the real ``dashboard.chat_runner._run_chat`` turn loop with a fake ACP
client whose backend ``session_id`` the test sets, like ``test_tool_result_frame_final``.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_nothing_to_do_directive import _stub_state

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    AcpEvent,
)

CALL_ID = "call_1"
EARLIER_OUTPUT = "commit 1111111 first"
LATER_OUTPUT = "nothing to commit"


async def _drive(state, slot, events, monkeypatch, *, session: str = "s1") -> None:
    """One person's turn through the REAL ``_run_chat``, on backend session *session*.
    A callable in *events* runs at that point of the stream instead of yielding."""
    from kiro_crew.dashboard import chat_runner

    async def _stream(_msg):
        for ev in events:
            if callable(ev):
                ev()
                continue
            yield ev

    client = MagicMock()
    client.stream = _stream
    client.stream_command = _stream
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    client.session_id = session
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    monkeypatch.setattr(chat_runner, "_start_next_queued_turn", AsyncMock(return_value=False))
    slot.append("user", "go", "")
    try:
        await chat_runner._run_chat(
            state, slot, "go", _directive_user_origin=True, _directive_self_wake=False
        )
    finally:
        tasks = list(state._background_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


async def _reset(state, slot, *, torn_down: bool = True) -> None:
    """A switch handler's reset through ``_reset_slot_session``; the backend says whether
    it tore the session down."""
    from kiro_crew.dashboard.chat_handlers import _reset_slot_session
    from kiro_crew.dashboard.chat_utils import effective_session_key

    state.sessions.reset = AsyncMock(return_value=torn_down)
    await _reset_slot_session(state, slot, effective_session_key(slot))


def _slot(tmp_path, key: str):
    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot(key)
    slot._titled = True
    return state, slot


def _rows(slot) -> list[dict]:
    return [
        m
        for m in slot.messages
        if m.get("role") == "tool" and m.get("meta", {}).get("tool_call_id") == CALL_ID
    ]


def _call() -> AcpEvent:
    return AcpEvent(
        kind=EVENT_TOOL_CALL, tool_call_id=CALL_ID, title="Running: git status", is_shell=True
    )


def _result(output: str, *, final: bool = True) -> AcpEvent:
    if not final:
        return AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id=CALL_ID, tool_output=output)
    return AcpEvent(
        kind=EVENT_TOOL_RESULT,
        tool_call_id=CALL_ID,
        tool_output=output,
        tool_final=True,
        tool_status="completed",
    )


_END = AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


@pytest.mark.asyncio
async def test_a_new_session_reissuing_an_id_leaves_the_earlier_sessions_row(tmp_path, monkeypatch):
    state, slot = _slot(tmp_path, "reissued-id-output")
    await _drive(state, slot, [_call(), _result(EARLIER_OUTPUT), _END], monkeypatch)
    [earlier] = _rows(slot)
    await _reset(state, slot)

    # The next session issues the id again; this call appends two rows.
    await _drive(
        state, slot, [_call(), _call(), _result(LATER_OUTPUT), _END], monkeypatch, session="s2"
    )

    assert earlier["meta"].get("output") == EARLIER_OUTPUT
    fresh = [r for r in _rows(slot) if r is not earlier]
    assert len(fresh) == 2, fresh
    assert [r["meta"].get("output") for r in fresh] == [LATER_OUTPUT] * 2
    assert all(r["meta"].get("done") is True for r in fresh)


@pytest.mark.asyncio
async def test_a_session_that_ends_without_a_reset_still_leaves_the_earlier_row(
    tmp_path, monkeypatch
):
    """A crash and respawn, or idle expiry, runs no dashboard teardown: the session id
    alone tells the rows apart."""
    state, slot = _slot(tmp_path, "reissued-id-no-reset")
    await _drive(state, slot, [_call(), _result(EARLIER_OUTPUT), _END], monkeypatch)
    [earlier] = _rows(slot)

    await _drive(state, slot, [_call(), _result(LATER_OUTPUT), _END], monkeypatch, session="s2")

    assert earlier["meta"].get("output") == EARLIER_OUTPUT
    assert [r["meta"].get("output") for r in _rows(slot) if r is not earlier] == [LATER_OUTPUT]


@pytest.mark.asyncio
async def test_a_reissued_id_does_not_close_an_earlier_row_that_never_returned(
    tmp_path, monkeypatch
):
    state, slot = _slot(tmp_path, "reissued-id-done")
    # A call the reset cut off before it returned.
    await _drive(state, slot, [_call(), _END], monkeypatch)
    [earlier] = _rows(slot)
    await _reset(state, slot)

    await _drive(state, slot, [_call(), _result(LATER_OUTPUT), _END], monkeypatch, session="s2")

    assert "done" not in earlier["meta"]
    assert "output" not in earlier["meta"]
    assert [r["meta"].get("done") for r in _rows(slot) if r is not earlier] == [True]


@pytest.mark.asyncio
async def test_a_reissued_call_returning_in_a_later_turn_leaves_the_earlier_row(
    tmp_path, monkeypatch
):
    """The next session's call starts in one turn and returns in the next."""
    state, slot = _slot(tmp_path, "reissued-id-later-turn")
    await _drive(state, slot, [_call(), _result(EARLIER_OUTPUT), _END], monkeypatch)
    [earlier] = _rows(slot)
    await _reset(state, slot)

    await _drive(state, slot, [_call(), _END], monkeypatch, session="s2")
    [running] = [r for r in _rows(slot) if r is not earlier]
    await _drive(state, slot, [_result(LATER_OUTPUT), _END], monkeypatch, session="s2")

    assert earlier["meta"].get("output") == EARLIER_OUTPUT
    assert running["meta"].get("done") is True
    assert running["meta"].get("output") == LATER_OUTPUT


def _read() -> AcpEvent:
    return AcpEvent(
        kind=EVENT_TOOL_CALL,
        tool_call_id=CALL_ID,
        title="Read",
        tool_kind="read",
        read_path_arg="file_path",
    )


@pytest.mark.asyncio
async def test_a_reissued_failed_read_keeps_the_earlier_rows_read_mark(tmp_path, monkeypatch):
    state, slot = _slot(tmp_path, "reissued-id-read")
    await _drive(state, slot, [_read(), _result("# notes"), _END], monkeypatch)
    [earlier] = _rows(slot)
    assert earlier["meta"].get("read_path_arg") == "file_path"
    earlier_ts = str(earlier["ts"])
    await _reset(state, slot)

    failed = AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id=CALL_ID, tool_status="failed")
    await _drive(state, slot, [_read(), failed, _END], monkeypatch, session="s2")

    assert earlier["meta"].get("read_path_arg") == "file_path"
    fresh = [r for r in _rows(slot) if r is not earlier]
    assert fresh and all("read_path_arg" not in r["meta"] for r in fresh), fresh
    withdrawn = [
        c.args[1].get("ts")
        for c in state.broadcast_ws.call_args_list
        if c.args
        and c.args[0] == "chat_message_update"
        and "read_path_arg" in c.args[1].get("meta", {})
    ]
    assert withdrawn, "no withdrawal was sent at all, so this proves nothing"
    assert earlier_ts not in withdrawn


@pytest.mark.asyncio
async def test_a_result_with_no_row_of_its_session_still_reaches_the_rows_holding_its_id(
    tmp_path, monkeypatch
):
    """No row of the result's session holds the id, so the walk stays id-wide."""
    state, slot = _slot(tmp_path, "earlier-call-returns")
    await _drive(state, slot, [_call(), _END], monkeypatch)
    [earlier] = _rows(slot)
    await _reset(state, slot)

    await _drive(state, slot, [_result(LATER_OUTPUT), _END], monkeypatch, session="s2")

    assert earlier["meta"].get("done") is True
    assert earlier["meta"].get("output") == LATER_OUTPUT
    assert _rows(slot) == [earlier]


@pytest.mark.asyncio
async def test_a_call_with_rows_in_two_turns_gets_its_result_on_both(tmp_path, monkeypatch):
    """A call announced in one turn, where a progress frame and the text after it leave
    its row with an output and `done`, then answered in the next turn, which appends a
    second row before the final result: a background child, or a pending call a
    resumed session replays. One session, so both rows are the call's."""
    state, slot = _slot(tmp_path, "call-across-turns")
    turn_one = [
        _call(),
        _result("fetching", final=False),
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="Started it."),
        _END,
    ]
    await _drive(state, slot, turn_one, monkeypatch)
    [first] = _rows(slot)
    assert first["meta"].get("done") is True and first["meta"].get("output") == "fetching"

    await _drive(state, slot, [_call(), _result(LATER_OUTPUT), _END], monkeypatch)

    assert [r["meta"].get("output") for r in _rows(slot)] == [LATER_OUTPUT] * 2


@pytest.mark.asyncio
async def test_a_declined_reset_leaves_both_rows_the_calls(tmp_path, monkeypatch):
    """The backend kept the session, so its rows stay the call's own."""
    state, slot = _slot(tmp_path, "declined-reset")
    await _drive(state, slot, [_call(), _END], monkeypatch)
    [first] = _rows(slot)
    await _reset(state, slot, torn_down=False)

    await _drive(state, slot, [_call(), _result(LATER_OUTPUT), _END], monkeypatch)

    assert first["meta"].get("output") == LATER_OUTPUT
    assert [r["meta"].get("output") for r in _rows(slot)] == [LATER_OUTPUT] * 2


@pytest.mark.asyncio
async def test_a_resumed_session_keeps_the_rows_of_its_open_call(tmp_path, monkeypatch):
    """A reset whose successor resumes the same backend session (``session/load``, same
    id): a call still open there gets its result on its first row too."""
    state, slot = _slot(tmp_path, "resumed-session")
    await _drive(state, slot, [_call(), _END], monkeypatch)
    [first] = _rows(slot)
    await _reset(state, slot)
    await _reset(state, slot)

    await _drive(state, slot, [_call(), _result(LATER_OUTPUT), _END], monkeypatch, session="s1")

    assert first["meta"].get("output") == LATER_OUTPUT
    assert [r["meta"].get("output") for r in _rows(slot)] == [LATER_OUTPUT] * 2


@pytest.mark.asyncio
async def test_the_outgoing_sessions_late_result_and_the_next_sessions_call(tmp_path, monkeypatch):
    """The torn-down session still delivers its own call's result, then the next
    session reissues the id: each result reaches only its own session's row."""
    state, slot = _slot(tmp_path, "outgoing-late-result")
    await _drive(state, slot, [_call(), _END], monkeypatch)
    [earlier] = _rows(slot)
    await _reset(state, slot)
    await _drive(state, slot, [_result(EARLIER_OUTPUT), _END], monkeypatch, session="s1")

    await _drive(state, slot, [_call(), _result(LATER_OUTPUT), _END], monkeypatch, session="s2")

    assert earlier["meta"].get("output") == EARLIER_OUTPUT
    fresh = [r for r in _rows(slot) if r is not earlier]
    assert [r["meta"].get("output") for r in fresh] == [LATER_OUTPUT]


@pytest.mark.asyncio
async def test_a_session_with_no_result_does_not_lose_the_first_sessions_row(tmp_path, monkeypatch):
    """Session s2 ends with no tool call; s2 is then resumed and reissues s1's id."""
    state, slot = _slot(tmp_path, "three-sessions")
    await _drive(state, slot, [_call(), _result(EARLIER_OUTPUT), _END], monkeypatch)
    [earlier] = _rows(slot)
    await _reset(state, slot)
    await _drive(state, slot, [_END], monkeypatch, session="s2")
    await _reset(state, slot)

    await _drive(state, slot, [_call(), _result(LATER_OUTPUT), _END], monkeypatch, session="s2")

    assert earlier["meta"].get("output") == EARLIER_OUTPUT
    fresh = [r for r in _rows(slot) if r is not earlier]
    assert [r["meta"].get("output") for r in fresh] == [LATER_OUTPUT]


@pytest.mark.asyncio
async def test_a_row_with_no_noted_session_stays_id_wide(tmp_path, monkeypatch):
    """A row restored from disk carries no note, and a later turn does not give it one,
    so a later session's result still reaches it, as before notes existed."""
    state, slot = _slot(tmp_path, "restored-row")
    restored = slot.append(
        "tool", "\U0001f527 Running: git status", "msg msg-tool", meta={"tool_call_id": CALL_ID}
    )
    await _drive(state, slot, [_END], monkeypatch, session="s2")

    await _drive(state, slot, [_call(), _result(LATER_OUTPUT), _END], monkeypatch, session="s3")

    assert restored["meta"].get("output") == LATER_OUTPUT
    assert [r["meta"].get("output") for r in _rows(slot)] == [LATER_OUTPUT] * 2


@pytest.mark.asyncio
async def test_a_replayed_row_sharing_a_noted_rows_ts_has_no_note(tmp_path, monkeypatch):
    """A channel replay keeps its row's own ``ts``, which can equal a noted row's; the
    note is keyed by ``meta.mid``, so the replayed row stays id-wide."""
    state, slot = _slot(tmp_path, "replayed-ts")
    await _drive(state, slot, [_call(), _result(EARLIER_OUTPUT), _END], monkeypatch)
    [earlier] = _rows(slot)
    replayed = slot.append(
        "tool",
        "\U0001f527 Running: git status",
        "msg msg-tool",
        str(earlier["ts"]),
        meta={"tool_call_id": CALL_ID},
    )

    await _drive(state, slot, [_call(), _result(LATER_OUTPUT), _END], monkeypatch, session="s2")

    assert earlier["meta"].get("output") == EARLIER_OUTPUT
    assert replayed["meta"].get("output") == LATER_OUTPUT


@pytest.mark.asyncio
async def test_the_session_note_is_kept_in_memory_not_in_the_row(tmp_path, monkeypatch):
    state, slot = _slot(tmp_path, "note-in-memory")
    await _drive(state, slot, [_call(), _result(EARLIER_OUTPUT), _END], monkeypatch)
    [row] = _rows(slot)

    notes = getattr(slot, "_tool_row_sessions", None)
    assert notes is not None and set(notes) == {row["meta"]["mid"]}
    assert "s1" not in notes.values() and len(next(iter(notes.values()))) == 16
    assert "s1" not in row["meta"].values()


@pytest.mark.asyncio
async def test_a_note_goes_when_its_row_leaves_the_slot(tmp_path, monkeypatch):
    """Notes are pruned to the rows the slot still holds, so they stay bounded by it."""
    state, slot = _slot(tmp_path, "note-pruned")
    await _drive(state, slot, [_call(), _result(EARLIER_OUTPUT), _END], monkeypatch)
    [row] = _rows(slot)
    slot.messages.remove(row)

    await _drive(state, slot, [_END], monkeypatch)

    assert getattr(slot, "_tool_row_sessions", None) == {}


def _approval_row(slot):
    """The post-approval row an approval path appends for the same call, outside
    ``_on_tool_call``."""

    def _append():
        slot.append(
            "tool", "✅ Running: git status", "msg msg-tool", meta={"tool_call_id": CALL_ID}
        )

    return _append


@pytest.mark.asyncio
async def test_an_earlier_sessions_approval_row_keeps_its_output(tmp_path, monkeypatch):
    """Every tool row the turn appended is its session's, not only ``_on_tool_call``'s."""
    state, slot = _slot(tmp_path, "approval-row")
    await _drive(
        state, slot, [_call(), _approval_row(slot), _result(EARLIER_OUTPUT), _END], monkeypatch
    )
    earlier = _rows(slot)
    assert [r["meta"].get("output") for r in earlier] == [EARLIER_OUTPUT] * 2
    await _reset(state, slot)

    await _drive(state, slot, [_call(), _result(LATER_OUTPUT), _END], monkeypatch, session="s2")

    assert [r["meta"].get("output") for r in earlier] == [EARLIER_OUTPUT] * 2
    assert [r["meta"].get("output") for r in _rows(slot) if r not in earlier] == [LATER_OUTPUT]


@pytest.mark.asyncio
async def test_a_turn_with_no_result_notes_its_rows_when_it_ends(tmp_path, monkeypatch):
    """A call whose turn ended before its result still has its rows noted."""
    state, slot = _slot(tmp_path, "no-result-turn")
    await _drive(state, slot, [_call(), _approval_row(slot), _END], monkeypatch)
    earlier = _rows(slot)
    await _reset(state, slot)

    await _drive(state, slot, [_call(), _result(LATER_OUTPUT), _END], monkeypatch, session="s2")

    assert all("output" not in r["meta"] and "done" not in r["meta"] for r in earlier)


@pytest.mark.asyncio
async def test_a_row_is_noted_when_appended_before_a_stop_clears_the_session(tmp_path, monkeypatch):
    """A hard stop can clear the client's session id before the turn releases its
    session; ``_on_tool_call``'s row was noted when it was appended."""
    state, slot = _slot(tmp_path, "stop-clears-session")

    def _stop_clears_session_id():
        client, _, _ = state.sessions.get_or_create.return_value
        client.session_id = ""

    await _drive(state, slot, [_call(), _stop_clears_session_id, _END], monkeypatch)
    [earlier] = _rows(slot)
    await _reset(state, slot)

    await _drive(state, slot, [_call(), _result(LATER_OUTPUT), _END], monkeypatch, session="s2")

    assert "output" not in earlier["meta"] and "done" not in earlier["meta"]
