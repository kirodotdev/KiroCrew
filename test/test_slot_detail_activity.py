"""The slot-detail read carries the session's ``activity``, the list ``session_status`` reports.

A turn can end while the sub-agents it started keep working, so the read's
``running`` is false while the session still owns work that will report back:
a running sub-agent, one that finished and has not reported yet, a queued spawn.
A reader that polls one slot (an app, ``get_slot_history``) learns this only from
this read. The value is ``session_activity``'s, the snapshot session control and
the Crew Mode workers read, so the readers agree.
"""

from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.session_activity import session_activity


class _Subs:
    """Sub-agent manager stand-in: the in-memory reads ``session_activity`` makes."""

    def __init__(
        self,
        running: dict[str, list[dict]] | None = None,
        current: set[str] | frozenset[str] = frozenset(),
        queued: dict[str, int] | None = None,
    ) -> None:
        self.running = running
        self.current = current
        self.queued = queued or {}
        self.asked: list[str] = []

    def running_agents_for(self, session_key: str) -> list[dict] | None:
        self.asked.append(session_key)
        if self.running is None:
            return None
        return list(self.running.get(session_key, []))

    def has_current_execution_for(self, session_key: str) -> bool:
        return session_key in self.current

    def published_queued_depths(self) -> dict[str, int]:
        return dict(self.queued)

    def published_queued_labels(self) -> dict[str, dict]:
        return {}


async def _detail(state, slot_key: str) -> dict:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.get(f"/api/chat/slots/{slot_key}")
        assert resp.status == 200
        return await resp.json()


_CASES = {
    "idle": (lambda p: _Subs(running={}), []),
    "running": (lambda p: _Subs(running={p: [{"id": "a1"}]}, current={p}), ["subagents"]),
    # The run record is done and its report has not reached the parent yet: only the
    # manager's execution probe still sees it.
    "done-not-reported": (lambda p: _Subs(running={}, current={p}), ["subagents"]),
    "queued": (lambda p: _Subs(running={}, queued={p: 2}), ["subagents_queued"]),
    "running-and-queued": (
        lambda p: _Subs(running={p: [{"id": "a1"}]}, current={p}, queued={p: 1}),
        ["subagents", "subagents_queued"],
    ),
    # A spawn parked on its approval card is not execution.
    "parked-on-approval": (
        lambda p: _Subs(running={p: [{"id": "a1", "awaitingSpawnApproval": True}]}),
        [],
    ),
    # A probe that cannot answer is unknown, never idle.
    "probe-failed": (lambda p: _Subs(running=None), ["unknown"]),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_CASES), ids=list(_CASES))
async def test_detail_reports_the_sessions_activity(tmp_path, monkeypatch, case):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    parent = effective_session_key(slot)
    make, expected = _CASES[case]
    subs = make(parent)
    state.subagents = subs

    body = await _detail(state, "s1")
    asked = list(subs.asked)

    assert body.get("activity") == expected
    assert body.get("activity") == list(session_activity(state, slot))
    # The turn has ended: only ``activity`` says the session still owns work.
    assert body["running"] is False
    # The read asked on the session's effective key, not the bare slot key.
    assert asked and set(asked) == {parent}


@pytest.mark.asyncio
async def test_detail_reports_no_activity_without_a_manager(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    state.subagents = None

    body = await _detail(state, "s1")

    assert body.get("activity") == []
