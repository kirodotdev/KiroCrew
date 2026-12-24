"""A context restart on a backend nothing compacts keeps the messages queued behind it.

``_recycle_unmanaged`` (``ACP_BACKENDS_CONTEXT_RECYCLE``, deepseek) restarts the session
when its context crosses the threshold. It goes through ``_restart_held``, the restart a
failed compaction takes: the successor starts first and takes the held session's queue,
so a channel message sent during the turn that crossed the threshold, or during the wait
for sub-agents ("Your messages are kept"), is answered by the restarted session.

Counting tests: they count queued entries, notices and shutdowns; no clocks, no sleeps.
"""

from __future__ import annotations

import asyncio
import dataclasses
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from dashboard_state_ws_helpers import state_fixture  # noqa: F401 -- requested by name

from kiro_crew.acp_backends import ACP_BACKEND_DEEPSEEK
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard.chat_compaction_notice import (
    CHANNEL_RESTART_UNCOMPACTABLE_FAILED_NOTICE,
    notice_text,
)
from kiro_crew.dashboard.state_parts.session_events import (
    _AUTO_RESTART_UNCOMPACTABLE_FAILED_NOTICE,
)
from kiro_crew.messaging.queue_drain import QUEUED_CHANNEL_KEY, register_drain, reset_drains
from kiro_crew.session import SessionManager
from kiro_crew.session_compaction import (
    COMPACT_OUTCOME_CANCELLED,
    COMPACT_OUTCOME_RESTARTED_UNCOMPACTABLE,
    COMPACT_OUTCOME_WAITING_FOR_SUBAGENTS,
)
from kiro_crew.testing.wait import async_wait_until, await_until

KEY = "telegram:chat:42"
SLACK = {QUEUED_CHANNEL_KEY: "slack"}


def _deepseek_factory(order: list[str]):
    """A deepseek-shaped provider at 92%: no ``/compact``, nothing else bounds it."""

    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        if "fail-start" in order:
            raise RuntimeError("successor could not start")
        m = AsyncMock()
        m.start = AsyncMock()
        m.shutdown = AsyncMock(side_effect=lambda: order.append("shutdown"))
        m.is_process_alive = lambda: True
        m.has_active_turn = lambda: False
        m.disown_work_dir = MagicMock()
        m.context_usage_pct = lambda: 92.0
        m.context_usage_unknown = lambda: False
        m.manual_compact_unsupported_backend = ACP_BACKEND_DEEPSEEK
        m.harness_managed_compaction_backend = None
        m.compaction_unmanaged_backend = ACP_BACKEND_DEEPSEEK
        m.capabilities = capabilities_for(ACP_BACKEND_DEEPSEEK)
        m.stream_command = MagicMock()
        return m

    return factory


class _SharedSubagent:
    """One sub-agent live on the parent's process until :meth:`finish`."""

    def __init__(self, key: str) -> None:
        self.child = SimpleNamespace(
            id="a1",
            parent_session_key=key,
            conversation_key="",
            _stop_origin="",
            _reap_reason="",
            _reap_started=False,
            done=False,
        )
        self.live = True

    @property
    def running(self):
        return [self.child] if self.live else []

    def has_live_shared_session(self, _key: str) -> bool:
        return self.live

    def finish(self) -> None:
        self.live = False

    def snapshot_teardown_children(self, _parent: str) -> tuple[str, ...]:
        return ()

    async def cancel(self, _agent_id: str) -> bool:
        self.finish()
        return True

    async def cancel_for_teardown(self, ids, *, parent_session_key, verb=""):
        return len(ids)


@pytest.fixture
def slack_drain():
    """A stand-in channel drain that dispatches by dequeuing, as the real ones do."""
    delivered: list[str] = []
    holder: dict[str, SessionManager] = {}

    async def _drain(session_key: str) -> None:
        while (entry := holder["mgr"].dequeue(session_key)) is not None:
            delivered.append(entry[0])

    register_drain("slack", _drain)
    yield holder, delivered
    reset_drains()


async def _setup(order: list[str]):
    """A deepseek channel session whose turn holds the lease, with a known resume sid."""
    mgr = SessionManager(KiroCrewConfig(), provider_factory=_deepseek_factory(order))
    mgr._compaction._deps = dataclasses.replace(
        mgr._compaction._deps,
        compact_failure_cooldown_secs=123.0,
        cotenant_wait_secs=30.0,
        cotenant_poll_secs=0.01,
    )
    notices: list[tuple[bool, str]] = []

    async def _cb(key, pct, *, success, outcome="compacted", method="native"):
        notices.append((success, outcome))

    mgr.set_compact_callback(_cb)
    provider, _, _ = await mgr.get_or_create(KEY)
    key = mgr._fold_key(KEY)
    mgr._session_map.set(key, "sid-overflowed")
    return mgr, key, mgr._sessions[key], provider, notices


async def _end_turn_over_threshold(mgr, key, provider):
    """The turn ends at 92%: the restart is scheduled, then takes the released lease."""
    assert mgr.check_context_usage(key, provider) == 92.0
    task = mgr._compaction.state.compaction_tasks[key]
    mgr.release(key)
    return task


async def _drain_background(mgr) -> None:
    while pending := [t for t in mgr._background_tasks if not t.done()]:
        await asyncio.gather(*pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_messages_queued_behind_the_threshold_turn_are_answered_by_the_successor(
    slack_drain,
):
    holder, delivered = slack_drain
    order: list[str] = []
    mgr, key, old, provider, notices = await _setup(order)
    holder["mgr"] = mgr
    try:
        assert mgr.enqueue(key, "m1", "first follow-up", **SLACK)
        assert mgr.enqueue(key, "m2", "second follow-up", **SLACK)

        task = await _end_turn_over_threshold(mgr, key, provider)
        assert await await_until(task, what="the context restart") == "recycled"
        await _drain_background(mgr)

        successor = mgr._sessions.get(key)
        assert successor is not None and successor is not old
        assert order == ["shutdown"], "the overflowed session was not shut down once"
        assert mgr._session_map._data[key]["sid"] == "", "the overflowed sid would resume"
        assert notices == [(True, COMPACT_OUTCOME_RESTARTED_UNCOMPACTABLE)]
        # The successor's drain was woken and answered both, in order.
        assert delivered == ["m1", "m2"]
        # Each permit was released once: a second release of a bounded semaphore
        # raises, and a missing one leaves it locked.
        assert not old.semaphore.locked()
        assert not successor.semaphore.locked()
    finally:
        await _drain_background(mgr)
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_message_sent_during_the_subagent_wait_is_answered(slack_drain):
    """The wait tells the chat its messages are kept; the restart keeps that promise."""
    holder, delivered = slack_drain
    order: list[str] = []
    mgr, key, old, provider, notices = await _setup(order)
    holder["mgr"] = mgr
    runs = _SharedSubagent(key)
    mgr.set_child_teardown_handler(runs)
    try:
        task = await _end_turn_over_threshold(mgr, key, provider)
        await async_wait_until(
            lambda: (False, COMPACT_OUTCOME_WAITING_FOR_SUBAGENTS) in notices,
            describe=lambda: f"notices={notices!r}",
        )
        assert old.semaphore.locked(), "premise: the restart holds the lease while it waits"
        assert mgr.enqueue(key, "m-wait", "sent while it waits", **SLACK)
        runs.finish()

        assert await await_until(task, what="the context restart") == "recycled"
        await _drain_background(mgr)

        assert mgr._sessions.get(key) is not old
        assert delivered == ["m-wait"]
        assert notices == [
            (False, COMPACT_OUTCOME_WAITING_FOR_SUBAGENTS),
            (True, COMPACT_OUTCOME_RESTARTED_UNCOMPACTABLE),
        ]
    finally:
        await _drain_background(mgr)
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_cancelled_entry_is_not_handed_to_the_successor():
    order: list[str] = []
    mgr, key, old, provider, _notices = await _setup(order)
    try:
        # Cancelled before it queued, as a channel's edit or delete can be.
        assert mgr.cancel_queued(key, "m1") is False
        assert mgr.enqueue(key, "m1", "withdrawn", force=True)
        assert mgr.enqueue(key, "m2", "kept", force=True)

        task = await _end_turn_over_threshold(mgr, key, provider)
        assert await await_until(task, what="the context restart") == "recycled"

        successor = mgr._sessions[key]
        assert successor is not old
        assert [entry[0] for entry in successor.queue] == ["m2"]
    finally:
        await _drain_background(mgr)
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_successor_that_cannot_start_keeps_the_old_session(slack_drain):
    """As on kiro-cli: key, queue and sid stay, the cooldown is armed, the failure is
    reported, and the kept queue's drain is woken."""
    holder, delivered = slack_drain
    order: list[str] = []
    mgr, key, old, provider, notices = await _setup(order)
    holder["mgr"] = mgr
    try:
        assert mgr.enqueue(key, "m1", "keep me", **SLACK)
        order.append("fail-start")

        task = await _end_turn_over_threshold(mgr, key, provider)
        assert await await_until(task, what="the context restart") == "failed"
        await _drain_background(mgr)

        assert mgr._sessions.get(key) is old
        assert "shutdown" not in order
        assert key in mgr._compaction_state.cooldown_until
        assert mgr._session_map._data[key]["sid"] == "sid-overflowed"
        assert notices == [(False, COMPACT_OUTCOME_RESTARTED_UNCOMPACTABLE)]
        assert delivered == ["m1"]
        assert not old.semaphore.locked()
    finally:
        order.remove("fail-start")
        await _drain_background(mgr)
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_stop_during_the_subagent_wait_settles_cancelled_with_no_successor():
    order: list[str] = []
    mgr, key, old, provider, notices = await _setup(order)
    runs = _SharedSubagent(key)
    mgr.set_child_teardown_handler(runs)
    try:
        task = await _end_turn_over_threshold(mgr, key, provider)
        await async_wait_until(
            lambda: (False, COMPACT_OUTCOME_WAITING_FOR_SUBAGENTS) in notices,
            describe=lambda: f"notices={notices!r}",
        )
        assert mgr.enqueue(key, "m1", "sent while it waits", force=True)
        assert mgr.note_stop(key) is True

        assert await await_until(task, what="the restart settling") == "cancelled"

        assert mgr._sessions.get(key) is old
        assert order == []
        assert [entry[0] for entry in old.queue] == ["m1"]
        assert notices[-1] == (False, COMPACT_OUTCOME_CANCELLED)
        assert not old.semaphore.locked()
    finally:
        runs.finish()
        await _drain_background(mgr)
        await mgr.close_all()


@pytest.mark.parametrize("namespace, new_cmd", [("telegram", "/new"), ("slack", "`!new`")])
def test_a_channel_is_not_offered_compact_when_the_restart_did_not_start(namespace, new_cmd):
    text = notice_text(
        namespace, 92.0, success=False, outcome=COMPACT_OUTCOME_RESTARTED_UNCOMPACTABLE
    )

    assert text == CHANNEL_RESTART_UNCOMPACTABLE_FAILED_NOTICE.format(pct=92.0, new_cmd=new_cmd)
    assert "compact now" not in text and "/compact" not in text and "!compact" not in text


@pytest.mark.asyncio
async def test_the_dashboard_row_is_not_offered_compact_when_the_restart_did_not_start(state):
    slot = state.get_or_create_slot("chat-1")
    state.broadcast_context_usage = MagicMock()
    state.wire_session_compact_callback()
    cb = state.sessions.set_compact_callback.call_args[0][0]

    await cb(
        "dashboard:chat-1", 92.0, success=False, outcome=COMPACT_OUTCOME_RESTARTED_UNCOMPACTABLE
    )

    assert slot.messages[-1]["content"] == _AUTO_RESTART_UNCOMPACTABLE_FAILED_NOTICE.format(
        pct=92.0
    )
    assert "/compact" not in slot.messages[-1]["content"]
    state.broadcast_context_usage.assert_not_called()
