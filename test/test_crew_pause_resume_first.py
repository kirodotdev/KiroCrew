"""Resume all runs the turn the pause stopped before any turn no person asked for.

The stopped turn can still be ending when the person presses Resume all. What starts on its
own in that window, and what other senders queued while the crew was paused, waits behind it
and then runs once. A person's own words go first, and a person's Stop ends the obligation.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state
from crew_pause_store import forget_and_reload, isolate_pause_store

from kiro_crew import crew_mode, crew_pause
from kiro_crew.dashboard import chat_handlers, chat_runner
from kiro_crew.dashboard.chat_delivery import TURN_ACTOR_META_KEY
from kiro_crew.dashboard.chat_utils import (
    CRON_NOTIFICATION_KIND,
    SUBAGENT_COMPLETION_KIND,
    SYNTHETIC_RECOVERY_KIND,
    TEXT_INJECTED_META_KEY,
    effective_session_key,
)
from kiro_crew.dashboard.handlers import crew_pause as handler
from kiro_crew.dashboard.recovery_replays import ReplayFamily, replays_of
from kiro_crew.testing.wait import async_wait_until

ROOT, KEY = "chat-root", "chat-w1"


class _Looks:
    """``asyncio`` for Resume all, whose wait between two looks at a slot the test ends."""

    def __init__(self) -> None:
        self.waiting = asyncio.Event()
        self.again = asyncio.Event()
        self.again.set()

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)

    async def sleep(self, _secs: float) -> None:
        self.waiting.set()
        await asyncio.sleep(0)
        await self.again.wait()


@pytest.fixture(params=[ROOT, KEY], ids=["root", "member"])
def desk(tmp_path, monkeypatch, request):
    """A paused crew whose *slot* (the root, or its worker) was stopped mid-turn."""
    return _desk(tmp_path, monkeypatch, request.param)


@pytest.fixture
def root_desk(tmp_path, monkeypatch):
    return _desk(tmp_path, monkeypatch, ROOT)


def _desk(tmp_path, monkeypatch, key: str) -> Any:
    isolate_pause_store(monkeypatch, tmp_path / "work-ledger" / "crew-pause.json")
    monkeypatch.setattr(crew_mode, "persisted_parents", lambda: {})
    monkeypatch.setattr(crew_pause, "slot_is_pause_root", lambda slot: slot.key == ROOT)
    monkeypatch.setattr(handler, "_gate", AsyncMock(return_value=None))
    looks = _Looks()
    monkeypatch.setattr(handler, "asyncio", looks)
    monkeypatch.setattr(handler, "_SETTLE_TRIES", 10**7)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.subagents = None
    slots = {k: state.get_or_create_slot(k) for k in (ROOT, KEY)}
    slot = slots[key]
    slot.append("user", "write the report", "msg msg-u")
    slot.append("assistant", "working on it", "msg msg-a")
    turns: list[str] = []

    async def _run(state: Any, slot: Any, prompt: str, **_kw: Any) -> None:
        slot._turns_started += 1
        turns.append(prompt)
        await asyncio.sleep(0)
        # A turn's own tail: the next queued entry starts from here.
        await chat_runner._start_next_queued_turn(state, slot)

    monkeypatch.setattr(chat_runner, "_run_chat", _run)
    monkeypatch.setattr("kiro_crew.dashboard.chat._run_chat", _run)
    return SimpleNamespace(state=state, slot=slot, turns=turns, run=_run, looks=looks)


def _pause(desk: Any, *, ending: bool = False) -> None:
    """Pause all stopped the slot's turn; with *ending* that turn still tears down."""
    crew_pause.pause(ROOT, [KEY], [desk.slot.key])
    if ending:
        desk.ending = asyncio.Event()

        async def _stopping() -> None:
            await desk.ending.wait()
            await chat_runner._start_next_queued_turn(desk.state, desk.slot)

        desk.slot.task = asyncio.ensure_future(_stopping())


async def _resume(desk: Any) -> dict[str, Any]:
    app = web.Application()
    app["state"] = desk.state
    req = make_mocked_request("POST", "/x", app=app, match_info={"slot": ROOT})
    return json.loads((await handler.api_crew_resume(req)).text)


async def _press_continue(desk: Any) -> int:
    """The member's own Continue; the status it answered."""
    app = web.Application()
    app["state"] = desk.state
    req = make_mocked_request("POST", "/x", app=app, match_info={"slot": KEY})
    return (await chat_handlers.api_chat_slot_continue(req)).status


async def _resuming(desk: Any) -> asyncio.Task[dict[str, Any]]:
    """Resume all, stopped at the point where the record is gone and the turn still ends."""
    task = asyncio.ensure_future(_resume(desk))
    await async_wait_until(lambda: crew_pause.record(ROOT) is None or task.done())
    assert not task.done()
    return task


async def _settle(desk: Any) -> list[str]:
    await async_wait_until(lambda: not desk.slot.running and not desk.state._background_tasks)
    return ["continued" if _continues(t) else t for t in desk.turns]


def _continues(prompt: str) -> bool:
    return prompt in (chat_handlers._MANUAL_RESUME_MSG, chat_handlers._MANUAL_CONTINUE_MSG)


def _peer(desk: Any, text: str = "peer") -> bool:
    return desk.slot.enqueue_or_run_prompt(text, desk.run, desk.state)


def _queue_peer(desk: Any) -> None:
    desk.slot.queue_append("auto")


def _queue_app(desk: Any) -> None:
    desk.slot.queue_append("auto", meta={"turn_actor": "app"}, directive_user_origin=False)


def _queue_cron(desk: Any) -> None:
    desk.slot.queue_append("auto", kind=CRON_NOTIFICATION_KIND)


def _queue_report(desk: Any) -> None:
    desk.slot.queue_append(
        "auto", kind=SUBAGENT_COMPLETION_KIND, meta={TEXT_INJECTED_META_KEY: True}
    )


_QUEUED = [_queue_peer, _queue_app, _queue_cron, _queue_report]


@pytest.mark.parametrize("queue", _QUEUED)
@pytest.mark.asyncio
async def test_what_queued_on_its_own_while_paused_follows_the_stopped_turn(desk, queue):
    _pause(desk)
    queue(desk)
    await _resume(desk)
    assert await _settle(desk) == ["continued", "auto"]
    assert crew_pause.record(ROOT) is None and not desk.slot._queue


@pytest.mark.parametrize("queue", _QUEUED)
@pytest.mark.asyncio
async def test_the_ending_turns_own_tail_does_not_start_it_first(desk, queue):
    _pause(desk, ending=True)
    queue(desk)
    resume = await _resuming(desk)
    desk.ending.set()
    await resume
    assert await _settle(desk) == ["continued", "auto"]


def _queue_revoked_retry(desk: Any) -> None:
    """The stopped turn's own retry, queued before the pause's Stop moved the Stop count."""
    qid = desk.slot.queue_insert(0, "retry", kind=SYNTHETIC_RECOVERY_KIND)
    replays_of(desk.slot).arm(
        ReplayFamily.ENGINE_RETRY,
        entry_id=qid,
        session_key=effective_session_key(desk.slot),
        stop_gen=desk.slot._stop_generation,
        session_stop_gen=0,
    )
    desk.slot._stopping = True
    desk.slot._stopping = False


@pytest.mark.parametrize("ending", [False, True], ids=["ended", "ending"])
@pytest.mark.parametrize("queue", [None, *_QUEUED])
@pytest.mark.asyncio
async def test_the_stopped_turn_goes_on_when_the_pause_revoked_its_retry(desk, queue, ending):
    _pause(desk, ending=ending)
    if queue:
        queue(desk)
    _queue_revoked_retry(desk)
    if ending:
        resume = await _resuming(desk)
        desk.ending.set()
        await resume
    else:
        await _resume(desk)
    assert await _settle(desk) == ["continued", *(["auto"] if queue else [])]
    assert crew_pause.record(ROOT) is None and not desk.slot._queue


@pytest.mark.parametrize("queue", [None, *_QUEUED])
@pytest.mark.asyncio
async def test_a_pause_in_a_jobs_turn_goes_on_with_the_failed_message(desk, monkeypatch, queue):
    """A job's turn ran before the retry of a failed message. The pause stops both, and
    Resume all goes on once: the chat's own message, never the retry beside it."""
    desk.slot.append("user", "add the summary", "msg msg-u")
    if queue:
        queue(desk)
    meta = {TURN_ACTOR_META_KEY: "user", chat_runner._RECOVERY_TURN_META_KEY: "t1"}
    desk.slot.queue_insert(0, "retry", kind=SYNTHETIC_RECOVERY_KIND, meta=meta)
    monkeypatch.setattr(chat_runner, "_waiting_job_wake", lambda *_a: wake)
    wake = object()
    job = asyncio.Event()

    async def _job_turn() -> None:
        await job.wait()
        await chat_runner._start_next_queued_turn(desk.state, desk.slot)

    def _spawn(_state: Any, slot: Any) -> None:
        slot.task = asyncio.ensure_future(_job_turn())

    monkeypatch.setattr(chat_runner, "_spawn_agent_turn", _spawn)
    assert await chat_runner._start_next_queued_turn(
        desk.state, desk.slot, predecessor_actor="user", predecessor_turn_id="t1"
    )
    crew_pause.pause(ROOT, [KEY], [desk.slot.key])
    desk.slot._stopping = True
    desk.slot._stopping = False
    resume = await _resuming(desk)
    job.set()
    await resume

    assert await _settle(desk) == ["continued", *(["auto"] if queue else [])]
    assert crew_pause.record(ROOT) is None and not desk.slot._queue


@pytest.mark.parametrize("queue", _QUEUED)
@pytest.mark.asyncio
async def test_a_members_own_continue_stands_in_for_the_retry_the_pause_revoked(
    tmp_path, monkeypatch, queue
):
    desk = _desk(tmp_path, monkeypatch, KEY)
    _pause(desk)
    queue(desk)
    _queue_revoked_retry(desk)
    assert await _press_continue(desk) == 200
    assert await _settle(desk) == ["continued", "auto"]


@pytest.mark.parametrize("retry", [True, False], ids=["revoked-retry", "no-retry"])
@pytest.mark.parametrize("queue", _QUEUED)
@pytest.mark.asyncio
async def test_a_members_own_continue_after_a_refused_one_still_runs_first(
    tmp_path, monkeypatch, queue, retry
):
    """The refused press already dropped the retry, so only what queued itself is left."""
    desk = _desk(tmp_path, monkeypatch, KEY)
    _pause(desk)
    queue(desk)
    if retry:
        _queue_revoked_retry(desk)
    real = chat_handlers.continue_slot_turn
    refusal = chat_handlers.SlotContinueRefusal("children run", "slot_subagents_running")
    monkeypatch.setattr(chat_handlers, "continue_slot_turn", AsyncMock(side_effect=refusal))
    assert await _press_continue(desk) == 409
    assert await _settle(desk) == [] and KEY in crew_pause.record(ROOT)["stopped"]

    monkeypatch.setattr(chat_handlers, "continue_slot_turn", real)
    assert await _press_continue(desk) == 200
    assert await _settle(desk) == ["continued", "auto"]


@pytest.mark.asyncio
async def test_a_persons_words_replace_the_retry_the_pause_revoked(desk):
    _pause(desk)
    desk.slot.queue_append("typed", directive_user_origin=True)
    _queue_revoked_retry(desk)
    await _resume(desk)
    assert await _settle(desk) == ["typed"]
    assert [m["content"] for m in desk.slot.messages if m.get("role") == "notice"] == [
        "ℹ️ Auto-continue cancelled — the turn was stopped, nothing was run."
    ]


@pytest.mark.asyncio
async def test_messages_sent_during_resume_wait_and_keep_their_order(desk):
    _pause(desk, ending=True)
    _peer(desk, "one")
    desk.looks.again.clear()
    resume = await _resuming(desk)
    await desk.looks.waiting.wait()
    desk.ending.set()
    await desk.slot.task
    # The slot is free and Resume has not looked yet: the window an automatic turn took.
    assert not desk.slot.running
    assert _peer(desk, "two") is False
    desk.looks.again.set()
    await resume
    assert await _settle(desk) == ["continued", "one", "two"]


@pytest.mark.asyncio
async def test_every_automatic_start_asks_the_same_question(root_desk):
    from kiro_crew.dashboard import mate_welcome, session_deliver, terminal_run_wake

    desk = root_desk
    _pause(desk)
    assert crew_pause.holds_automatic(desk.slot)
    crew_pause.resume(ROOT)
    with crew_pause.resuming_root(ROOT):
        assert not crew_pause.holds_slot(desk.slot) and crew_pause.holds_automatic(desk.slot)
        assert terminal_run_wake._idle(desk.state, desk.slot) is False
        assert (
            mate_welcome.dispatch_hidden_turn(desk.state, desk.slot, "auto", human_seen=False)
            is False
        )
        peer = session_deliver.peer(steer=False, start_only=True)
        assert (
            await session_deliver.deliver(desk.state, desk.slot, "auto", peer)
            == session_deliver.NOT_DELIVERED
        )
        assert desk.turns == []
        # The owner's own words from a channel are a person's: they go first.
        owner = session_deliver.peer(steer=False, start_only=True, owner=True)
        assert (
            await session_deliver.deliver(desk.state, desk.slot, "typed", owner)
            == session_deliver.DELIVERED_TURN
        )
        await desk.slot.task
    assert not crew_pause.holds_automatic(desk.slot)
    assert terminal_run_wake._idle(desk.state, desk.slot) is True
    assert desk.turns == ["typed"]


@pytest.mark.parametrize("lands", ["before", "while preparing"])
@pytest.mark.asyncio
async def test_a_patrol_wake_waits_for_the_turn_a_resume_owes(monkeypatch, lands):
    from test_autonudge_dashboard_fire import _fake_spawn, _loop, _orchestrator
    from test_autonudge_dashboard_fire import _slot as nudge_slot

    from kiro_crew.slack import gateway as gw

    orch = _orchestrator()
    orch.dashboard_state.get_slot = MagicMock(return_value=nudge_slot("chat-1-1785"))
    owed = [lands == "before"]
    monkeypatch.setattr(crew_pause, "resume_owes", lambda slot: owed[0])

    async def _admits(_loop: Any, _slot: Any) -> bool:
        owed[0] = True
        return True

    orch._dashboard_mode_admits = _admits
    spawn = _fake_spawn()
    with (
        patch.object(gw, "spawn_guarded_turn", spawn),
        patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
    ):
        assert await orch._fire_dashboard_nudge(_loop()) is False
    assert spawn.calls == []
    orch.autonudge_svc.remove.assert_not_awaited()


@pytest.mark.parametrize("at", ["paused", "resuming"])
@pytest.mark.asyncio
async def test_the_persons_queued_words_still_run_first(desk, at):
    _pause(desk, ending=True)

    def _type() -> None:
        desk.slot.queue_append("typed", directive_user_origin=True)

    if at == "paused":
        _type()
    resume = await _resuming(desk)
    if at == "resuming":
        _type()
    desk.ending.set()
    body = await resume
    # They carry the thread on, so the stopped turn gets no Continue of its own.
    assert await _settle(desk) == ["typed"]
    assert body["paused"] is False


# ── it never waits for ever ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_refused_continue_pauses_again_and_loses_nothing(desk, monkeypatch):
    _pause(desk)
    _queue_peer(desk)
    real = chat_handlers.continue_slot_turn

    async def _refuse(*_a: Any, **_k: Any) -> str:
        raise chat_handlers.SlotContinueRefusal("children run", "slot_subagents_running")

    monkeypatch.setattr(chat_handlers, "continue_slot_turn", _refuse)
    body = await _resume(desk)
    assert body["paused"] is True and body["failed"] == ([KEY] if desk.slot.key == KEY else [ROOT])
    assert await _settle(desk) == []
    assert desk.slot.key in crew_pause.record(ROOT)["stopped"]
    monkeypatch.setattr(chat_handlers, "continue_slot_turn", real)
    await _resume(desk)
    assert await _settle(desk) == ["continued", "auto"]


@pytest.mark.asyncio
async def test_a_resume_that_dies_frees_the_slot(desk, monkeypatch):
    _pause(desk, ending=True)
    resume = await _resuming(desk)
    monkeypatch.setattr(crew_pause, "forget_resuming", MagicMock(side_effect=RuntimeError("disk")))
    assert crew_pause.holds_automatic(desk.slot)
    resume.cancel()
    with pytest.raises((asyncio.CancelledError, RuntimeError)):
        await resume
    # The mark left with the route, though nothing cleared what it still owed.
    assert crew_pause._resuming and not crew_pause.holds_automatic(desk.slot)
    desk.ending.set()
    await _settle(desk)


@pytest.mark.asyncio
async def test_a_tab_closed_during_resume_frees_its_key(desk):
    _pause(desk, ending=True)
    resume = await _resuming(desk)
    old = desk.state._slots.pop(desk.slot.key)
    desk.ending.set()
    await resume
    assert not crew_pause.holds_automatic(old) and crew_pause.record(ROOT) is None
    desk.slot = desk.state.get_or_create_slot(old.key)
    assert _peer(desk) is True
    assert await _settle(desk) == ["peer"]


@pytest.mark.asyncio
async def test_a_continued_turn_that_ends_before_resume_does_still_hands_on_the_queue(
    desk, monkeypatch
):
    """The other members can keep the Resume going long after this turn ended."""
    _pause(desk)
    _queue_peer(desk)
    real = crew_pause.forget_resuming

    def _late(keys: list[str], **kw: Any) -> bool:
        if not kw:
            return True  # this member's own write has not landed yet
        return real(keys, **kw)

    monkeypatch.setattr(crew_pause, "forget_resuming", _late)
    await _resume(desk)
    assert await _settle(desk) == ["continued", "auto"]


@pytest.mark.asyncio
async def test_a_summary_the_resume_held_back_is_asked_for_again(desk, monkeypatch):
    asked: list[Any] = []
    monkeypatch.setattr(
        chat_runner, "_arm_synthesis_recheck", lambda _state, slot: asked.append(slot)
    )
    _pause(desk)
    desk.slot._pending_synthesis = True

    async def _ends_at_once(*_a: Any, **_k: Any) -> str:
        assert crew_pause.holds_automatic(desk.slot)  # so that turn's end starts no summary
        return "turn"

    monkeypatch.setattr(chat_handlers, "continue_slot_turn", _ends_at_once)
    await _resume(desk)
    await _settle(desk)
    assert asked == [desk.slot]


@pytest.mark.asyncio
async def test_what_waited_does_not_join_a_turn_on_the_linked_session(desk):
    """Pause all leaves a turn that waits for the person running, so Resume meets it."""
    _link(desk)
    crew_pause.pause(ROOT, [KEY], [])
    _queue_peer(desk)
    await _resume(desk)
    assert await _settle(desk) == []
    assert [item["content"] for item in desk.slot._queue] == ["auto"]


# ── Stop wins ──────────────────────────────────────────────────────────────────


async def _stop(desk: Any) -> dict[str, Any]:
    from kiro_crew.dashboard.chat_api.turn_stop import stop_slot_turn_for_person

    desk.state.sessions.stop_turn = AsyncMock(return_value="soft")
    return await stop_slot_turn_for_person(
        desk.state, desk.slot, person=True, source="dashboard", escalate=False
    )


@pytest.mark.parametrize("queued", [False, True])
@pytest.mark.parametrize("when", ["ending", "ended"])
@pytest.mark.asyncio
async def test_stop_after_resume_ends_the_owed_turn(desk, when, queued):
    _pause(desk, ending=True)
    if queued:
        _queue_peer(desk)
    desk.looks.again.clear()
    resume = await _resuming(desk)
    await desk.looks.waiting.wait()
    if when == "ended":
        desk.ending.set()
        await desk.slot.task
        assert desk.turns == []
    await _stop(desk)
    desk.slot._stop_state = "idle"
    desk.ending.set()
    desk.looks.again.set()
    body = await resume
    assert body["paused"] is False and body["failed"] == []
    # What waited is not the stopped turn: it runs, as after any Stop.
    assert await _settle(desk) == (["auto"] if queued else [])
    assert crew_pause.record(ROOT) is None
    crew_pause.pause(ROOT, [KEY], [])
    await _resume(desk)
    forget_and_reload()
    assert await _settle(desk) == (["auto"] if queued else [])


@pytest.mark.asyncio
async def test_stop_while_paused_ends_the_owed_turn(desk):
    _pause(desk)
    await _stop(desk)
    await _resume(desk)
    assert await _settle(desk) == []


@pytest.mark.asyncio
async def test_stop_between_continue_and_its_start_wins(desk, monkeypatch):
    _pause(desk)
    _queue_peer(desk)

    async def _stop_meanwhile(state: Any, slot: Any) -> bool:
        if not desk.turns and chat_runner.is_synthetic_recovery_item(slot._queue[0]):
            await _stop(desk)
        return False

    monkeypatch.setattr(chat_runner, "_purge_superseded_continuations", _stop_meanwhile)
    await _resume(desk)
    assert await _settle(desk) == ["auto"]


def _link(desk: Any) -> None:
    """The slot's chat runs a turn on its linked channel session, with no task here."""
    desk.slot.linked_session_key = "slack:1.2"
    desk.slot._linked_session_busy = lambda _key: True


async def _press_pause(desk: Any, monkeypatch: Any) -> list[str]:
    """Pause all through its route, on the root's running turn; what Resume then owes."""
    row = {"key": ROOT, "running": True}
    monkeypatch.setattr(handler, "_stamped_rows", AsyncMock(return_value=[row]))
    monkeypatch.setattr(handler, "_live_root", lambda *_a: (handler.ROOT_KIND_CREW, row))
    monkeypatch.setattr(handler, "_tree_workers", lambda *_a: [])
    app = web.Application()
    app["state"] = desk.state
    req = make_mocked_request("POST", "/x", app=app, match_info={"slot": ROOT})
    assert (await handler.api_crew_pause(req)).status == 200
    return crew_pause.record(ROOT)["stopped"]


@pytest.mark.parametrize("newer", [False, True])
@pytest.mark.asyncio
async def test_a_stop_on_a_linked_turn_names_only_that_turn(root_desk, monkeypatch, newer):
    desk = root_desk
    _link(desk)
    await _stop(desk)
    if newer:
        # The next channel message's turn: no task here, so the generation stays.
        crew_pause.linked_turn_ended(desk.slot)
    assert await _press_pause(desk, monkeypatch) == ([ROOT] if newer else [])
    desk.slot._linked_session_busy = lambda _key: False
    await _resume(desk)
    assert await _settle(desk) == (["continued"] if newer else [])


@pytest.mark.parametrize("stop", ["on its session", "in the gap"])
@pytest.mark.parametrize("now", ["the stopped one", "its replay", "a later one"])
@pytest.mark.asyncio
async def test_a_stop_names_no_turn_of_the_session_that_replaced_the_stopped_one(
    root_desk, monkeypatch, stop, now
):
    """A forced Stop tears the session down, and the old turn's release is reported to
    nobody. A replay changes the session too, and is still the stopped turn."""
    desk = root_desk
    _link(desk)
    engines, gap = {"slack:1.2": MagicMock()}, set()
    desk.state.sessions.get_provider = engines.get
    desk.state.sessions.has_open_replay_gap = lambda key: key in gap
    desk.slot._linked_session_provider = desk.state.linked_session_provider
    if stop == "in the gap":
        engines.clear()
        gap.add("slack:1.2")
    await _stop(desk)
    if now != "the stopped one":
        engines["slack:1.2"] = MagicMock()
        gap.clear()
    if now == "its replay":
        gap.add("slack:1.2")
    owed = [ROOT] if now == "a later one" else []
    assert await _press_pause(desk, monkeypatch) == owed


def test_a_live_slot_reads_its_linked_sessions_engine(root_desk):
    state = root_desk.state
    slot = state.get_or_create_slot("cron-nightly", linked_session_key="cron:nightly")
    engine = MagicMock()
    state.sessions.get_provider = {"cron:nightly": engine}.get
    state.sessions.has_open_replay_gap = lambda _key: False
    assert slot._linked_session_provider("cron:nightly") is engine


@pytest.mark.parametrize("pressed", ["on the turn before", "while idle", "on this one"])
@pytest.mark.asyncio
async def test_a_stop_names_a_turn_about_to_begin_only_if_pressed_on_it(
    root_desk, monkeypatch, pressed
):
    """A turn holds the slot before its task, and so its generation, exists."""
    desk = root_desk
    desk.state.sessions.stop_turn = AsyncMock(return_value="soft")
    ending = asyncio.Event()
    desk.slot.task = asyncio.ensure_future(ending.wait())
    if pressed == "on the turn before":
        await _stop(desk)
    ending.set()
    await desk.slot.task
    if pressed == "while idle":
        crew_pause.note_idle_stop(desk.slot)
    desk.slot._stop_state = "idle"
    desk.slot._turn_admission_reserved = True
    if pressed == "on this one":
        crew_pause.note_stop(desk.slot)
    owed = [] if pressed == "on this one" else [ROOT]
    assert await _press_pause(desk, monkeypatch) == owed


@pytest.mark.asyncio
async def test_the_queued_turn_that_took_the_stopped_ones_place_is_owed(root_desk, monkeypatch):
    desk = root_desk
    ending = asyncio.Event()
    desk.slot.task = asyncio.ensure_future(ending.wait())
    await _stop(desk)
    real, loop = crew_pause.pause, asyncio.get_running_loop()

    async def _next_turn() -> None:
        ending.set()
        await desk.slot.task
        desk.slot._stop_state = "idle"
        desk.slot.task = asyncio.ensure_future(asyncio.Event().wait())

    def _slow_write(*args: Any) -> None:
        if not ending.is_set():
            asyncio.run_coroutine_threadsafe(_next_turn(), loop).result(timeout=30)
        real(*args)

    async def _stops(_state: Any, slot: Any, **_kw: Any) -> dict[str, Any]:
        slot.task.cancel()
        return {"ok": True}

    monkeypatch.setattr(crew_pause, "pause", _slow_write)
    monkeypatch.setattr(chat_handlers, "stop_slot_turn", _stops)
    assert await _press_pause(desk, monkeypatch) == [ROOT]
    await _resume(desk)
    assert await _settle(desk) == ["continued"]


@pytest.mark.asyncio
async def test_stop_then_pause_all_then_resume_continues_nothing(root_desk, monkeypatch):
    desk = root_desk
    ending = asyncio.Event()
    desk.slot.task = asyncio.ensure_future(ending.wait())
    await _stop(desk)
    assert await _press_pause(desk, monkeypatch) == []
    forget_and_reload()  # so a restart does not bring it back either
    ending.set()
    await desk.slot.task
    desk.slot._stop_state = "idle"
    await _resume(desk)
    assert await _settle(desk) == []


@pytest.mark.asyncio
async def test_a_stop_the_compaction_declined_ends_nothing(desk, monkeypatch):
    from kiro_crew.dashboard.chat_api import turn_stop

    monkeypatch.setattr(
        chat_handlers, "stop_slot_turn", AsyncMock(return_value={"ok": True, "compacting": True})
    )
    _pause(desk)
    await turn_stop.stop_slot_turn_for_person(desk.state, desk.slot, person=True)
    await _resume(desk)
    assert await _settle(desk) == ["continued"]


@pytest.mark.parametrize("moved", [False, True])
@pytest.mark.asyncio
async def test_a_stop_that_raised_ends_the_owed_turn_only_if_it_had_begun(desk, moved):
    async def _raise() -> None:
        desk.slot._stop_generation += int(moved)
        raise RuntimeError("no session")

    with pytest.raises(RuntimeError):
        await crew_pause.stop_for_person(desk.slot, _raise())
    assert crew_pause.stop_pressed(desk.slot) is moved


@pytest.mark.asyncio
async def test_the_persons_own_continue_after_a_stop_still_runs(desk):
    await _stop(desk)
    desk.slot._stop_state = "idle"
    await chat_handlers.continue_slot_turn(desk.state, desk.slot, directive_user_origin=True)
    assert await _settle(desk) == ["continued"]


@pytest.mark.asyncio
async def test_resume_writes_the_pause_file_no_more_often_with_a_queue(desk, monkeypatch):
    writes: list[int] = []
    real = crew_pause.atomic_write
    monkeypatch.setattr(
        crew_pause, "atomic_write", lambda *a, **k: (writes.append(1), real(*a, **k))[1]
    )
    _pause(desk)
    _queue_peer(desk)
    await _resume(desk)
    await _settle(desk)
    # The pause, the record dropped, the hand-back stored: as with an empty queue.
    assert len(writes) == 3
