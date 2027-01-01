"""The chat's wake-up inbox and a pull request watch's wake on MCP events.

A real inbox store and the real reader (``wake_batch.Batcher``), as ``test_wake_batch.py``
runs them. A watch wake that is not its row's wake in flight now is dropped with no turn
and leaves nothing in the inbox; one nobody can judge now waits; and nothing else that
waits in a chat is touched by the check, with MCP events on or off.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import test_wake_batch as _wb
from test_wake_batch import CHAT, NOW, Chat, _resource, _Subs, _taken_ids, _wake

from kiro_crew.dashboard import mcp_wake_held, mcp_watch_turns
from kiro_crew.dashboard.mcp_event_sink import signed_event
from kiro_crew.events.api import SOURCE_WATCH

ROW = "evs_0123456789ab"
#: The inbox, chat and resource-service fixtures of ``test_wake_batch.py``.
chat, home, key, subs = _wb.chat, _wb.home, _wb.key, _wb.subs


def _watch_wake(occurrence: str, row: str = ROW) -> dict[str, Any]:
    """A watch row's wake as the MCP source builds it (``McpSource._send_one``)."""
    source = {"kind": SOURCE_WATCH, "server": "kirocrew-watch", "event": "pull_request.changed"}
    payload = {"server": source["server"], "event": source["event"], "watch": row}
    return signed_event(
        {"id": row, "to": CHAT.inbox, "source": source}, occurrence, "red", payload, NOW
    )


def _watch_notice(seq: int) -> dict[str, Any]:
    source = {"kind": SOURCE_WATCH, "server": "kirocrew-watch", "event": "pull_request.changed"}
    payload = {"server": source["server"], "event": source["event"], "notice": "gone"}
    row = {"id": ROW, "to": CHAT.inbox, "source": source}
    return signed_event(row, f"gone_{seq}", "the watch ended", payload, NOW)


class _Source:
    """The bound source as the check asks it: *flights* by row, None before it read them."""

    def __init__(self, flights: dict[str, str] | None, *, fails: bool = False) -> None:
        self.flights, self.fails = flights, fails

    def wake_live(self, row_id: str, occurrence: str) -> bool | None:
        if self.fails:
            raise OSError("the store is busy")
        if self.flights is None:
            return None
        return self.flights.get(row_id) == occurrence


def _bound(monkeypatch: pytest.MonkeyPatch, source: _Source | None, *, on: bool = True) -> None:
    monkeypatch.setattr(mcp_watch_turns, "_SOURCE", [source] if source is not None else [])
    monkeypatch.setattr(mcp_wake_held, "_events_on", lambda: on)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "flights, ran",
    [
        ({ROW: "g1"}, ["evt_evs_0123456789ab_g1"]),  # still its row's wake in flight
        ({ROW: "g2"}, []),  # a newer wake replaced it
        ({}, []),  # the row ended, was cancelled or its budget stopped it
    ],
)
async def test_a_watch_wake_runs_only_while_it_is_its_rows_wake_in_flight(
    key: None,
    home: Path,
    chat: Chat,
    subs: Any,
    monkeypatch: pytest.MonkeyPatch,
    flights: dict[str, str],
    ran: list[str],
) -> None:
    _bound(monkeypatch, _Source(flights))
    taken, left = await _taken_ids(home, chat, subs, _Subs({}), [_watch_wake("g1")])
    assert taken == ran
    assert left == (0, 0), "a dropped wake leaves nothing waiting to come back"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source",
    [None, _Source(None), _Source({ROW: "g1"}, fails=True)],
    ids=["away", "unread", "fails"],
)
async def test_a_watch_wake_nobody_can_judge_waits_and_is_not_lost(
    key: None, home: Path, chat: Chat, subs: Any, monkeypatch: pytest.MonkeyPatch, source: Any
) -> None:
    _bound(monkeypatch, source)
    taken, left = await _taken_ids(home, chat, subs, _Subs({}), [_watch_wake("g1")])
    assert taken == [] and left == (1, 0), "set aside, asked again at the next look"


@pytest.mark.asyncio
async def test_with_mcp_events_off_a_watch_wake_runs_as_before(
    key: None, home: Path, chat: Chat, subs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bound(monkeypatch, None, on=False)
    taken, left = await _taken_ids(home, chat, subs, _Subs({}), [_watch_wake("g1")])
    assert taken == ["evt_evs_0123456789ab_g1"] and left == (0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("on", [True, False])
async def test_nothing_but_a_watch_wake_is_judged_by_its_flight(
    key: None, home: Path, chat: Chat, subs: Any, monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    """A schedule's wake, a resource wake and a watch row's own notice run as on main,
    with MCP events on (and no wake in flight anywhere) or off."""
    _bound(monkeypatch, _Source({}) if on else None, on=on)
    wakes = [_wake("sch_j_60"), _resource("rsub_a", 1), _watch_notice(3)]
    taken, left = await _taken_ids(home, chat, subs, _Subs({"rsub_a": False}), wakes)
    assert sorted(" ".join(taken).split()) == sorted(
        ["sch_j_60", "evt_rsub_a_1", "evt_evs_0123456789ab_gone_3"]
    )
    assert left == (0, 0)
