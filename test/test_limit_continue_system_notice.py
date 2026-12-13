"""A system notice row landing in a chat that waits for its usage limit to reset.

``limit_continue.limit_reset_of`` decides whether the chat still ends on the limit
row the wait was armed on. A session status row (a compaction notice, or a Task
Runner notice the run posts back to the chat it was started from) is not the chat
moving on. A session switch or reload row follows a person's own change and still
ends the wait. The watchdog's recycle notice is the common one: a large chat's idle
process tree is recycled soon after its turn stops on the limit. The wait must
still continue the chat once when the limit resets, and a press after the notice
must still arm it.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.dashboard import limit_continue
from kiro_crew.dashboard.state_parts.session_events import _SESSION_RECYCLED_NOTICE
from kiro_crew.dashboard.system_notices import (
    SESSION_RELOAD_KIND,
    SESSION_SWITCH_KIND,
    TASKRUNNER_NOTICE_KIND,
)
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import await_until

START = 1_800_000_000


def _limit_row(reset_epoch: int) -> dict:
    iso = datetime.fromtimestamp(reset_epoch, tz=timezone.utc).isoformat()
    return {"role": "error", "content": "limit", "meta": {"kind": "usage_limit", "reset_at": iso}}


class _Chat:
    def __init__(self, key: str, rows: list[dict]) -> None:
        self.key = key
        self.messages = rows
        self._queue: list[dict] = []
        self._turns_started = 0
        self.executor = ""


@pytest.fixture(autouse=True)
def clock(_floor_monkeypatch):
    clock = ManualClock(START)
    clock.install(_floor_monkeypatch, limit_continue)
    yield clock
    for key in list(limit_continue._ARMED):
        limit_continue.cancel(key)
    limit_continue._STARTED.clear()


@pytest.fixture
def resume(_floor_monkeypatch) -> AsyncMock:
    go = AsyncMock(return_value="resumed")
    _floor_monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.continue_slot_turn", go)
    return go


async def _drain() -> None:
    while limit_continue._FIRING:
        await await_until(
            asyncio.gather(*list(limit_continue._FIRING)), what="a continue under way to finish"
        )


#: The rows the gateway appends to an idle chat with no turn: the watchdog's recycle
#: notice (``session_events._on_recycled``: an RSS recycle of the idle tree, or a
#: runtime the reconciler found gone) and a Task Runner run's notice to the chat it
#: was started from (``task_run_notices.post_to_origin_tab``).
NOTICES = [
    {
        "role": "assistant",
        "content": _SESSION_RECYCLED_NOTICE.format(reason="tree rss=1700MB exceeds 1536MB"),
        "meta": {"kind": "compaction", "notice": "session_recycled"},
    },
    {
        "role": "assistant",
        "content": "[run] Step 2 process died\nThe step's agent runtime ended.",
        "meta": {"kind": TASKRUNNER_NOTICE_KIND, "task_id": "t1"},
    },
]
IDS = ["watchdog_recycle_notice", "taskrunner_notice"]


@pytest.mark.parametrize("notice", NOTICES, ids=IDS)
def test_a_system_notice_after_the_limit_row_is_not_the_chat_moving_on(notice):
    rows = [{"role": "user", "content": "go"}, _limit_row(START + 3600), dict(notice)]
    assert limit_continue.limit_reset_of(rows) == START + 3600


@pytest.mark.parametrize("kind", [SESSION_SWITCH_KIND, SESSION_RELOAD_KIND])
def test_a_switch_or_reload_row_after_the_limit_row_still_ends_the_wait(kind):
    switched = {"role": "assistant", "content": "Workspace switched to b.", "meta": {"kind": kind}}
    rows = [{"role": "user", "content": "go"}, _limit_row(START + 3600), switched]
    assert limit_continue.limit_reset_of(rows) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("notice", NOTICES, ids=IDS)
async def test_the_armed_wait_still_continues_once_after_a_system_notice(clock, resume, notice):
    slot = _Chat("s1", [{"role": "user", "content": "go"}, _limit_row(START + 3600)])
    state = SimpleNamespace(_slots={"s1": slot}, push_slots_update=lambda: None)
    armed = limit_continue.arm(state, slot, START + 3600)
    # A notice lands while the chat waits; no turn starts.
    slot.messages.append(dict(notice))
    clock.advance(3600 + limit_continue.RESUME_MARGIN_SECS)
    limit_continue._wake(state, armed)
    await _drain()
    assert resume.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("notice", NOTICES, ids=IDS)
async def test_the_slot_frame_keeps_the_armed_wait_after_a_system_notice(notice):
    slot = _Chat("s1", [{"role": "user", "content": "go"}, _limit_row(START + 3600)])
    state = SimpleNamespace(_slots={"s1": slot}, push_slots_update=lambda: None)
    limit_continue.arm(state, slot, START + 3600)
    slot.messages.append(dict(notice))
    # The next slot frame (``slots_frame`` reads this) still says when it resumes,
    # and reading it does not drop the wait.
    assert limit_continue.armed_resume_iso(slot) is not None
    assert "s1" in limit_continue._ARMED


@pytest.mark.asyncio
@pytest.mark.parametrize("notice", NOTICES, ids=IDS)
async def test_the_button_pressed_after_a_system_notice_arms_the_wait(notice):
    # The card still offers "Continue automatically" (the limit row is the newest
    # error row); the press must arm the wait, not answer that the chat moved on.
    slot = _Chat("s1", [{"role": "user", "content": "go"}, _limit_row(START + 3600), dict(notice)])
    slot.agent = ""
    state = SimpleNamespace(_slots={"s1": slot}, push_slots_update=lambda: None)
    app = web.Application()
    app["state"] = state
    app.router.add_post(
        "/api/chat/slots/{slot}/limit-continue", limit_continue.api_chat_slot_limit_continue
    )
    async with TestClient(TestServer(as_owner(app))) as client:
        response = await await_until(
            asyncio.ensure_future(client.post("/api/chat/slots/s1/limit-continue"))
        )
        body = await response.json()
    assert body.get("ok") is True, body
    assert "s1" in limit_continue._ARMED
