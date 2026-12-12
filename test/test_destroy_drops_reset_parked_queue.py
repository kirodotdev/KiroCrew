"""``destroy`` ends what a recycling ``reset`` parked for the key's successor.

A recycling ``reset`` parks the popped session's queued follow-ups (channel messages a
person sent while the turn ran) and starts a background respawn to deliver them
(``_park_reset_queue``, ``_respawn_as``). ``destroy`` is the permanent end of a
conversation: it deletes the session-map entry and unlinks the live queue. Two orders
must not bring the destroyed conversation back:

1. ``destroy`` lands while the reset is still awaiting the old provider's shutdown.
   The reset's respawn must not then start a NEW agent process for the destroyed key
   and answer the destroyed conversation's follow-up.
2. The reset's respawn failed (the provider would not start), so the follow-ups stay
   parked. After ``destroy``, the NEXT session on the key -- a new conversation, even
   under another agent -- must not start by answering them, and their staged files go.

``remove`` and ``discard_conversation`` in the same window keep today's behaviour:
both keep the conversation going (``remove`` resumes it, a new conversation keeps
its queued messages), so the respawn still delivers the follow-up. A reset with
nothing in between still respawns (``test_compaction_stop_declined.py``).

Counts provider starts and queue entries; waits on events and on the background
tasks, never on a clock.
"""

from __future__ import annotations

import asyncio

import pytest
from compaction_stop_declined_helpers import _clear_channel_decline_markers  # noqa: F401
from compaction_stop_declined_helpers import KEY, _Compact, _factory

from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager
from kiro_crew.testing.wait import async_wait_until, await_until


async def _background_settled(mgr: SessionManager) -> None:
    await async_wait_until(
        lambda: not mgr._background_tasks,
        describe=lambda: f"background tasks still running: {mgr._background_tasks!r}",
    )


class _SlowFirstShutdown:
    """A provider factory whose FIRST provider's shutdown blocks until released,
    so a teardown verb can land while a reset is still stopping it."""

    def __init__(self) -> None:
        self.agents_started: list[str | None] = []
        self.shutdown_entered = asyncio.Event()
        self.shutdown_release = asyncio.Event()
        self._inner = _factory(_Compact(), [])

    def __call__(self, session_key=None, agent=None, channel_id=None, **kwargs):
        provider = self._inner(
            session_key=session_key, agent=agent, channel_id=channel_id, **kwargs
        )
        self.agents_started.append(agent)
        if len(self.agents_started) == 1:

            async def _slow_shutdown():
                self.shutdown_entered.set()
                await self.shutdown_release.wait()

            provider.shutdown.side_effect = _slow_shutdown
        return provider


async def _teardown_during_a_parking_reset(verb: str):
    """Run *verb* on the key while a reset that parked a follow-up awaits the old
    provider's shutdown. Returns the manager, the folded key, the factory and the
    number of provider starts when the verb returned."""
    factory = _SlowFirstShutdown()
    mgr = SessionManager(KiroCrewConfig(), provider_factory=factory)
    await mgr.get_or_create(KEY, agent="research-agent")
    key = mgr._fold_key(KEY)
    mgr.release(key)
    assert mgr.enqueue(key, "ts-2", "a follow-up sent while the turn ran", force=True)

    reset = asyncio.ensure_future(mgr.reset(KEY))
    try:
        await await_until(factory.shutdown_entered, what="the reset reaching the provider shutdown")
        await getattr(mgr, verb)(KEY)
        starts_at_verb = len(factory.agents_started)
    finally:
        factory.shutdown_release.set()
        await reset
    await _background_settled(mgr)
    return mgr, key, factory, starts_at_verb


@pytest.mark.asyncio
async def test_a_destroy_during_a_parking_reset_starts_no_successor():
    from kiro_crew import session_lifecycle as sl

    mgr, key, factory, starts_at_destroy = await _teardown_during_a_parking_reset("destroy")
    try:
        assert (
            len(factory.agents_started) == starts_at_destroy
        ), f"a provider was started for the destroyed key: {factory.agents_started!r}"
        assert key not in mgr._sessions, "the destroyed conversation has a live session again"
        assert not sl._parked_queue.get(key), "the destroyed conversation's follow-up is kept"
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["remove", "discard_conversation"])
async def test_a_remove_or_discard_during_a_parking_reset_still_delivers_the_follow_up(verb):
    """Pinned as it is: neither verb ends the conversation's queued messages."""
    from kiro_crew import session_lifecycle as sl

    mgr, key, factory, starts_at_verb = await _teardown_during_a_parking_reset(verb)
    try:
        assert factory.agents_started[starts_at_verb:] == ["research-agent"]
        assert [e[0] for e in mgr._sessions[key].queue] == ["ts-2"]
        assert not sl._parked_queue.get(key)
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_destroy_drops_follow_ups_a_failed_respawn_left_parked(tmp_path):
    from kiro_crew import session_lifecycle as sl

    starts_refused = {"on": False}
    inner = _factory(_Compact(), [])

    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        if starts_refused["on"]:
            raise RuntimeError("the agent would not start")
        return inner(session_key=session_key, agent=agent, channel_id=channel_id, **kwargs)

    staged = tmp_path / "photo.png"
    staged.write_bytes(b"x")
    mgr = SessionManager(KiroCrewConfig(), provider_factory=factory)
    try:
        await mgr.get_or_create(KEY, agent="research-agent")
        key = mgr._fold_key(KEY)
        mgr.release(key)
        assert mgr.enqueue(key, "ts-2", "old follow-up", force=True, image_temp_paths=[str(staged)])
        starts_refused["on"] = True
        await mgr.reset(KEY)
        await _background_settled(mgr)
        assert [e[0] for e in sl._parked_queue.get(key, [])] == ["ts-2"], "precondition"

        await mgr.destroy(KEY)

        starts_refused["on"] = False
        await mgr.get_or_create(KEY, agent="another-agent")
        adopted = [e[0] for e in mgr._sessions[key].queue]
        mgr.release(key)
        assert (
            adopted == []
        ), f"the new conversation adopted the destroyed one's follow-ups: {adopted}"
        assert not staged.exists(), "the destroyed follow-up's staged file was kept"
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_destroy_during_the_respawns_own_start_leaves_nothing_to_answer(tmp_path):
    """A known limit: a destroy that lands while the reset's respawn is already
    starting cannot stop that start, so an empty successor may register. It must
    adopt nothing from the deleted conversation, and the staged file must go."""
    from kiro_crew import session_lifecycle as sl

    starts: list[str | None] = []
    start_entered = asyncio.Event()
    start_release = asyncio.Event()
    inner = _factory(_Compact(), [])

    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        provider = inner(session_key=session_key, agent=agent, channel_id=channel_id, **kwargs)
        starts.append(agent)
        if len(starts) == 2:

            async def _slow_start(*_a, **_kw):
                start_entered.set()
                await start_release.wait()

            provider.start.side_effect = _slow_start
        return provider

    staged = tmp_path / "photo.png"
    staged.write_bytes(b"x")
    mgr = SessionManager(KiroCrewConfig(), provider_factory=factory)
    try:
        await mgr.get_or_create(KEY, agent="research-agent")
        key = mgr._fold_key(KEY)
        mgr.release(key)
        assert mgr.enqueue(key, "ts-2", "old follow-up", force=True, image_temp_paths=[str(staged)])
        await mgr.reset(KEY)
        await await_until(start_entered, what="the respawn's own provider start")
        destroy = asyncio.ensure_future(mgr.destroy(KEY))
        try:
            await async_wait_until(destroy.done, describe=lambda: "destroy did not return")
        finally:
            start_release.set()
        await destroy
        await _background_settled(mgr)

        assert not sl._parked_queue.get(key), "the deleted conversation's follow-up is kept"
        assert not staged.exists(), "the deleted follow-up's staged file was kept"
        live = mgr._sessions.get(key)
        assert live is None or list(live.queue) == [], f"successor queue: {list(live.queue)}"
        await mgr.get_or_create(KEY)
        try:
            assert list(mgr._sessions[key].queue) == []
        finally:
            mgr.release(key)
    finally:
        start_release.set()
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_destroy_drops_what_a_forced_stops_failed_handoff_parked(tmp_path):
    """The same key through both paths: a forced Stop whose successor fails parks
    bob's and carol's messages in arrival order; a destroy then drops both."""
    from compaction_stop_declined_helpers import _setup

    from kiro_crew import session_lifecycle as sl
    from kiro_crew.messaging.queue_drain import QUEUED_OWNER_KEY, entries_queued_by
    from kiro_crew.session_lifecycle import force_stop_keeping_others

    mgr, key, _compact, _order, _notices = await _setup()
    files = {name: tmp_path / f"{name}.png" for name in ("b", "c")}
    for path in files.values():
        path.write_bytes(b"x")
    assert mgr.enqueue(key, "ts-a", "alice's", force=True, **{QUEUED_OWNER_KEY: "alice"})
    assert mgr.enqueue(
        key,
        "ts-b",
        "bob's",
        force=True,
        image_temp_paths=[str(files["b"])],
        **{QUEUED_OWNER_KEY: "bob"},
    )
    lifecycle = mgr._lifecycle_boundary()
    real_abort = lifecycle._send_abort_for_session

    async def _abort_then_admit(k, session):
        assert mgr.enqueue(
            key,
            "ts-c",
            "carol's, sent during the stop",
            force=True,
            image_temp_paths=[str(files["c"])],
            **{QUEUED_OWNER_KEY: "carol"},
        )
        await real_abort(k, session)

    lifecycle._send_abort_for_session = _abort_then_admit  # type: ignore[method-assign]
    real_get_or_create = mgr.get_or_create
    failing = {"on": True}

    async def _get_or_create(k, **kw):
        if failing["on"]:
            raise RuntimeError("provider did not start")
        return await real_get_or_create(k, **kw)

    mgr.get_or_create = _get_or_create  # type: ignore[method-assign]
    try:
        assert await force_stop_keeping_others(mgr, KEY, entries_queued_by("alice")) is True
        await _background_settled(mgr)
        assert [e[0] for e in sl._parked_queue[key]] == ["ts-b", "ts-c"], "precondition"

        await mgr.destroy(KEY)

        assert key not in sl._parked_queue
        assert not files["b"].exists() and not files["c"].exists(), "staged files were kept"
        failing["on"] = False
        await mgr.get_or_create(KEY)
        try:
            assert list(mgr._sessions[key].queue) == []
        finally:
            mgr.release(key)
    finally:
        await mgr.close_all()


class _RefusesAgent(_SlowFirstShutdown):
    """As :class:`_SlowFirstShutdown`, but refuses to start *refused* agents while
    ``refusing`` is set, so a later conversation's own respawn fails and leaves its
    follow-up parked under the key."""

    def __init__(self, refused: str) -> None:
        super().__init__()
        self.refused = refused
        self.refusing = False

    def __call__(self, session_key=None, agent=None, channel_id=None, **kwargs):
        if self.refusing and agent == self.refused:
            raise RuntimeError("the agent would not start")
        return super().__call__(
            session_key=session_key, agent=agent, channel_id=channel_id, **kwargs
        )


async def _a_later_conversation_parks_under_the_key(mgr, factory, key) -> None:
    """After a destroy: a new conversation on the same chat, under another agent,
    queues a follow-up, fails and is reset; its own respawn cannot start, so its
    follow-up stays parked under the key."""
    await mgr.get_or_create(KEY, agent="other-agent")
    mgr.release(key)
    assert mgr.enqueue(key, "ts-b", "the new conversation's follow-up", force=True)
    factory.refusing = True
    await mgr.reset(KEY)
    await async_wait_until(
        lambda: not any(
            getattr(t.get_coro(), "__name__", "") != "reset" for t in mgr._background_tasks
        ),
        describe=lambda: f"background tasks: {mgr._background_tasks!r}",
    )


@pytest.mark.asyncio
async def test_a_destroyed_conversations_respawn_never_takes_a_later_ones_follow_ups():
    """The respawn a reset scheduled for a destroyed conversation
    must not start under that conversation's agent for follow-ups a LATER conversation
    on the same chat parked while the old process was still stopping."""
    from kiro_crew import session_lifecycle as sl

    factory = _RefusesAgent(refused="other-agent")
    cfg = KiroCrewConfig()
    cfg.session.pool_size = 0
    mgr = SessionManager(cfg, provider_factory=factory)
    try:
        await mgr.get_or_create(KEY, agent="research-agent")
        key = mgr._fold_key(KEY)
        mgr.release(key)
        assert mgr.enqueue(key, "ts-a", "the old conversation's follow-up", force=True)
        first = asyncio.ensure_future(mgr.reset(KEY))
        try:
            await await_until(factory.shutdown_entered, what="the old provider's shutdown")
            await mgr.destroy(KEY)
            await _a_later_conversation_parks_under_the_key(mgr, factory, key)
            assert [e[0] for e in sl._parked_queue.get(key, [])] == ["ts-b"], "precondition"
            starts_before_release = len(factory.agents_started)
        finally:
            factory.shutdown_release.set()
            await first
        await _background_settled(mgr)

        late_starts = factory.agents_started[starts_before_release:]
        assert "research-agent" not in late_starts, (
            "the destroyed conversation's agent was started for a later conversation's "
            f"follow-up: {late_starts!r}"
        )
        live = mgr._sessions.get(key)
        assert live is None or live.agent != "research-agent"
    finally:
        sl._parked_queue.pop(mgr._fold_key(KEY), None)
        await mgr.close_all()
