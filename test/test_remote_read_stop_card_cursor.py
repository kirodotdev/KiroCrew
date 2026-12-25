"""A ``read`` with ``crew=`` polled with ``since`` across a Stop pressed mid-reply.

The peer answers ``GET api/chat/slots/{slot}`` with its collapsed wire rows. A
soft Stop appends a stop card while the reply is still held back or still
streaming; when the cancelled turn's segment flushes, ``_flush_segment`` lands
the finished reply BEFORE that card, so the card moves one place down. A cursor
taken between the two must still see every row once: the reply, then the card.

The peer here is a real dashboard state served by the real page handler; only
``peer_call`` is replaced, by a call into that handler.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard.chat_api.turn_stop import _open_stop_event_card
from kiro_crew.dashboard.chat_handlers import stop_slot_turn
from kiro_crew.dashboard.chat_runner import _flush_segment
from kiro_crew.dashboard.handlers import remote_dispatch_routes as crew

REPLY = "Here is the partial report"
SLOT = "chat-77"


class _LiveTurn:
    """A turn task that has not finished, so the peer reports ``running``."""

    def done(self) -> bool:
        return False


#: The peer calls of one test; ``second`` rewrites the answer to the second call.
_WIRE: dict = {"calls": [], "second": None}


@asynccontextmanager
async def _peer(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(SLOT)
    _WIRE.update(calls=[], second=None)
    async with TestClient(TestServer(_make_app(state))) as client:

        async def _call(mgr, instance_id, method, path, *, params=None, body=None):
            assert method == "GET"
            _WIRE["calls"].append((path, dict(params or {})))
            resp = await client.get("/" + path, params=params or {})
            answer = resp.status, json.loads(await resp.text())
            if _WIRE["second"] is not None and len(_WIRE["calls"]) == 2:
                return _WIRE["second"](*answer)
            return answer

        monkeypatch.setattr(crew, "peer_call", _call)
        yield state, slot


async def _read(since=None, limit=20):
    return await crew._read(None, "inst-lab", SLOT, limit, since)


def _served(*reads) -> list[tuple[str, str]]:
    return [(m["role"], m["content"][:12]) for r in reads for m in r["messages"]]


async def _settled() -> list[tuple[str, str]]:
    return _served(await _read())


def _start(slot, *, tool: bool) -> None:
    slot.append("user", "write the report", "msg msg-u")
    slot.task = _LiveTurn()
    if tool:
        slot.append("tool", "read_file report.md", "tool")


def _end_turn(state, slot) -> None:
    _flush_segment(state, slot, REPLY, broadcast=False)
    slot.task = None


@pytest.mark.asyncio
async def test_a_stop_while_the_whole_reply_is_held_back_misses_no_row(tmp_path, monkeypatch):
    async with _peer(tmp_path, monkeypatch) as (state, slot):
        _start(slot, tool=False)
        _open_stop_event_card(slot, "stopping")

        tail = await _read()
        assert [m["role"] for m in tail["messages"]] == ["user", "system"]
        assert "next_since" not in tail, "a tail read of a running session issues no cursor"

        first = await _read(since=0)
        _end_turn(state, slot)
        second = await _read(since=first["next_since"])

        assert _served(first, second) == await _settled()
        assert [r for r, _ in _served(first, second)] == ["user", "assistant", "system"]
        assert first["streaming"] is True


@pytest.mark.asyncio
async def test_a_stop_during_a_tool_call_with_text_after_the_card_misses_no_row(
    tmp_path, monkeypatch
):
    async with _peer(tmp_path, monkeypatch) as (state, slot):
        _start(slot, tool=True)
        _open_stop_event_card(slot, "stopping")
        slot.append("chunk", "the partial report", "")

        first = await _read(since=0)
        _end_turn(state, slot)
        second = await _read(since=first["next_since"])

        assert _served(first, second) == await _settled()
        assert [r for r, _ in _served(first, second)] == ["user", "tool", "assistant", "system"]


@pytest.mark.asyncio
async def test_an_idle_peer_serves_its_trailing_stop_card_at_once(tmp_path, monkeypatch):
    async with _peer(tmp_path, monkeypatch) as (state, slot):
        _start(slot, tool=True)
        _open_stop_event_card(slot, "stopping")
        slot.task = None

        out = await _read(since=0)

        assert [m["role"] for m in out["messages"]] == ["user", "tool", "system"]
        assert out["next_since"] == out["total"] == 3
        assert "streaming" not in out


@pytest.mark.asyncio
async def test_an_in_flight_row_before_the_card_keeps_the_cursor_there(tmp_path, monkeypatch):
    async with _peer(tmp_path, monkeypatch) as (state, slot):
        _start(slot, tool=True)
        slot.append("chunk", "the partial report", "")
        _open_stop_event_card(slot, "stopping")

        first = await _read(since=0)
        assert first["next_since"] == 2, "the cursor stops at the streaming fold"
        _end_turn(state, slot)
        second = await _read(since=first["next_since"])

        assert _served(first, second) == await _settled()


@pytest.mark.asyncio
async def test_a_page_that_ends_at_the_card_before_total_waits_there(tmp_path, monkeypatch):
    async with _peer(tmp_path, monkeypatch) as (state, slot):
        _start(slot, tool=True)
        _open_stop_event_card(slot, "stopping")
        slot.append("chunk", "the partial report", "")

        first = await _read(since=0, limit=3)
        assert first["total"] == 4, "the page [0, 3) ends before the streaming fold"
        assert [m["role"] for m in first["messages"]] == ["user", "tool"]
        assert first["next_since"] == 2
        _end_turn(state, slot)
        second = await _read(since=first["next_since"], limit=3)

        assert _served(first, second) == await _settled()


@pytest.mark.asyncio
async def test_a_one_row_page_holding_only_the_card_waits_until_the_peer_is_idle(
    tmp_path, monkeypatch
):
    async with _peer(tmp_path, monkeypatch) as (state, slot):
        _start(slot, tool=False)
        _open_stop_event_card(slot, "stopping")

        held = await _read(since=1, limit=1)
        assert held["messages"] == [] and held["next_since"] == 1

        _end_turn(state, slot)
        reads = [await _read(since=1, limit=1)]
        reads.append(await _read(since=reads[-1]["next_since"], limit=1))

        assert _served(*reads) == (await _settled())[1:]
        assert reads[-1]["next_since"] == 3


async def _walk(limit: int) -> tuple[list[tuple[str, str]], list[tuple]]:
    """Read from 0 with ``since`` at *limit* rows a page until the cursor reaches the end."""
    since, served, trace = 0, [], []
    for _ in range(12):
        out = await _read(since=since, limit=limit)
        served += _served(out)
        trace.append((since, [m["role"] for m in out["messages"]], out["next_since"]))
        if out["next_since"] == out["total"]:
            break
        since = out["next_since"]
    return served, trace


def _old_card_then_a_running_turn(state, slot) -> None:
    """[user, reply, card, user, tool] with the peer running: the card is settled."""
    slot.append("user", "write the report", "msg msg-u")
    slot.task = _LiveTurn()
    _open_stop_event_card(slot, "stopping")
    _flush_segment(state, slot, REPLY, broadcast=False)
    slot.task = None
    slot.append("user", "now the summary", "msg msg-u2")
    slot.task = _LiveTurn()
    slot.append("tool", "read_file report.md", "tool")


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [1, 3])
async def test_an_old_settled_card_is_passed_while_a_later_turn_runs(tmp_path, monkeypatch, limit):
    async with _peer(tmp_path, monkeypatch) as (state, slot):
        _old_card_then_a_running_turn(state, slot)

        served, trace = await _walk(limit)

        assert served == await _settled(), trace
        assert [r for r, _ in served] == ["user", "assistant", "system", "user", "tool"]


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [1, 2])
async def test_two_cards_of_one_turn_are_each_served_once(tmp_path, monkeypatch, limit):
    async with _peer(tmp_path, monkeypatch) as (state, slot):

        async def _acked(key, *, force=False, preserve_queue=False, owned_by=None, **cbs):
            on_soft = cbs.get("on_soft")
            if on_soft is not None:
                await on_soft()
            return "soft"

        monkeypatch.setattr(state.sessions, "stop_turn", _acked)
        slot.append("user", "write the report", "msg msg-u")
        slot.task = _LiveTurn()
        slot.append("tool", "read_file report.md", "tool")
        await stop_slot_turn(state, slot)
        await stop_slot_turn(state, slot)
        _flush_segment(state, slot, REPLY, broadcast=False)
        slot.task = None
        slot.append("user", "now the summary", "msg msg-u2")
        slot.task = _LiveTurn()
        slot.append("tool", "read_file summary.md", "tool")

        served, trace = await _walk(limit)

        assert served == await _settled(), trace
        assert len(served) == 7


_UNUSABLE = {
    "refused": lambda status, payload: (500, {"error": "peer failed"}),
    "not_an_object": lambda status, payload: (200, ["not", "an", "object"]),
    "cut_past_since": lambda status, payload: (status, {**payload, "next_before": 3}),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("second", _UNUSABLE.values(), ids=list(_UNUSABLE))
async def test_an_unusable_wider_answer_waits_at_the_card_and_skips_nothing(
    tmp_path, monkeypatch, second
):
    async with _peer(tmp_path, monkeypatch) as (state, slot):
        _start(slot, tool=True)
        _open_stop_event_card(slot, "stopping")
        slot.append("chunk", "the partial report", "")
        _WIRE["second"] = second

        held = await _read(since=2, limit=1)

        assert len(_WIRE["calls"]) == 2
        assert held["messages"] == [] and held["next_since"] == 2

        _WIRE["second"] = None
        _end_turn(state, slot)
        reads = [await _read(since=2, limit=1)]
        reads.append(await _read(since=reads[-1]["next_since"], limit=1))

        assert _served(*reads) == (await _settled())[2:]


@pytest.mark.asyncio
@pytest.mark.parametrize("scene,since", [("no card", 0), ("card at total", 1), ("idle", 1)])
async def test_a_read_with_nothing_to_widen_is_one_peer_call(tmp_path, monkeypatch, scene, since):
    async with _peer(tmp_path, monkeypatch) as (state, slot):
        _start(slot, tool=scene == "no card")
        if scene != "no card":
            _open_stop_event_card(slot, "stopping")
        if scene == "idle":
            slot.task = None
            slot.append("user", "now the summary", "msg msg-u2")

        await _read(since=since, limit=1)

        assert len(_WIRE["calls"]) == 1


@pytest.mark.asyncio
async def test_a_held_card_asks_once_more_and_serves_no_row_past_the_page(tmp_path, monkeypatch):
    async with _peer(tmp_path, monkeypatch) as (state, slot):
        _old_card_then_a_running_turn(state, slot)

        out = await _read(since=2, limit=1)

        assert [m["role"] for m in out["messages"]] == ["system"]
        assert out["next_since"] == 3
        path = f"api/chat/slots/{SLOT}"
        assert _WIRE["calls"] == [
            (path, {"limit": "1", "before": "3"}),
            (path, {"limit": "9", "before": "11"}),
        ]
