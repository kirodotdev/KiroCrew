"""A background Agent's card and its Stop, past the end of the turn that drew it, on claude.

Claude Code goes on with a background Agent after the parent's turn ended, for a waiting
message, at Claude's own end or at a Stop. Its card stays open with its Stop until the
adapter reports the Agent's end, in a later turn or between two, or the session is lost
(``native_cards._keep_background_open``, ``raw_sdk_tasks.note_idle_agent_end``). The frames
have the shape claude-agent-acp 0.115.0 sends, and no process runs.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_acp_client_agent_started_turns import _feed, _steering_client, _stop_restarted_reader
from test_claude_background_agent_stop import (
    AGENTS,
    FINISHED,
    RUNNING,
    STOPPED,
    _agent,
    _agents_turn,
    _collect,
    _shared_agents_turn,
    _short_quiet,
    _works_again,
    _written,
)
from test_claude_native_child_stop import STOPPING, _Dashboard
from test_claude_shared_runtime import harness  # noqa: F401  (fixture, by name)
from test_claude_shared_surfaces import _run

from kiro_crew.acp import raw_sdk_tasks
from kiro_crew.acp import workflow_steer as ws
from kiro_crew.acp.client_native_children import roster_row
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_SUBAGENT_ACTIVITY,
    EVENT_SUBAGENT_LIST,
    METHOD_CANCEL,
    AcpEvent,
)
from kiro_crew.dashboard.chat_turn.native_cards import (
    NATIVE_SUBAGENT_INTERRUPTED_ERROR,
    _carried_background_native,
    _keep_background_open,
    _keep_background_open_at_release,
    _native_flush_cut_short,
    _native_subagent_close_all,
    _native_subagent_sync,
    _on_subagent_activity,
    _on_subagent_list,
    _open_native_output,
    _retain_terminal_native,
)
from kiro_crew.security import redact
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import async_wait_until, await_until

__all__ = ["_short_quiet"]  # the autouse fixture, by name

A, B = AGENTS
CARDS = {f"native:{child}" for child in AGENTS}


def _end_turn(
    dashboard: _Dashboard, stop_reason: str, *, session_lost: bool = False, landed: bool = True
) -> None:
    """What the dashboard does with the cards at a turn's landing and at its release; not
    *landed* is a turn that got no completion."""
    slot = dashboard.slot
    turn: Any = SimpleNamespace(
        state=dashboard.state,
        slot=slot,
        _native_tracker=slot._native_subagent_tracker,
        _saw_terminal_event=landed,
        _stop_reason=stop_reason,
        needs_session_reset=session_lost,
        needs_conversation_discard=False,
    )
    if landed:
        _keep_background_open(turn, stop_reason)
        _native_subagent_close_all(dashboard.state, slot, turn._native_tracker)
    _keep_background_open_at_release(turn)
    _native_subagent_close_all(
        dashboard.state, slot, turn._native_tracker, error=NATIVE_SUBAGENT_INTERRUPTED_ERROR
    )
    slot._native_subagent_tracker = _retain_terminal_native(turn._native_tracker)
    slot._native_subagent_output = _open_native_output(slot)
    slot._acp_client = None


async def _message_ends_the_turn() -> tuple[Any, asyncio.StreamReader, _Dashboard]:
    """Two Agents run, and a person's message ended the turn that drew their cards."""
    client, reader, _sent = _steering_client()
    turn = await _agents_turn(client, reader)
    assert await client.steer("change course") is False
    events = await await_until(turn, what="the agent-started turn")
    assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "end_turn")
    dashboard = _Dashboard(client)
    dashboard.draw(events)
    assert set(dashboard.state._native_cards) == CARDS
    dashboard.state.sessions.get_provider.return_value = SimpleNamespace(client=client)
    return client, reader, dashboard


def _open(dashboard: _Dashboard) -> set[str]:
    return {str(card["id"]) for card in dashboard.snapshots() if not card["done"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", ["end_turn", "max_tokens", "cancelled", "tool_stall"])
async def test_a_running_agents_card_and_stop_outlive_the_turn(stop_reason: str) -> None:
    client, _reader, dashboard = await _message_ends_the_turn()
    _end_turn(dashboard, stop_reason)
    assert dashboard.frames("subagent_done") == []
    assert _open(dashboard) == set(dashboard.state._native_cards) == CARDS
    # The next turn goes on with the same cards.
    assert set(_carried_background_native(dashboard.slot._native_subagent_tracker)) == set(AGENTS)
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", ["at the release", "with no completion", "later"])
async def test_an_agents_card_closes_with_its_session(lost: str) -> None:
    client, _reader, dashboard = await _message_ends_the_turn()
    _end_turn(
        dashboard,
        "end_turn",
        session_lost=lost != "later",
        landed=lost != "with no completion",
    )
    if lost == "later":
        client._reset_state()
    done = dashboard.frames("subagent_done")
    assert {frame["id"] for frame in done} == CARDS
    assert {frame["error"] for frame in done} == {NATIVE_SUBAGENT_INTERRUPTED_ERROR}
    assert dashboard.state._native_cards == {}
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_cards_stop_between_turns_stops_the_agent() -> None:
    """The slot holds no client then: the session's is asked, and the end it reports,
    which starts no turn, closes the card as stopped."""
    client, reader, dashboard = await _message_ends_the_turn()
    _end_turn(dashboard, "end_turn")
    written = _written(client)
    status, body, _sel = await dashboard.stop(f"native:{A}")
    assert (status, body) == (200, STOPPING)
    assert written == [(METHOD_CANCEL, A)]
    assert _open(dashboard) == CARDS

    _feed(reader, _agent(A, STOPPED))
    await async_wait_until(lambda: dashboard.frames("subagent_done"))
    [done] = dashboard.frames("subagent_done")
    assert (done["id"], done["stopped"], done["error"]) == (f"native:{A}", True, None)
    assert _open(dashboard) == {f"native:{B}"}
    assert ws.running_children(client) == {B}
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_an_agent_that_ends_between_turns_keeps_what_its_card_showed() -> None:
    client, reader, dashboard = await _message_ends_the_turn()
    dashboard.slot._native_subagent_output = {f"native:{A}": ["first "], "native:gone": ["x"]}
    client._redact_native_child_events(
        [AcpEvent(kind=EVENT_SUBAGENT_ACTIVITY, title="", text="last", sub_session_id=A)]
    )
    _end_turn(dashboard, "end_turn")
    # A page reload in between replays the text.
    [shown] = [card for card in dashboard.snapshots() if card["id"] == f"native:{A}"]
    assert shown["streaming"] == "first "
    assert set(dashboard.slot._native_subagent_output) == {f"native:{A}"}

    _feed(reader, _agent(A, FINISHED))
    await async_wait_until(lambda: dashboard.frames("subagent_done"))
    [done] = dashboard.frames("subagent_done")
    assert (done["id"], done["error"], done["result"]) == (f"native:{A}", None, "first last")
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_an_ended_agent_that_runs_again_gets_its_card_back() -> None:
    """Claude can send an Agent that ended a new message; its session id stays."""
    client, reader, dashboard = await _message_ends_the_turn()
    _end_turn(dashboard, "end_turn")
    _feed(reader, _agent(A, FINISHED))
    await async_wait_until(lambda: dashboard.frames("subagent_done"))
    tracker = _carried_background_native(dashboard.slot._native_subagent_tracker)

    dashboard.state.broadcast_ws.reset_mock()
    # The next turn reads the same end again, which draws nothing.
    _native_subagent_sync(dashboard.state, dashboard.slot, [roster_row(client, A)], tracker)
    assert dashboard.state.broadcast_ws.call_args_list == []
    client._native_child_rows[A]["status"] = {"type": "working", "message": ""}
    _native_subagent_sync(dashboard.state, dashboard.slot, [roster_row(client, A)], tracker)
    assert [frame["id"] for frame in dashboard.frames("subagent_spawn")] == [f"native:{A}"]
    assert not tracker[A]["done"] and f"native:{A}" in dashboard.state._native_cards
    await _stop_restarted_reader(client)


async def _drawn_turn(*frames: dict[str, Any]) -> tuple[Any, asyncio.StreamReader, _Dashboard]:
    """The cards of a turn that read *frames* after its two Agents started, still open."""
    client, reader, _sent = _steering_client()
    turn = await _agents_turn(client, reader)
    _feed(reader, *frames, _works_again(B))
    assert await client.steer("change course") is False
    events = await await_until(turn, what="the agent-started turn")
    dashboard = _Dashboard(client)
    dashboard.draw(events)
    dashboard.state.sessions.get_provider.return_value = SimpleNamespace(client=client)
    return client, reader, dashboard


@pytest.mark.asyncio
async def test_an_agent_that_works_again_in_its_first_turn_keeps_a_card_with_its_stop() -> None:
    client, reader, dashboard = await _drawn_turn(_agent(A, FINISHED), _works_again(A))
    assert [frame["id"] for frame in dashboard.frames("subagent_done")] == [f"native:{A}"]
    spawned = [frame["id"] for frame in dashboard.frames("subagent_spawn")]
    assert spawned.count(f"native:{A}") == 2
    assert _open(dashboard) == set(dashboard.state._native_cards) == CARDS

    # The turn's end leaves it open, and its Stop ends the new work.
    _end_turn(dashboard, "end_turn")
    assert _open(dashboard) == CARDS
    written = _written(client)
    status, body, _sel = await dashboard.stop(f"native:{A}")
    assert (status, body, written) == (200, STOPPING, [(METHOD_CANCEL, A)])
    _feed(reader, _agent(A, STOPPED))
    await async_wait_until(lambda: len(dashboard.frames("subagent_done")) == 2)
    assert dashboard.frames("subagent_done")[-1]["stopped"] is True
    assert _open(dashboard) == {f"native:{B}"}
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_late_report_of_an_ended_agent_draws_no_second_card() -> None:
    """What it left running can still report on it, in a turn whose tracker does not know it."""
    client, _reader, dashboard = await _drawn_turn(_agent(A, FINISHED))
    _end_turn(dashboard, "end_turn")
    tracker = _carried_background_native(dashboard.slot._native_subagent_tracker)
    assert set(tracker) == {B}
    dashboard.state.broadcast_ws.reset_mock()
    _native_subagent_sync(dashboard.state, dashboard.slot, [roster_row(client, A)], tracker)
    assert dashboard.state.broadcast_ws.call_args_list == []
    # New work draws it.
    client._native_child_rows[A]["status"] = {"type": "working", "message": ""}
    _native_subagent_sync(dashboard.state, dashboard.slot, [roster_row(client, A)], tracker)
    assert [frame["id"] for frame in dashboard.frames("subagent_spawn")] == [f"native:{A}"]
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_closed_card_of_an_agent_the_adapter_lost_stays_closed() -> None:
    """Such an Agent reads ``working`` for good, so its status alone opens no card."""
    client, _reader, dashboard = await _message_ends_the_turn()
    client._native_child_cancellable.discard(A)
    _end_turn(dashboard, "end_turn")
    assert _open(dashboard) == {f"native:{B}"}
    tracker = dashboard.slot._native_subagent_tracker
    dashboard.state.broadcast_ws.reset_mock()
    _native_subagent_sync(dashboard.state, dashboard.slot, [roster_row(client, A)], tracker)
    assert dashboard.frames("subagent_spawn") == []
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_stop_keeps_the_text_a_running_agent_has_begun() -> None:
    """Its card goes on, so a credential split across the Stop must still be read whole."""
    client, _reader, _dashboard = await _message_ends_the_turn()
    for child in AGENTS:
        client._redact_native_child_events(
            [AcpEvent(kind=EVENT_SUBAGENT_ACTIVITY, title="", text="x", sub_session_id=child)]
        )
    client._native_child_rows[B]["status"] = {"type": "completed", "message": ""}
    assert [event.sub_session_id for event in client.flush_native_child_text()] == [B]
    assert set(client._native_child_redactors) == {A}
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_stop_does_not_wait_for_an_agent_the_adapter_lost(monkeypatch) -> None:
    """It reads ``working`` for good, cannot be cancelled and reports no end, so its card
    closes with the turn too."""
    monkeypatch.setattr(ws, "STOP_SETTLE_SECS", 0.0)
    client, reader, _sent = _steering_client()
    written = _written(client)
    turn = await _agents_turn(client, reader)
    lost = _agent(A, {"state": "unknown"})
    lost["params"]["update"]["capabilities"] = None
    _feed(reader, lost)
    await async_wait_until(lambda: ws.running_children(client) == {B})
    assert client._native_child_rows[A]["status"]["type"] == "working"

    await client.cancel_session()
    assert written == [(METHOD_CANCEL, "s1"), (METHOD_CANCEL, B)]
    _feed(reader, _agent(B, STOPPED))
    events = await await_until(turn, what="the stopped turn")
    assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "cancelled")
    dashboard = _Dashboard(client)
    dashboard.draw(events)
    _end_turn(dashboard, "cancelled")
    assert _open(dashboard) == set()
    await _stop_restarted_reader(client)


def test_a_shared_sessions_agent_card_closes_when_it_ends_between_turns(
    tmp_path, harness  # noqa: F811
) -> None:
    async def scenario(rt, chat, other, stdout) -> None:
        rt.send_notification = AsyncMock()
        turn = await _shared_agents_turn(chat, stdout)
        ws.note_unrun(chat)  # a person's message waits
        events = await await_until(turn, what="the agent-started turn")
        dashboard = _Dashboard(chat)
        dashboard.draw([event for event in events if event.kind == EVENT_SUBAGENT_LIST])
        dashboard.state.sessions.get_provider.return_value = SimpleNamespace(client=chat)
        _end_turn(dashboard, "end_turn")
        assert _open(dashboard) == CARDS

        assert (await dashboard.stop(f"native:{A}"))[1] == STOPPING
        rt.send_notification.assert_awaited_once_with(METHOD_CANCEL, {"sessionId": A})
        _feed(stdout, _agent(A, STOPPED, "s-a"), _agent(B, RUNNING, "s-a"))
        await async_wait_until(lambda: dashboard.frames("subagent_done"))
        [done] = dashboard.frames("subagent_done")
        assert (done["id"], done["stopped"]) == (f"native:{A}", True)
        assert _open(dashboard) == {f"native:{B}"}

    _run(tmp_path, scenario)


@pytest.mark.parametrize("ended", ["its session, by a Stop", "its process, between turns"])
def test_a_shared_sessions_agent_card_closes_with(
    ended: str, tmp_path, harness  # noqa: F811
) -> None:
    async def scenario(rt, chat, other, stdout) -> None:
        turn = await _shared_agents_turn(chat, stdout)
        ws.note_unrun(chat)
        events = await await_until(turn, what="the agent-started turn")
        dashboard = _Dashboard(chat)
        dashboard.draw([event for event in events if event.kind == EVENT_SUBAGENT_LIST])
        if ended == "its session, by a Stop":
            # The unanswered Stop resets the session before the old turn's release.
            rt._send_and_await = AsyncMock(return_value={})
            await chat.destroy()
            _end_turn(dashboard, "cancel_unacked", landed=False)
        else:
            chat.watch_agent_turns(lambda: None)
            _end_turn(dashboard, "end_turn")
            assert _open(dashboard) == CARDS
            rt._mark_dead("process exited")
        done = dashboard.frames("subagent_done")
        assert {frame["id"] for frame in done} == CARDS
        assert {frame["error"] for frame in done} == {NATIVE_SUBAGENT_INTERRUPTED_ERROR}
        assert _open(dashboard) == set()

    _run(tmp_path, scenario)


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", [True, False])
async def test_a_lost_sessions_agent_shows_the_text_it_still_held(lost: bool) -> None:
    client, _reader, dashboard = await _message_ends_the_turn()
    held = "Report saved to /tmp/out/report-final.md"
    shown = client._redact_native_child_events(
        [AcpEvent(kind=EVENT_SUBAGENT_ACTIVITY, title="", text=held, sub_session_id=A)]
    )
    assert "".join(event.text for event in shown) != held
    turn: Any = SimpleNamespace(
        state=dashboard.state,
        slot=dashboard.slot,
        _native_tracker=dashboard.slot._native_subagent_tracker,
        _native_card_output={},
        _native_card_output_len={},
        _stop_reason="",
        needs_session_reset=lost,
        needs_conversation_discard=False,
    )
    _native_flush_cut_short(turn)
    output = "".join(turn._native_card_output.get(f"native:{A}", []))
    assert output.endswith("report-final.md") is lost
    await _stop_restarted_reader(client)


SECRET = github_classic()
#: What an Agent says last: the pieces split the secret, and the last words stay held.
LAST_PIECES = ("Saved the key " + SECRET[:18], SECRET[18:] + " in /tmp/out/report-final.md")


def _says(child: str, text: str, sid: str = "s1") -> dict[str, Any]:
    """A chunk of *child*'s own text, which names the child as its session."""
    frame = _agent(child, RUNNING, sid)
    chunk = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
    return {**frame, "params": {"sessionId": child, "update": chunk}}


def _whole_turn(dashboard: _Dashboard, client: Any, **ending: Any) -> Any:
    """The dashboard turn that draws the cards with their text."""
    slot = dashboard.slot
    return SimpleNamespace(
        state=dashboard.state,
        slot=slot,
        client=client,
        _native_tracker=slot._native_subagent_tracker,
        _native_card_output=slot._native_subagent_output,
        _native_card_output_len={},
        _native_tc_card={},
        _native_child_tc=set(),
        _native_result_seen=set(),
        _engine_dispatch_tasks={},
        _engine_children=False,
        _turn_native_activity=False,
        **{
            "_saw_terminal_event": True,
            "_stop_reason": "end_turn",
            "needs_session_reset": False,
            "needs_conversation_discard": False,
            **ending,
        },
    )


async def _draw_whole(turn: Any, events: list[AcpEvent]) -> None:
    for event in events:
        if event.kind == EVENT_SUBAGENT_LIST:
            await _on_subagent_list(turn, event)
        elif event.kind == EVENT_SUBAGENT_ACTIVITY:
            await _on_subagent_activity(turn, event)


def _release(turn: Any) -> None:
    """The cards' part of a turn's landing and release (``turn_entry._turn_release_handles``)."""
    dashboard_slot = turn.slot
    if turn._saw_terminal_event:
        _keep_background_open(turn, turn._stop_reason)
        _native_subagent_close_all(
            turn.state, dashboard_slot, turn._native_tracker, turn._native_card_output
        )
    _native_flush_cut_short(turn)
    _keep_background_open_at_release(turn)
    _native_subagent_close_all(
        turn.state,
        dashboard_slot,
        turn._native_tracker,
        turn._native_card_output,
        error=NATIVE_SUBAGENT_INTERRUPTED_ERROR,
    )
    dashboard_slot._native_subagent_tracker = _retain_terminal_native(turn._native_tracker)
    dashboard_slot._native_subagent_output = _open_native_output(dashboard_slot)


def _shows_the_last_words_and_no_secret(dashboard: _Dashboard) -> None:
    [done] = [d for d in dashboard.frames("subagent_done") if d["id"] == f"native:{A}"]
    assert done["result"].startswith("Saved the key ")
    assert done["result"].endswith("report-final.md")
    assert redact(SECRET) != SECRET
    # Neither the card's end nor what it streamed holds a part of the secret.
    shown = "".join(d["text"] for d in dashboard.frames("subagent_chunk")) + done["result"]
    assert SECRET[4:18] not in shown and SECRET[18:] not in shown


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", [FINISHED, STOPPED])
async def test_an_agent_that_ends_in_a_turn_shows_its_last_words(ends: dict[str, Any]) -> None:
    client, reader, _sent = _steering_client()
    stream = await _agents_turn(client, reader)
    _feed(reader, *(_says(A, piece) for piece in LAST_PIECES), _agent(A, ends))
    await async_wait_until(lambda: ws.running_children(client) == {B})
    assert await client.steer("change course") is False
    events = await await_until(stream, what="the agent-started turn")
    dashboard = _Dashboard(client)
    await _draw_whole(_whole_turn(dashboard, client), events)
    _shows_the_last_words_and_no_secret(dashboard)
    await _stop_restarted_reader(client)


async def _last_words_held() -> tuple[Any, asyncio.StreamReader, _Dashboard, list[AcpEvent]]:
    """A turn that ended for a message while an Agent's last words were held."""
    client, reader, _sent = _steering_client()
    stream = await _agents_turn(client, reader)
    _feed(reader, *(_says(A, piece) for piece in LAST_PIECES))
    await async_wait_until(lambda: A in client._native_child_redactors)
    assert await client.steer("change course") is False
    events = await await_until(stream, what="the agent-started turn")
    return client, reader, _Dashboard(client), events


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["its own end", "its process", "a new session's start"])
async def test_an_agent_that_ends_between_turns_shows_its_last_words(ends: str) -> None:
    client, reader, dashboard, events = await _last_words_held()
    turn = _whole_turn(dashboard, client)
    await _draw_whole(turn, events)
    _release(turn)
    assert _open(dashboard) == CARDS
    if ends == "its own end":
        _feed(reader, _agent(A, FINISHED))
        await async_wait_until(lambda: dashboard.frames("subagent_done"))
    elif ends == "its process":
        client._reset_state()
    else:
        raw_sdk_tasks.forget_tasks(client)
    _shows_the_last_words_and_no_secret(dashboard)
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stop_reason", ["", "cancelled", "cancel_unacked", "timeout", "tool_stall", "end_turn"]
)
async def test_an_agent_that_goes_with_its_turns_session_shows_its_last_words(
    stop_reason: str,
) -> None:
    client, _reader, dashboard, events = await _last_words_held()
    turn = _whole_turn(
        dashboard,
        client,
        _stop_reason=stop_reason,
        _saw_terminal_event=bool(stop_reason),
        needs_session_reset=True,
    )
    await _draw_whole(turn, events)
    _release(turn)
    assert _open(dashboard) == set()
    _shows_the_last_words_and_no_secret(dashboard)
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_process_that_ends_in_a_later_turn_shows_the_last_words() -> None:
    """An earlier turn's watch closes the cards then, in the running turn's own tracker."""
    client, _reader, dashboard, events = await _last_words_held()
    turn = _whole_turn(dashboard, client)
    await _draw_whole(turn, events)
    _release(turn)
    dashboard.slot._native_subagent_tracker = _carried_background_native(
        dashboard.slot._native_subagent_tracker
    )
    later = _whole_turn(dashboard, client, _stop_reason="", _saw_terminal_event=False)
    later.needs_session_reset = True
    client._reset_state()
    _release(later)
    assert _open(dashboard) == set()
    _shows_the_last_words_and_no_secret(dashboard)
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_text_that_comes_between_turns_is_read_before_the_end_after_it() -> None:
    """Such text starts a turn, so the end behind it closes no card ahead of that turn."""
    client, reader, _sent = _steering_client()
    stream = await _agents_turn(client, reader)
    _feed(reader, _says(A, LAST_PIECES[0]))
    await async_wait_until(lambda: A in client._native_child_redactors)
    assert await client.steer("change course") is False
    events = await await_until(stream, what="the agent-started turn")
    dashboard = _Dashboard(client)
    turn = _whole_turn(dashboard, client)
    await _draw_whole(turn, events)
    _release(turn)
    _feed(reader, _says(A, LAST_PIECES[1]), _agent(A, FINISHED))
    await async_wait_until(client.has_pending_agent_turn)
    assert dashboard.frames("subagent_done") == []

    stream = asyncio.ensure_future(_collect(client.stream_unsolicited(), []))
    await async_wait_until(lambda: ws.running_children(client) == {B})
    assert await client.steer("change course") is False
    events = await await_until(stream, what="the next agent-started turn")
    await _draw_whole(_whole_turn(dashboard, client), events)
    _shows_the_last_words_and_no_secret(dashboard)
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_card_that_closed_at_the_landing_gets_no_text_at_the_release() -> None:
    """The session goes with the turn, and a card that has ended takes no more text."""
    client, _reader, dashboard, events = await _last_words_held()
    client._native_child_cancellable.discard(A)
    turn = _whole_turn(dashboard, client, needs_session_reset=True)
    await _draw_whole(turn, events)
    turn._native_tracker[A]["done"] = True
    dashboard.state.broadcast_ws.reset_mock()
    _release(turn)
    assert dashboard.frames("subagent_chunk") == []
    await _stop_restarted_reader(client)


@pytest.mark.parametrize(
    "ended", ["its process, between turns", "its session", "its session, replaced by a new one"]
)
def test_a_shared_sessions_agent_shows_its_last_words(
    ended: str, tmp_path, harness  # noqa: F811
) -> None:
    async def scenario(rt, chat, other, stdout) -> None:
        stream = await _shared_agents_turn(chat, stdout)
        ws.note_unrun(chat)
        events = await await_until(stream, what="the agent-started turn")
        for piece in LAST_PIECES:
            events += chat._child_text_activity(A, piece)
        # What the dashboard holds: a provider, which can move on to another session.
        provider = AcpSessionProvider(chat, rt, session_key="a")
        dashboard = _Dashboard(provider)
        turn = _whole_turn(dashboard, provider)
        await _draw_whole(turn, events)
        chat.watch_agent_turns(lambda: None)
        _release(turn)
        assert _open(dashboard) == CARDS
        if ended.startswith("its session"):
            if ended != "its session":
                provider._handle = other
            rt._send_and_await = AsyncMock(return_value={})
            await chat.destroy()
        else:
            rt._mark_dead("process exited")
        assert _open(dashboard) == set()
        _shows_the_last_words_and_no_secret(dashboard)

    _run(tmp_path, scenario)


def test_a_shared_sessions_text_between_turns_is_read_before_the_end_after_it(
    tmp_path, harness  # noqa: F811
) -> None:
    async def scenario(rt, chat, other, stdout) -> None:
        stream = await _shared_agents_turn(chat, stdout)
        ws.note_unrun(chat)
        events = await await_until(stream, what="the agent-started turn")
        events += chat._child_text_activity(A, LAST_PIECES[0])
        dashboard = _Dashboard(chat)
        turn = _whole_turn(dashboard, chat)
        await _draw_whole(turn, events)
        chat.watch_agent_turns(lambda: None)
        _release(turn)
        _feed(stdout, _says(A, LAST_PIECES[1]), _agent(A, FINISHED, "s-a"))
        await async_wait_until(chat.agent_turn_pending)
        assert dashboard.frames("subagent_done") == []

        stream = asyncio.ensure_future(_collect(chat.stream_unsolicited(), []))
        await async_wait_until(lambda: ws.running_children(chat) == {B})
        ws.note_unrun(chat)
        events = await await_until(stream, what="the next agent-started turn")
        await _draw_whole(_whole_turn(dashboard, chat), events)
        _shows_the_last_words_and_no_secret(dashboard)

    _run(tmp_path, scenario)


@pytest.mark.asyncio
@pytest.mark.parametrize("second", ["second run", ""])
async def test_a_reopened_card_starts_with_no_text(second: str) -> None:
    """An Agent that gets new work in the turn it ended in shows that work alone."""
    client, reader, _sent = _steering_client()
    stream = await _agents_turn(client, reader)
    _feed(reader, _says(A, "first run"), _agent(A, FINISHED), _works_again(A))
    if second:
        _feed(reader, _says(A, second))
    _feed(reader, _agent(A, FINISHED))
    await async_wait_until(lambda: ws.running_children(client) == {B})
    assert await client.steer("change course") is False
    events = await await_until(stream, what="the agent-started turn")
    dashboard = _Dashboard(client)
    turn = _whole_turn(dashboard, client)
    await _draw_whole(turn, events)
    results = [d["result"] for d in dashboard.frames("subagent_done")]
    assert results == ["first run", second or "(output in chat)"]
    assert turn._native_card_output_len.get(f"native:{A}", 0) == len(second)
    await _stop_restarted_reader(client)


def _regranted(child: str, state: dict[str, Any] | None, grant: Any, sid: str = "s1") -> dict:
    """A report on *child* with *state* and *grant*; ``...`` leaves the grant out."""
    frame = _agent(child, state or RUNNING, sid)
    update = frame["params"]["update"]
    update.pop("capabilities", None)
    if state is None:
        del update["state"]
    if grant is not ...:
        update["capabilities"] = grant
    return frame


#: The reports that take the cancel right of a running Agent away, and those that do not.
LOST_REPORTS = [({"state": "unknown"}, None), (RUNNING, None), (None, None), (None, {})]
KEPT_REPORTS = [(RUNNING, {"cancel": {}}), (None, {"cancel": {}}), (RUNNING, ...), (None, ...)]


@pytest.mark.asyncio
@pytest.mark.parametrize("stopped_first", [False, True])
@pytest.mark.parametrize(("state", "grant"), LOST_REPORTS)
async def test_an_agent_lost_between_turns_closes_its_card(
    state: dict[str, Any] | None, grant: Any, stopped_first: bool
) -> None:
    """It reports no end any more, so a card left open would never close, Stop or not."""
    client, reader, dashboard, events = await _last_words_held()
    turn = _whole_turn(dashboard, client)
    await _draw_whole(turn, events)
    _release(turn)
    dashboard.state.sessions.get_provider.return_value = SimpleNamespace(client=client)
    written = _written(client)
    if stopped_first:
        assert (await dashboard.stop(f"native:{A}"))[1] == STOPPING
    _feed(reader, _regranted(A, state, grant))
    await async_wait_until(lambda: ws.running_children(client) == {B})
    assert _open(dashboard) == {f"native:{B}"}
    _shows_the_last_words_and_no_secret(dashboard)
    [done] = dashboard.frames("subagent_done")
    assert done["error"] == NATIVE_SUBAGENT_INTERRUPTED_ERROR
    assert await client.cancel_native_child(A) is False
    assert written == [(METHOD_CANCEL, A)] * stopped_first
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
@pytest.mark.parametrize(("state", "grant"), KEPT_REPORTS)
async def test_a_report_between_turns_that_leaves_the_cancel_right_closes_no_card(
    state: dict[str, Any] | None, grant: Any
) -> None:
    client, reader, dashboard = await _message_ends_the_turn()
    _end_turn(dashboard, "end_turn")
    _feed(reader, _regranted(A, state, grant), _agent(B, FINISHED))
    await async_wait_until(lambda: dashboard.frames("subagent_done"))
    assert _open(dashboard) == {f"native:{A}"}
    assert (await dashboard.stop(f"native:{A}"))[1] == STOPPING
    await _stop_restarted_reader(client)


def test_a_shared_sessions_agent_lost_between_turns_closes_its_card(
    tmp_path, harness  # noqa: F811
) -> None:
    async def scenario(rt, chat, other, stdout) -> None:
        stream = await _shared_agents_turn(chat, stdout)
        ws.note_unrun(chat)
        events = await await_until(stream, what="the agent-started turn")
        dashboard = _Dashboard(chat)
        dashboard.draw([event for event in events if event.kind == EVENT_SUBAGENT_LIST])
        chat.watch_agent_turns(lambda: None)
        _end_turn(dashboard, "end_turn")
        _feed(stdout, _regranted(A, {"state": "unknown"}, None, "s-a"))
        await async_wait_until(lambda: dashboard.frames("subagent_done"))
        assert _open(dashboard) == {f"native:{B}"}
        assert await chat.cancel_native_child(A) is False

    _run(tmp_path, scenario)


@pytest.mark.asyncio
@pytest.mark.parametrize("shown", ["what it said", ""])
async def test_a_stop_that_closes_the_card_alone_keeps_what_it_showed(shown: str) -> None:
    client, _reader, dashboard = await _message_ends_the_turn()
    client._native_child_cancellable.discard(A)
    if shown:
        dashboard.slot._native_subagent_output = {f"native:{A}": [shown]}
    status, _body, _sel = await dashboard.stop(f"native:{A}")
    [done] = dashboard.frames("subagent_done")
    assert (status, done["stopped"], done["result"]) == (200, True, shown or "(cancelled)")
    [card] = [card for card in dashboard.snapshots() if card["id"] == f"native:{A}"]
    assert card["result"] == done["result"]
    await _stop_restarted_reader(client)
