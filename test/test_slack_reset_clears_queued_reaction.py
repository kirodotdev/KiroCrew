"""A Slack stop that resets the session takes the ⏳ off the queued messages it drops.

``test_slack_stop_clears_queued_reaction.py`` covers a soft ``!stop``, whose dropped
entries reach ``_settle_stop_hold``. An escalated stop that reset the session drops
its entries before the hold settles (``!stop``'s hard outcome in ``events.py`` and
``went_through(reset=True)`` for the agent-session Stop), so they never reached
the settle's removal and the ⏳ stayed on messages that will never be answered.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from slack_events_coverage_helpers import _fresh_trusted_bot_turn_ledger  # noqa: F401
from slack_events_coverage_helpers import _isolated_home_fixture  # noqa: F401
from slack_events_coverage_helpers import _mock_sel_fixture  # noqa: F401
from slack_events_coverage_helpers import _event, _make_orch
from test_slack_stop_clears_queued_reaction import (
    _HOURGLASS,
    _KEY,
    _FakeSlack,
    _orch,
    _queue,
)

from kiro_crew.slack import events as ev
from kiro_crew.slack.events_queue import _entry_owner, _queue_tags, slack_stop_in_flight
from kiro_crew.testing.wait import default_timeout


def _run(coro: Any) -> list[str]:
    with patch.object(ev, "_dispatch_queued", new=AsyncMock()) as dispatched:
        asyncio.run(asyncio.wait_for(coro, default_timeout()))
    return [call.args[2] for call in dispatched.await_args_list]


async def _reset_stop(orch: Any, sender: str, **kw: Any) -> None:
    async with slack_stop_in_flight(
        orch, _KEY, owner=_entry_owner(sender, "C1"), detach=True, **kw
    ) as went_through:
        went_through(reset=True)
    # The removals are spawned onto the orchestrator's tasks; wait for them.
    await asyncio.gather(*list(orch._handler_tasks))


class TestResetStopHold:
    def test_a_reset_drops_everybodys_queued_messages_and_their_hourglass(self) -> None:
        slack = _FakeSlack()
        orch = _orch(slack)

        async def scenario() -> None:
            await _queue(orch, "1.1", sender="U1")
            await _queue(orch, "1.2", sender="U2")
            await _queue(orch, "1.3", sender="U2", pending=True)
            await _reset_stop(orch, "U1")

        assert _run(scenario()) == []
        assert orch.sessions.queue == []
        assert slack.shown == set()

    def test_a_scoped_reset_keeps_the_hourglass_of_a_thread_it_did_not_reset(self) -> None:
        slack = _FakeSlack()
        orch = _orch(slack)

        async def scenario() -> None:
            await _queue(orch, "1.1", sender="U1")
            await _queue(orch, "1.2", sender="U1")
            await _reset_stop(orch, "U1", addresses=lambda _kw: False)

        # Nothing is addressed: no entry is dropped, so every ⏳ stays and is dispatched.
        assert _run(scenario()) == ["1.1", "1.2"]
        assert slack.shown == {("C1", "1.1", _HOURGLASS), ("C1", "1.2", _HOURGLASS)}

    def test_a_soft_stop_still_clears_only_the_stoppers_hourglass(self) -> None:
        slack = _FakeSlack()
        orch = _orch(slack)

        async def scenario() -> None:
            await _queue(orch, "1.1", sender="U1")
            await _queue(orch, "1.2", sender="U2")
            async with slack_stop_in_flight(
                orch, _KEY, owner=_entry_owner("U1", "C1"), detach=True
            ) as went_through:
                went_through()
            await asyncio.gather(*list(orch._handler_tasks))

        assert _run(scenario()) == ["1.2"]
        assert slack.shown == {("C1", "1.2", _HOURGLASS)}


class TestBangStopHardOutcome:
    @staticmethod
    async def _bang_stop(sender: str, *, shared: bool = False) -> MagicMock:
        orch = _make_orch()
        orch.sessions.has_session = MagicMock(return_value=True)
        orch.sessions.stop_turn = AsyncMock(return_value="hard")
        queued = ("5.1", "queued", {"channel": "D1", **_queue_tags("U_OWNER", "D1")})
        stashed = ("5.2", "stashed", {"channel": "D1", **_queue_tags("U_OWNER", "D1")})
        orch.sessions.detach_queue = MagicMock(return_value=(queued,))
        orch._pending_queue = {"100.0": [stashed]}
        orch._session_tasks = {"100.0": asyncio.get_running_loop().create_future()}
        before = set(ev._bg_tasks)
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.is_owner", return_value=True):
                with patch("kiro_crew.slack.events.is_shared_listed", return_value=shared):
                    await ev._route_message(orch, _event(text="!stop", user=sender), ev.SeenCache())
        # Only this test's own background work: an earlier test's loop is closed.
        while pending := [t for t in ev._bg_tasks - before if not t.done()]:
            await asyncio.wait_for(asyncio.gather(*pending), default_timeout())
        return orch

    @pytest.mark.asyncio
    async def test_an_escalated_stop_takes_the_hourglass_off_what_it_drops(
        self, _mock_sel: Any
    ) -> None:
        orch = await self._bang_stop("U_OWNER")

        removed = sorted(c.args[1] for c in orch.slack.remove_reaction.await_args_list)
        assert removed == ["5.1", "5.2"]
        assert {c.args[2] for c in orch.slack.remove_reaction.await_args_list} == {_HOURGLASS}

    @pytest.mark.asyncio
    async def test_a_shared_users_escalated_stop_leaves_the_owners_hourglass(
        self, _mock_sel: Any
    ) -> None:
        # The owner's messages are put back, not dropped, so their ⏳ stays.
        orch = await self._bang_stop("U_SHARED", shared=True)

        orch.slack.remove_reaction.assert_not_awaited()
