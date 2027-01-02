"""What the owner's steer into a turn an app started leaves the app, one test per outcome
of ``chat_delivery.steer_into_running_turn``: the turn's mark, the app's stream and items,
an approval waiting on the app's list, and whether a later call of the turn runs on it.

A steer that reached the turn, or may have, makes the turn the owner's from the steer on;
one that did not leaves it the app's. While a steer is sent no call is approved for the app.

``crew`` is ``test_crew_api_app_chats``'s: a real dashboard state, turn runner and routes.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_crew_api_app_chats import (  # noqa: F401 - the fixtures
    AS_APP,
    CANCEL_PATH,
    GRANT,
    ITEMS_PATH,
    RUN_QUEUED_PATH,
    _app_sends,
    _at,
    _call,
    _made,
    _stalled_steers,
    _stream_events,
    _turn,
    crew,
    grants,
)

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.dashboard import crew_api_app_chats
from kiro_crew.dashboard import crew_api_chat_stream as stream
from kiro_crew.dashboard import crew_api_chat_stream_route as stream_route
from kiro_crew.dashboard import crew_api_unattended
from kiro_crew.dashboard.chat_delivery import (
    STEER_DISCARDED,
    STEER_REQUEUED,
    STEER_STEERED,
    STEER_UNAVAILABLE,
    steer_into_running_turn,
)
from kiro_crew.dashboard.chat_turn.steer_queue import _requeue_unconsumed_steers
from kiro_crew.permission_floor import ApprovalWithdrawn
from kiro_crew.testing.wait import async_wait_until, default_timeout

STEER = "owner steers"
BEFORE, AFTER = "the app's part", "the part after the steer"


def _replies(made: Any) -> asyncio.Event:
    """Each turn writes :data:`BEFORE`, waits for the event, writes :data:`AFTER`, ends."""
    go = asyncio.Event()

    async def turn(message: Any):
        made.engine.prompts.append(str(message))
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text=BEFORE)
        await go.wait()
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text=AFTER)
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="")

    client, _new, _resumed = made.state.sessions.get_or_create.return_value
    client.stream = client.stream_command = turn
    return go


def _ends(made: Any, slot: Any, record: Any) -> None:
    """The turn ends now: it saves its reply, and its teardown puts the steers it never
    took in the queue."""
    slot._steer_segment_cut(interrupted=False)
    stream.close_turn(made.state, slot.key, record.turn, "completed")
    _requeue_unconsumed_steers(made.state, slot)


def _drained(made: Any, slot: Any, record: Any) -> bool:
    """The turn ends, and the queue drain writes the steer's row before the send returns."""
    _ends(made, slot, record)
    entry = slot._queue.pop(0)
    slot.append("user", STEER, "msg msg-u", meta=dict(entry["meta"]))
    return True


def _ambiguous() -> OSError:
    stalled = OSError("stdin stalled")
    stalled.ambiguous_delivery = True  # type: ignore[attr-defined]
    return stalled


#: How the engine answers the steer in each row: called with the test's crew, the slot
#: and the turn's record, it returns what ``steer`` returns or raises.
_OUTCOMES = {
    "refused": lambda m, s, r: False,
    "kept_to_queue_before_the_send": lambda m, s, r: pytest.fail("never sent"),
    "raised_before_the_write": lambda m, s, r: OSError("pipe closed"),
    "turn_ended_and_queued_it": lambda m, s, r: _ends(m, s, r) or True,
    "stopped_before_it_was_taken": lambda m, s, r: setattr(
        s, "_stop_generation", getattr(s, "_stop_generation", 0) + 1
    )
    or True,
    "drained_during_the_send": lambda m, s, r: _drained(m, s, r),
    "discarded": lambda m, s, r: (s._pending_steers.remove(STEER), s._steer_delivery_ids.pop(STEER))
    and True,
    "delivered": lambda m, s, r: True,
    "taken_then_raised": lambda m, s, r: s._pending_steers.remove(STEER) or OSError("drain"),
    "delivery_unclear": lambda m, s, r: _ambiguous(),
    "cancelled_mid_write": lambda m, s, r: asyncio.CancelledError(),
}

#: Per row: what ``steer_into_running_turn`` returns (``None``: it raises), whether the
#: turn is the owner's, the app's stream's last event and whether it carries the part
#: after the steer, whether the app's items do, what an approval waiting on the app's
#: list gets, and whether a later call of the turn runs on the list. ``None`` where the
#: turn has ended, so the cell has nothing to say.
_ROWS = {
    "refused": (STEER_UNAVAILABLE, False, "completed", True, True, "approved", True),
    "raised_before_the_write": (
        STEER_UNAVAILABLE,
        False,
        "completed",
        True,
        True,
        "approved",
        True,
    ),
    "kept_to_queue_before_the_send": (
        STEER_UNAVAILABLE,
        False,
        "completed",
        True,
        True,
        "approved",
        True,
    ),
    "turn_ended_and_queued_it": (STEER_REQUEUED, False, "completed", False, None, None, None),
    "stopped_before_it_was_taken": (
        STEER_REQUEUED,
        False,
        "completed",
        True,
        True,
        "approved",
        True,
    ),
    "drained_during_the_send": (STEER_REQUEUED, False, "completed", False, None, None, None),
    "discarded": (STEER_DISCARDED, False, "completed", True, True, "approved", True),
    "delivered": (STEER_STEERED, True, "incomplete", False, False, "withdrawn", False),
    "taken_then_raised": (STEER_STEERED, True, "incomplete", False, False, "withdrawn", False),
    "delivery_unclear": (STEER_REQUEUED, True, "incomplete", False, False, "withdrawn", False),
    "cancelled_mid_write": (None, True, "incomplete", False, False, "withdrawn", False),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("row", list(_ROWS))
async def test_each_steer_outcome_leaves_the_app_what_the_table_says(
    crew, monkeypatch, row  # noqa: F811
) -> None:
    returns, owners, last, streams_after, items_after, waiting, later = _ROWS[row]
    go = _replies(crew)
    slot, chat = await _made(crew)
    await _app_sends(crew, chat, "app asks")
    await async_wait_until(lambda: any("app asks" in p for p in crew.engine.prompts))
    record = stream.running(crew.state, slot.key)
    assert record is not None and record.starter == GRANT
    resp = await crew.http.get(_at(stream_route.PATH, chat), headers=AS_APP)
    assert resp.status == 200
    # A call of the app's list waits on the transport while the owner steers.
    monkeypatch.setattr(crew_api_unattended, "still_approvable", lambda *_a: True)
    cleared = AsyncMock(return_value=("Notely", 0, {}, {}))
    monkeypatch.setattr(crew_api_unattended, "audited_listed_call", cleared)
    monkeypatch.setattr(crew_api_unattended, "_withdrawn", AsyncMock())
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils._broadcast_auto_tool", lambda *_a: "t")
    answer_now = asyncio.Event()

    async def approve_tool(_request_id: str, *, withdraw_if: Any = None) -> bool:
        await answer_now.wait()
        if withdraw_if():
            raise ApprovalWithdrawn("withdrawn")
        return True

    turn = _turn(slot, {crew_api_app_chats.GRANT_META_KEY: GRANT})
    turn.state, turn.session_key = crew.state, "dashboard:" + slot.key
    turn.client = SimpleNamespace(approve_tool=approve_tool)
    pending = asyncio.ensure_future(
        crew_api_unattended.approve_listed_call(turn, MagicMock(), False, {})
    )
    await async_wait_until(lambda: cleared.await_count == 1)

    async def steer(text: str, **_: Any) -> bool:
        answer = _OUTCOMES[row](crew, slot, record)
        if isinstance(answer, BaseException):
            raise answer
        return bool(answer)

    slot._acp_client = SimpleNamespace(supports_steer=True, steer=steer)
    # A desktop Stop is ending the turn: the steer waits for the next one, unsent.
    slot._desktop_stopping = row == "kept_to_queue_before_the_send"
    sending = steer_into_running_turn(crew.state, slot, STEER, admission={})
    if returns is None:
        with pytest.raises(asyncio.CancelledError):
            await sending
    else:
        assert await sending == returns
    slot._desktop_stopping = False
    assert (record.starter == "" and record.joined_at is not None) is owners
    answer_now.set()
    approved = await asyncio.wait_for(pending, default_timeout())
    if waiting is not None:
        assert approved == (crew_api_unattended.APPROVED if waiting == "approved" else "")
    if later is not None:
        await crew_api_unattended.approve_listed_call(turn, MagicMock(), False, {})
        assert (cleared.await_count == 2) is later
    go.set()
    events = await _stream_events(resp)
    deltas = "".join(
        e.get("delta") or "" for e in events if e["type"] == "response.output_text.delta"
    )
    assert BEFORE in deltas and events[-1]["type"] == f"response.{last}"
    assert (AFTER in deltas) is streams_after
    await crew.settle(slot)
    if items_after is not None:
        shown = await crew.http.get(_at(ITEMS_PATH, chat), headers=AS_APP)
        body = await shown.json()
        assert shown.status == 200, body
        texts = " ".join(
            str(part.get("text")) for item in body["data"] for part in item.get("content") or []
        )
        assert "app asks" in texts and STEER not in texts
        assert (AFTER in texts) is items_after


@pytest.mark.asyncio
async def test_while_a_steer_is_sent_or_two_are_no_call_runs_on_the_apps_list(
    crew, monkeypatch  # noqa: F811
) -> None:
    slot, chat = await _made(crew)
    crew.engine.go.clear()
    await _app_sends(crew, chat, "app asks")
    await async_wait_until(lambda: any("app asks" in p for p in crew.engine.prompts))
    record = stream.running(crew.state, slot.key)
    assert record is not None
    asked = AsyncMock(return_value=None)
    monkeypatch.setattr(crew_api_unattended, "audited_listed_call", asked)
    monkeypatch.setattr(crew_api_unattended, "still_approvable", lambda *_a: True)
    turn = _turn(slot, {crew_api_app_chats.GRANT_META_KEY: GRANT})
    turn.state, turn.session_key = crew.state, "dashboard:" + slot.key

    async def approve_tool(_request_id: str, *, withdraw_if: Any = None) -> bool:
        return True

    turn.client = SimpleNamespace(approve_tool=approve_tool)
    first = _stalled_steers(slot, False)
    one = asyncio.ensure_future(steer_into_running_turn(crew.state, slot, "one", admission={}))
    await async_wait_until(lambda: "one" in slot._steer_rpc_in_flight)
    two = asyncio.ensure_future(steer_into_running_turn(crew.state, slot, "two", admission={}))
    await async_wait_until(lambda: "two" in slot._steer_rpc_in_flight)
    # Both in flight: the turn's mark is unchanged, and no call runs on the list.
    assert record.starter == GRANT and record.joined_at is None and record.steering == 2
    assert await crew_api_unattended.approve_listed_call(turn, MagicMock(), False, {}) == ""
    first.set()
    assert await asyncio.wait_for(one, default_timeout()) == STEER_UNAVAILABLE
    assert await asyncio.wait_for(two, default_timeout()) == STEER_UNAVAILABLE
    # Both refused: the turn is the app's again, and its list runs.
    assert record.starter == GRANT and record.steering == 0
    await crew_api_unattended.approve_listed_call(turn, MagicMock(), False, {})
    assert asked.await_count == 1
    crew.engine.go.set()
    await crew.settle(slot)


def _steers(slot: Any, row: str) -> None:
    """The engine answers the steer as in *row*: taken, a stalled write, or a cancel."""

    async def steer(text: str, **_: Any) -> bool:
        if row == "delivery_unclear":
            raise _ambiguous()
        if row == "cancelled_mid_write":
            raise asyncio.CancelledError()
        return True

    slot._acp_client = SimpleNamespace(supports_steer=True, steer=steer)


async def _steered(made: Any, slot: Any, row: str) -> None:
    _steers(slot, row)
    if row == "cancelled_mid_write":
        with pytest.raises(asyncio.CancelledError):
            await steer_into_running_turn(made.state, slot, STEER, admission={})
    else:
        await steer_into_running_turn(made.state, slot, STEER, admission={})


_JOINING = ["delivered", "delivery_unclear", "cancelled_mid_write"]


#: A part long enough to pass the stream record's bound (``_bounded``).
OVER = " and then much more text" * 4


def _bounded(made: Any, monkeypatch: Any) -> tuple[asyncio.Event, asyncio.Event]:
    """Each turn writes :data:`BEFORE`; once the first event is set, :data:`OVER`, which
    passes its stream record's bound, so the record leaves the book and the turn runs on;
    once the second is set, :data:`AFTER`, and it ends."""
    monkeypatch.setattr(stream, "MAX_TEXT_CHARS", len(OVER) // 2)
    over, go = asyncio.Event(), asyncio.Event()

    async def turn(message: Any):
        made.engine.prompts.append(str(message))
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text=BEFORE)
        await over.wait()
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text=OVER)
        await go.wait()
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text=AFTER)
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="")

    client, _new, _resumed = made.state.sessions.get_or_create.return_value
    client.stream = client.stream_command = turn
    return over, go


async def _app_texts(made: Any, chat: str) -> str:
    shown = await made.http.get(_at(ITEMS_PATH, chat), headers=AS_APP)
    body = await shown.json()
    assert shown.status == 200, body
    return " ".join(
        str(part.get("text")) for item in body["data"] for part in item.get("content") or []
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("row", [None, *_JOINING])
async def test_once_the_turns_stream_record_is_dropped_the_app_gets_the_turn_up_to_there(
    crew, monkeypatch, row  # noqa: F811
) -> None:
    over, go = _bounded(crew, monkeypatch)
    slot, chat = await _made(crew)
    await _app_sends(crew, chat, "app asks")
    await async_wait_until(lambda: stream.running(crew.state, slot.key) is not None)
    await async_wait_until(lambda: any("app asks" in p for p in crew.engine.prompts))
    over.set()
    await async_wait_until(lambda: stream.running(crew.state, slot.key) is None)
    if row is not None:
        await _steered(crew, slot, row)
    go.set()
    await crew.settle(slot)
    texts = await _app_texts(crew, chat)
    # What the turn wrote up to the drop is the app's, the part that passed the bound
    # included; nothing after it is.
    assert "app asks" in texts and BEFORE in texts and OVER.strip() in texts
    assert AFTER not in texts and STEER not in texts


@pytest.mark.asyncio
@pytest.mark.parametrize("row", _JOINING)
async def test_a_steer_before_the_drop_keeps_everything_after_it_from_the_app(
    crew, monkeypatch, row  # noqa: F811
) -> None:
    over, go = _bounded(crew, monkeypatch)
    slot, chat = await _made(crew)
    await _app_sends(crew, chat, "app asks")
    await async_wait_until(lambda: stream.running(crew.state, slot.key) is not None)
    await async_wait_until(lambda: any("app asks" in p for p in crew.engine.prompts))
    await _steered(crew, slot, row)
    over.set()
    go.set()
    await crew.settle(slot)
    texts = await _app_texts(crew, chat)
    assert "app asks" in texts and BEFORE in texts
    assert OVER not in texts and AFTER not in texts and STEER not in texts


@pytest.mark.asyncio
async def test_a_dropped_record_in_the_owners_own_chat_cuts_no_reply(
    crew, monkeypatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard import chat_handlers

    over, go = _bounded(crew, monkeypatch)
    slot, _chat = crew.chat()
    slot.append("user", "typed", "msg msg-u", meta={})
    slot.task = asyncio.ensure_future(
        chat_handlers._run_chat(crew.state, slot, "typed", _directive_user_origin=True)
    )
    await async_wait_until(lambda: stream.running(crew.state, slot.key) is not None)
    over.set()
    await async_wait_until(lambda: stream.running(crew.state, slot.key) is None)
    go.set()
    await crew.settle(slot)
    replies = [m for m in slot.messages if m.get("role") == "assistant"]
    assert [m.get("content") for m in replies] == [BEFORE + OVER + AFTER]
    assert not any((m.get("meta") or {}).get("afterSteer") for m in slot.messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("row", ["delivery_unclear", "cancelled_mid_write"])
async def test_in_the_owners_own_chat_a_perhaps_taken_steer_keeps_the_reply_one_row(
    crew, row  # noqa: F811
) -> None:
    from kiro_crew.dashboard import chat_handlers

    go = _replies(crew)
    slot, _chat = crew.chat()
    slot.append("user", "typed", "msg msg-u", meta={})
    slot.task = asyncio.ensure_future(
        chat_handlers._run_chat(crew.state, slot, "typed", _directive_user_origin=True)
    )
    await async_wait_until(lambda: any("typed" in p for p in crew.engine.prompts))
    await async_wait_until(lambda: stream.running(crew.state, slot.key) is not None)
    await _steered(crew, slot, row)
    go.set()
    await crew.settle(slot)
    # The turn's reply is one row; a steer the turn's end put in the queue runs after it.
    replies = [m.get("content") for m in slot.messages if m.get("role") == "assistant"]
    assert replies[0] == BEFORE + AFTER


@pytest.mark.asyncio
async def test_a_cron_jobs_steer_makes_the_apps_turn_the_owners(
    crew, monkeypatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard import session_deliver

    go = _replies(crew)
    slot, chat = await _made(crew)
    await _app_sends(crew, chat, "app asks")
    await async_wait_until(lambda: any("app asks" in p for p in crew.engine.prompts))
    record = stream.running(crew.state, slot.key)
    assert record is not None and record.starter == GRANT
    resp = await crew.http.get(_at(stream_route.PATH, chat), headers=AS_APP)
    assert resp.status == 200
    steered: list[str] = []

    async def steer(text: str, **_: Any) -> bool:
        steered.append(text)
        return True

    slot._acp_client = SimpleNamespace(supports_steer=True, steer=steer)
    # What the cron notify route hands the chat for a job's ``ctx.notify(steer=True)``.
    outcome = await session_deliver.deliver(
        crew.state,
        slot,
        "[Cron notification] a cron says",
        session_deliver.cron("job", steer=True),
        evict_oldest=True,
    )
    assert outcome == session_deliver.DELIVERED_STEERED and steered
    assert record.starter == "" and record.joined_at is not None
    asked = AsyncMock(return_value=None)
    monkeypatch.setattr(crew_api_unattended, "audited_listed_call", asked)
    monkeypatch.setattr(crew_api_unattended, "still_approvable", lambda *_a: True)
    turn = _turn(slot, {crew_api_app_chats.GRANT_META_KEY: GRANT})
    turn.state, turn.session_key = crew.state, "dashboard:" + slot.key
    turn.client = SimpleNamespace(approve_tool=lambda *_a, withdraw_if=None: True)
    assert await crew_api_unattended.approve_listed_call(turn, MagicMock(), False, {}) == ""
    assert not asked.called
    go.set()
    events = await _stream_events(resp)
    deltas = "".join(
        e.get("delta") or "" for e in events if e["type"] == "response.output_text.delta"
    )
    assert BEFORE in deltas and AFTER not in deltas
    assert events[-1]["type"] == "response.incomplete"
    await crew.settle(slot)
    texts = await _app_texts(crew, chat)
    assert "app asks" in texts and BEFORE in texts
    assert AFTER not in texts and "a cron says" not in texts


@pytest.mark.asyncio
@pytest.mark.parametrize("call", ["cancel", "run_now"])
async def test_while_a_steer_is_sent_the_app_stops_nothing_and_after_its_refusal_it_may(
    crew, call  # noqa: F811
) -> None:
    from test_crew_api_chat_cancel import _Stops

    slot, chat = await _made(crew)
    crew.engine.go.clear()
    await _app_sends(crew, chat, "app asks")
    await async_wait_until(lambda: any("app asks" in p for p in crew.engine.prompts))
    record = stream.running(crew.state, slot.key)
    waiting = await _app_sends(crew, chat, "app next", when_busy="queue")
    crew.state.sessions.stop_turn = stops = _Stops(crew)
    crew.state.sessions.is_compacting = lambda _key: False
    path, body = (
        (_at(CANCEL_PATH, chat), {"response_id": record.response_id})
        if call == "cancel"
        else (_at(RUN_QUEUED_PATH, chat, message_id=waiting["id"]), {})
    )
    let_go = _stalled_steers(slot, False)
    sending = asyncio.ensure_future(steer_into_running_turn(crew.state, slot, STEER, admission={}))
    await async_wait_until(lambda: record.steering == 1)
    refused = await _call(
        crew, "POST", path, body, status=410 if call == "cancel" else 409, headers=AS_APP
    )
    assert refused["error"]["code"] == ("response_ended" if call == "cancel" else "chat_busy")
    assert not stops.calls and record.result is None
    let_go.set()
    assert await asyncio.wait_for(sending, default_timeout()) == STEER_UNAVAILABLE
    assert record.steering == 0 and record.starter == GRANT
    took = await _call(
        crew, "POST", path, body, status=200 if call == "cancel" else 202, headers=AS_APP
    )
    assert took["status"] == ("cancelling" if call == "cancel" else "started")
    await crew.settle(slot)


class _Watched(dict):
    """A row's meta that records, at each write, whether it held the output unmarked."""

    unmarked: list[bool]

    def _saw(self) -> None:
        key = crew_api_app_chats.OUTPUT_AFTER_STEER_META_KEY
        self.unmarked.append("output" in self and key not in self)

    def __setitem__(self, name: str, value: Any) -> None:
        super().__setitem__(name, value)
        self._saw()

    def update(self, *args: Any, **kwargs: Any) -> None:
        super().update(*args, **kwargs)
        self._saw()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "when",
    [
        "while_given",
        "while_refused",
        "after_given",
        "after_refused",
        "opened_then_refused",
        "left_out_then_refused",
        "streamed_while_refused",
    ],
)
async def test_an_answer_given_while_a_steer_is_sent_or_after_it_is_not_the_apps(
    crew, when, monkeypatch  # noqa: F811
) -> None:
    # after_refused: the call was open when the steer was sent, and its answer lands once
    # the steer is refused, as an answer given during the send can. opened_then_refused:
    # the question opens while the steer is sent, and its answer lands once it is refused.
    # left_out_then_refused: so too, but the stream record is full and leaves the call out.
    left_out = when == "left_out_then_refused"
    opened = ("opened_then_refused", "left_out_then_refused")
    refused = ("while_refused", "after_refused", *opened, "streamed_while_refused")
    delivered = when not in refused
    late = when in opened
    if left_out:
        monkeypatch.setattr(stream, "MAX_PARTS", 1)
    # Streamed: the output comes in a mid-stream frame while the steer is sent, and the
    # final frame, with no output of its own, once the steer is refused.
    streamed = when == "streamed_while_refused"
    from kiro_crew.acp import types as acp

    asked, answered, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
    open_question = asyncio.Event()
    if not streamed:
        finish.set()

    async def asks(message: Any):
        crew.engine.prompts.append(str(message))
        if not late:
            yield acp.AcpEvent(kind=acp.EVENT_TOOL_CALL, tool_call_id="q1", title="ask_question")
        yield acp.AcpEvent(kind=acp.EVENT_TOOL_CALL, tool_call_id="b1", title="read notes")
        yield acp.AcpEvent(
            kind=acp.EVENT_TOOL_RESULT, tool_call_id="b1", tool_output="B OUT", tool_final=True
        )
        asked.set()
        if late:
            await open_question.wait()
            yield acp.AcpEvent(kind=acp.EVENT_TOOL_CALL, tool_call_id="q1", title="ask_question")
        await answered.wait()
        yield acp.AcpEvent(
            kind=acp.EVENT_TOOL_RESULT,
            tool_call_id="q1",
            tool_output="OWNER ANSWER",
            tool_final=not streamed,
            tool_status="in_progress" if streamed else "completed",
        )
        await finish.wait()
        if streamed:
            yield acp.AcpEvent(
                kind=acp.EVENT_TOOL_RESULT,
                tool_call_id="q1",
                tool_output="",
                tool_final=True,
                tool_status="completed",
            )
        # A closing reply, so no empty-turn retry runs the engine again.
        yield acp.AcpEvent(kind=acp.EVENT_TEXT_CHUNK, text="done")
        yield acp.AcpEvent(kind=acp.EVENT_COMPLETE, stop_reason="")

    from kiro_crew.dashboard import crew_api_chat_events

    def broadcast(kind: str, payload: Any = None, *_a: Any, **_k: Any) -> int:
        crew_api_chat_events.on_frame(crew.state, kind, payload)  # as the real one does
        return 0

    crew.state.broadcast_ws = MagicMock(side_effect=broadcast)
    crew.state.sessions.get_or_create.return_value[0].stream = asks
    slot, chat = await _made(crew)
    await _app_sends(crew, chat, "app asks")
    await asyncio.wait_for(asked.wait(), default_timeout())
    record = stream.running(crew.state, slot.key)
    assert record is not None and record.starter == GRANT

    def q1_rows() -> list[dict[str, Any]]:
        return [m for m in slot.messages if (m.get("meta") or {}).get("tool_call_id") == "q1"]

    watched = _Watched()
    watched.unmarked = []

    def watch() -> None:
        (row,) = q1_rows()
        watched.update(row["meta"])
        row["meta"] = watched
        watched.unmarked.clear()

    if not late:
        watch()
    resp = await crew.http.get(_at(stream_route.PATH, chat), headers=AS_APP)
    assert resp.status == 200
    # The owner steers; the steer hangs on stdin while the owner answers the card, or the
    # owner answers once it went in.
    let_go = _stalled_steers(slot, delivered)
    sending = asyncio.ensure_future(steer_into_running_turn(crew.state, slot, STEER, admission={}))
    await async_wait_until(lambda: record.steering == 1)
    if late:
        open_question.set()
        await async_wait_until(
            lambda: bool(q1_rows()) and (record.omitted if left_out else "q1" in record.calls)
        )
        assert "q1" not in record.calls if left_out else "q1" in record.past_app
        watch()
    if when in ("after_given", "after_refused", *opened):
        let_go.set()
        await asyncio.wait_for(asyncio.shield(sending), default_timeout())
    answered.set()
    await async_wait_until(lambda: watched.get("output") == "OWNER ANSWER")
    let_go.set()
    returns = await asyncio.wait_for(sending, default_timeout())
    assert returns == (STEER_STEERED if delivered else STEER_UNAVAILABLE)
    finish.set()
    events = await _stream_events(resp)
    await crew.settle(slot)
    # Given or refused, a steer was being sent or in when the answer landed: the app is given
    # the question without it, in its items and its stream alike.
    shown = await crew.http.get(_at(ITEMS_PATH, chat), headers=AS_APP)
    body = await shown.json()
    assert shown.status == 200, body
    calls = {i["name"]: i.get("output") for i in body["data"] if i["type"] == "mcp_call"}
    assert "B OUT" in json.dumps(events)
    leaks = {
        "items": "OWNER ANSWER" in json.dumps(body),
        "stream": "OWNER ANSWER" in json.dumps(events),
    }
    assert leaks == {"items": False, "stream": False}
    assert calls == {"ask_question": None, "read notes": "B OUT"}
    # The output and its mark are written at once: no reader sees the output unmarked.
    assert watched.unmarked and not any(watched.unmarked)
