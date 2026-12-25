"""A ``!stop`` that drops queued messages takes their ⏳ reaction off.

``_mark_queued`` puts ⏳ on a message that waits behind a running turn and
``_dispatch_queued`` takes it off when the message's own turn starts. A message the
Stop drops never reaches ``_dispatch_queued``, so without the settle clearing it the
⏳ stays on a message that will never be answered.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from kiro_crew.slack import events as slack_events
from kiro_crew.slack import events_queue
from kiro_crew.slack.events_queue import (
    _entry_owner,
    _mark_queued,
    _queue_tags,
    slack_stop_in_flight,
)
from kiro_crew.testing.wait import default_timeout

_HOURGLASS = "hourglass_flowing_sand"
_KEY = "1700000000.000100"


class _FakeSlack:
    """Holds the reactions a channel shows, as Slack does: a set per message."""

    def __init__(self, *, fail_remove_for: set[str] | None = None) -> None:
        self.shown: set[tuple[str, str, str]] = set()
        self._fail_remove_for = fail_remove_for or set()

    async def add_reaction(self, channel: str, ts: str, emoji: str) -> None:
        self.shown.add((channel, ts, emoji))

    async def remove_reaction(
        self, channel: str, ts: str, emoji: str, raise_on_error: bool = False
    ) -> None:
        if ts in self._fail_remove_for:
            # As SlackClient does: a refusal surfaces only when the caller asks for it.
            if raise_on_error:
                raise RuntimeError("slack refused the removal")
            return
        self.shown.discard((channel, ts, emoji))


class _FakeSessions:
    """The session queue contract ``slack_stop_in_flight`` relies on."""

    def __init__(self) -> None:
        self.queue: list[tuple[str, str, dict[str, Any]]] = []

    def detach_queue(self, key: str) -> tuple[Any, ...]:
        taken, self.queue = tuple(self.queue), []
        return taken

    def restore_queue(self, key: str, entries: tuple[Any, ...]) -> None:
        self.queue[:0] = list(entries)

    def clear_queue(self, key: str, owned_by: Any = None, *, only: tuple[Any, ...] | None = None):
        wanted = {id(item) for item in only or ()}
        self.queue = [item for item in self.queue if id(item) not in wanted]

    def has_session(self, key: str) -> bool:
        return True

    def dequeue(self, key: str) -> Any:
        return self.queue.pop(0) if self.queue else None


class _FakeOrch:
    """The orchestrator fields the queue and stop-hold code reads."""

    def __init__(self, slack: Any) -> None:
        self.slack = slack
        self.sessions = _FakeSessions()
        self._pending_queue: dict[str, list[Any]] = {}
        self._session_tasks: dict[str, Any] = {}
        self._handler_tasks: set[Any] = set()
        self.dashboard_state = None


def _orch(slack: _FakeSlack) -> Any:
    return _FakeOrch(slack)


async def _queue(orch: Any, ts: str, *, sender: str, channel: str = "C1", pending: bool = False):
    kwargs = {"channel": channel, "thread_ts": _KEY, **_queue_tags(sender, channel)}
    entry = (ts, f"text {ts}", kwargs)
    if pending:
        orch._pending_queue.setdefault(_KEY, []).append(entry)
    else:
        orch.sessions.queue.append(entry)
    await _mark_queued(orch, channel, ts)


async def _stop(orch: Any, sender: str, channel: str = "C1") -> None:
    async with slack_stop_in_flight(
        orch, _KEY, owner=_entry_owner(sender, channel), detach=True
    ) as went_through:
        went_through()
    # The settle spawns the removals onto the orchestrator's tasks; wait for them.
    await asyncio.gather(*list(orch._handler_tasks))


def _run(coro: Any) -> list[str]:
    """Run *coro* and return the ts of every entry the drain went on to dispatch."""
    with patch.object(slack_events, "_dispatch_queued", new=AsyncMock()) as dispatched:
        asyncio.run(asyncio.wait_for(coro, default_timeout()))
    return [call.args[2] for call in dispatched.await_args_list]


def test_a_dropped_queued_message_loses_its_hourglass() -> None:
    slack = _FakeSlack()
    orch = _orch(slack)

    async def scenario() -> None:
        await _queue(orch, "1.1", sender="U1")
        assert ("C1", "1.1", _HOURGLASS) in slack.shown
        await _stop(orch, "U1")

    _run(scenario())
    assert orch.sessions.queue == []
    assert slack.shown == set()


def test_a_pending_stash_entry_loses_its_hourglass_too() -> None:
    slack = _FakeSlack()
    orch = _orch(slack)

    async def scenario() -> None:
        await _queue(orch, "1.1", sender="U1", pending=True)
        await _stop(orch, "U1")

    _run(scenario())
    assert orch._pending_queue == {}
    assert slack.shown == set()


def test_another_members_queued_message_keeps_its_hourglass() -> None:
    slack = _FakeSlack()
    orch = _orch(slack)

    async def scenario() -> None:
        await _queue(orch, "1.1", sender="U1")
        await _queue(orch, "1.2", sender="U2")
        await _stop(orch, "U1")

    assert _run(scenario()) == ["1.2"]
    assert slack.shown == {("C1", "1.2", _HOURGLASS)}


def test_a_stop_with_nothing_queued_touches_no_reaction() -> None:
    slack = _FakeSlack()
    slack.remove_reaction = AsyncMock()  # type: ignore[method-assign]
    orch = _orch(slack)
    _run(_stop(orch, "U1"))
    slack.remove_reaction.assert_not_awaited()


def test_a_refused_removal_does_not_stop_the_rest(caplog: pytest.LogCaptureFixture) -> None:
    slack = _FakeSlack(fail_remove_for={"1.1"})
    orch = _orch(slack)

    async def scenario() -> None:
        await _queue(orch, "1.1", sender="U1")
        await _queue(orch, "1.2", sender="U1")
        await _stop(orch, "U1")

    with caplog.at_level(logging.DEBUG, logger=events_queue.logger.name):
        _run(scenario())
    assert orch.sessions.queue == []
    assert slack.shown == {("C1", "1.1", _HOURGLASS)}
    assert [r.getMessage() for r in caplog.records].count("Failed to remove queue reaction") == 1


def test_a_kept_message_is_dispatched_before_slack_answers_a_removal() -> None:
    slack = _FakeSlack()
    orch = _orch(slack)
    answer = asyncio.Event()
    asked = asyncio.Event()
    started_while_asked: list[bool] = []

    async def slow_remove(channel: str, ts: str, emoji: str, raise_on_error: bool = False) -> None:
        asked.set()
        await answer.wait()
        slack.shown.discard((channel, ts, emoji))

    async def dispatched(_orch: Any, _key: str, ts: str, *_a: Any, **_kw: Any) -> None:
        started_while_asked.append(not answer.is_set())

    async def scenario() -> None:
        await _queue(orch, "1.1", sender="U1")
        await _queue(orch, "1.2", sender="U2")
        slack.remove_reaction = slow_remove  # type: ignore[method-assign]
        async with slack_stop_in_flight(
            orch, _KEY, owner=_entry_owner("U1", "C1"), detach=True
        ) as went_through:
            went_through()
        await asyncio.wait_for(asked.wait(), default_timeout())
        answer.set()
        await asyncio.gather(*list(orch._handler_tasks))

    with patch.object(slack_events, "_dispatch_queued", new=dispatched):
        asyncio.run(asyncio.wait_for(scenario(), default_timeout()))
    assert started_while_asked == [True]
    assert slack.shown == {("C1", "1.2", _HOURGLASS)}


def test_a_channel_with_reactions_off_is_never_asked_to_remove_one() -> None:
    slack = _FakeSlack()
    slack.remove_reaction = AsyncMock()  # type: ignore[method-assign]
    orch = _orch(slack)

    async def scenario() -> None:
        await _queue(orch, "1.1", sender="U1")
        await _stop(orch, "U1")

    with patch.object(events_queue, "code_channel_no_reactions", return_value=True):
        _run(scenario())
    assert orch.sessions.queue == []
    slack.remove_reaction.assert_not_awaited()


def test_a_stop_with_no_client_published_still_settles() -> None:
    slack = _FakeSlack()
    orch = _orch(slack)

    async def scenario() -> None:
        await _queue(orch, "1.1", sender="U1")
        orch.slack = None
        await _stop(orch, "U1")

    _run(scenario())
    assert orch.sessions.queue == []
