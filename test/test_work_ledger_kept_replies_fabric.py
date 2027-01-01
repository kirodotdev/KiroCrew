"""With the runtime fabric on, a ledger write is kept for its resend on a full replay table.

The replay table (``session_control_replay``) answers a write that is sent again from its
first reply, for 128 replies of one caller and 1024 in all. A conductor that accepts a
large board makes more writes than that inside the table's window, and each one past a
limit would run unkept: sent again, it would be written twice. The caller of a ledger
write waits for its answer before its next one, so only a newest write can be sent again,
and the oldest finished ledger write gives its place up.
"""

from __future__ import annotations

import asyncio
import itertools
from types import SimpleNamespace
from typing import Any

import pytest
from test_session_control_lost_reply import _reply, _request, _run_as
from test_work_report_lost_reply import (  # noqa: F401 - the fixtures ride along
    CONDUCTOR,
    WORKER,
    _bound_item,
    _events,
    _first_reply_lost,
    _ledger,
    gw,
)

from kiro_crew import mcp_work
from kiro_crew.dashboard import session_control_replay as replay
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

WRITE, REPORT = "work_ledger_record", "work_report"
ME, OTHER = "dashboard:chat-1-100", "dashboard:chat-2-100"


class _Posts:
    """Posts to the replay table alone; each runs for real once and is then replayed."""

    def __init__(self) -> None:
        self.ran: list[int] = []

    async def __call__(self, op: str, n: int, caller: str = ME, run: Any = None) -> str:
        """How write *n* of *caller* was answered: ``first``, ``unsaved`` or ``replayed``."""

        async def _admit(_request: Any, _op: str, _body: dict[str, Any]) -> None:
            return None

        request = _request(None, None, "/api", {"n": n, "request_id": f"{n:032x}"}, caller)
        answer = await replay.once(request, op, run or _run_as(self.ran, n), readmit=_admit)
        return str(_reply(answer)[1]["replay"])


@pytest.fixture
def posts(monkeypatch: pytest.MonkeyPatch) -> _Posts:
    """The table with its own clock: each look at it is one second after the last."""
    seconds = itertools.count(1.0)
    monkeypatch.setattr(replay, "time", SimpleNamespace(monotonic=lambda: next(seconds)))
    return _Posts()


@pytest.fixture
def places(monkeypatch: pytest.MonkeyPatch):
    """``places(own, in_all)``: the two limits, small."""

    def _set(own: int, in_all: int = replay.MAX_KEPT_REPLIES) -> None:
        monkeypatch.setattr(replay, "MAX_KEPT_REPLIES_PER_CALLER", own)
        monkeypatch.setattr(replay, "MAX_KEPT_REPLIES", in_all)

    return _set


@pytest.mark.asyncio
@pytest.mark.parametrize("op", [WRITE, REPORT])
async def test_at_the_callers_limit_its_oldest_ledger_write_gives_its_place_up(posts, places, op):
    places(own=3)
    assert [await posts(op, n) for n in (1, 2, 3, 4, 5)] == ["first"] * 5

    assert [await posts(op, n) for n in (3, 4, 5)] == ["replayed"] * 3
    assert posts.ran == [1, 2, 3, 4, 5]
    assert len(replay._kept) == 3, "the limit holds"


@pytest.mark.asyncio
async def test_the_oldest_is_the_first_to_finish_not_the_first_to_start(posts, places):
    """A write that held the board longer than its client waits is the one sent again."""
    places(own=3)
    go = asyncio.Event()

    async def _slow():
        await go.wait()
        return await _run_as(posts.ran, 1)()

    slow = asyncio.create_task(posts(WRITE, 1, run=_slow))
    await async_wait_until(lambda: len(replay._kept) == 1)
    assert [await posts(WRITE, n) for n in (2, 3)] == ["first"] * 2
    go.set()
    assert await await_until(slow, what="the slow write") == "first"

    assert await posts(WRITE, 4) == "first"

    assert [await posts(WRITE, n) for n in (1, 3, 4)] == ["replayed"] * 3
    assert posts.ran == [2, 3, 1, 4]


@pytest.mark.asyncio
async def test_a_running_ledger_write_keeps_its_place(posts, places):
    places(own=1)
    go = asyncio.Event()

    async def _slow():
        await go.wait()
        return await _run_as(posts.ran, 1)()

    slow = asyncio.create_task(posts(WRITE, 1, run=_slow))
    await async_wait_until(lambda: len(replay._kept) == 1)

    assert await posts(WRITE, 2) == "unsaved"

    resent = asyncio.create_task(posts(WRITE, 1))
    go.set()
    both = await await_until(asyncio.gather(slow, resent), what="the slow write and its resend")
    assert both == ["first", "replayed"]
    assert posts.ran == [2, 1]


@pytest.mark.asyncio
async def test_a_session_control_reply_keeps_its_place_and_may_take_a_ledger_writes(posts, places):
    """Session control's replies leave by age alone."""
    places(own=3)
    for op, n in (("send", 1), (WRITE, 2), ("create", 3)):
        assert await posts(op, n) == "first"

    assert await posts("send", 4) == "first", "the ledger write's place"

    assert await posts(WRITE, 5) == "unsaved", "no ledger write is left to drop"
    replays = [await posts(op, n) for op, n in (("send", 1), ("create", 3), ("send", 4))]
    assert replays == ["replayed"] * 3


@pytest.mark.asyncio
async def test_on_a_full_table_anyones_oldest_ledger_write_goes(posts, places):
    places(own=3, in_all=3)
    for n, caller in ((1, OTHER), (2, ME), (3, OTHER)):
        assert await posts(REPORT, n, caller) == "first"

    assert await posts(WRITE, 4) == "first"

    assert await posts(WRITE, 4) == "replayed"
    assert await posts(REPORT, 2) == "replayed"
    assert await posts(REPORT, 3, OTHER) == "replayed"
    assert posts.ran == [1, 2, 3, 4]


@pytest.mark.asyncio
async def test_a_caller_at_its_own_limit_never_takes_another_callers_place(posts, places):
    """One caller in a loop cannot use up the room the other callers' resends depend on."""
    places(own=2, in_all=4)
    for n, caller in ((1, OTHER), (2, ME), (3, ME), (4, OTHER)):
        assert await posts(WRITE, n, caller) == "first"

    assert [await posts(WRITE, n) for n in (5, 6, 7)] == ["first"] * 3
    assert [await posts(WRITE, n, OTHER) for n in (1, 4)] == ["replayed"] * 2

    for n in (8, 9):  # session control's replies fill this caller's places for good
        assert await posts("send", n) == "first"
    assert await posts(WRITE, 10) == "unsaved"
    assert [await posts(WRITE, n, OTHER) for n in (1, 4)] == ["replayed"] * 2


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_off")
async def test_off_a_full_table_keeps_what_it_holds(posts, places):
    places(own=1)
    assert await posts(WRITE, 1) == "first"
    assert await posts(WRITE, 2) == "unsaved"
    assert await posts(WRITE, 2) == "unsaved"
    assert await posts(WRITE, 1) == "replayed"
    assert posts.ran == [1, 2, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("limit", "caller", "tool", "args", "kind"),
    [
        (
            "MAX_KEPT_REPLIES_PER_CALLER",
            CONDUCTOR,
            "work_ledger_record",
            {"action": "decide", "decision": "take option A"},
            "decision",
        ),
        (
            "MAX_KEPT_REPLIES",
            WORKER,
            "work_report",
            {"status": "question", "summary": "options A/B/C"},
            "report",
        ),
    ],
)
async def test_a_write_whose_reply_was_lost_lands_once_on_a_full_table(
    gw, monkeypatch, limit, caller, tool, args, kind  # noqa: F811
):
    """Through the real tool and routes, with one place, which the conductor's goal took."""
    item_id = await _bound_item()
    monkeypatch.setattr(replay, limit, 1)
    monkeypatch.setattr(mcp_work, "_strict_caller", lambda: (CONDUCTOR, ""))
    goal = {"action": "goal", "goal": "b067", "round": 2}
    assert "Recorded goal" in await asyncio.to_thread(
        mcp_work._call_tool_inner, "work_ledger_record", goal
    )
    assert len(replay._kept) == 1
    monkeypatch.setattr(mcp_work, "_strict_caller", lambda: (caller, ""))
    if tool == "work_ledger_record":
        args = {**args, "item_id": item_id}

    answer = await _first_reply_lost(gw, tool, args)

    assert answer.startswith("Recorded"), answer
    assert "Warning" not in answer, answer
    assert len(_events(item_id, kind)) == 1
