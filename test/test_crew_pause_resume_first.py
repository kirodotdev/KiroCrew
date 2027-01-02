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
import test_dashboard_agent_started_turn as agent_turns
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state
from crew_pause_store import forget_and_reload, isolate_pause_store

from kiro_crew import crew_mode, crew_pause, worker_ended
from kiro_crew.dashboard import chat_handlers, chat_runner, pause_cut_note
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
from kiro_crew.testing.wait import async_wait_until, wait_until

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


async def _agent_starts_a_turn(desk: Any, tmp_path: Any, *, slow: bool) -> AsyncMock:
    """The agent starts a turn by itself on the free slot, as Claude Code does when a background
    command ends. Returns its client once its stream is open; *slow*: a cancel does not end it."""
    other, client = agent_turns._make_state(tmp_path)
    desk.state.sessions = other.sessions
    desk.state.sessions.get_mirror_link = MagicMock(return_value=None)
    desk.agent_over = asyncio.Event()

    async def _events(*_args: Any, **_kw: Any) -> Any:
        yield agent_turns._text("The background command ended.")
        await desk.agent_over.wait()
        yield agent_turns._complete_event()

    agent_turns._agent_turn_client(desk.state, client, [])
    client.stream_unsolicited = MagicMock(side_effect=_events)
    client.cancel = AsyncMock(side_effect=None if slow else lambda *_a: desk.agent_over.set())
    desk.slot.task = asyncio.ensure_future(
        agent_turns._run_chat(
            desk.state, desk.slot, "", _agent_started=True, _synthetic_payload=True
        )
    )
    await async_wait_until(lambda: client.stream_unsolicited.called)
    return client


@pytest.mark.parametrize("slow", [False, True], ids=["ends", "slow to stop"])
@pytest.mark.asyncio
async def test_a_turn_the_agent_starts_during_resume_never_replaces_the_stopped_one(
    desk, tmp_path, monkeypatch, slow
):
    """It has no job's mark, so only what Resume still owes says that it must not run."""
    _pause(desk, ending=True)
    desk.looks.again.clear()
    monkeypatch.setattr(handler, "_SETTLE_TRIES", 3 if slow else 10**7)
    resume = await _resuming(desk)
    await desk.looks.waiting.wait()
    desk.ending.set()
    await desk.slot.task
    client = await _agent_starts_a_turn(desk, tmp_path, slow=slow)
    assert desk.slot._turn_kas_wake_sid == ""
    desk.looks.again.set()
    body = await resume
    client.cancel.assert_awaited_once()
    assert body["paused"] is slow
    if slow:  # it still ends when Resume gives up waiting: the stopped turn is owed
        assert crew_pause.owes(desk.slot.key) and crew_pause.holds_turn(desk.slot.key)
        desk.agent_over.set()
        await async_wait_until(lambda: not desk.slot.running)
        assert (await _resume(desk))["paused"] is False
    assert await _settle(desk) == ["continued"]
    assert crew_pause.record(ROOT) is None


@pytest.mark.asyncio
async def test_a_turn_the_agent_starts_during_a_cut_continue_leaves_the_member_held(
    tmp_path, monkeypatch
):
    desk = _desk(tmp_path, monkeypatch, KEY)
    _pause(desk)
    here = asyncio.Event()

    async def _waits(*_args: Any, **_kw: Any) -> None:
        here.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(chat_handlers, "continue_slot_turn", _waits)
    pressed = asyncio.ensure_future(_press_continue(desk))
    await here.wait()
    client = await _agent_starts_a_turn(desk, tmp_path, slow=False)
    pressed.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pressed
    client.cancel.assert_awaited_once()
    assert crew_pause.record(ROOT)["stopped"] == [KEY] and crew_pause.holds_turn(KEY)


@pytest.mark.parametrize("queued", [False, True], ids=["nothing queued", "typed"])
@pytest.mark.asyncio
async def test_a_turn_the_agent_starts_after_resumes_wait_is_waited_for_too(
    desk, tmp_path, monkeypatch, queued
):
    _pause(desk)
    real, clients = handler.continues_first, []

    async def _late(state: Any, slot: Any) -> bool:
        if not clients:
            clients.append(await _agent_starts_a_turn(desk, tmp_path, slow=True))
            if queued:
                desk.slot.queue_append("typed", directive_user_origin=True)
            asyncio.get_running_loop().call_later(0.05, desk.agent_over.set)
        return await real(state, slot)

    monkeypatch.setattr(handler, "continues_first", _late)
    body = await _resume(desk)
    clients[0].cancel.assert_awaited_once()
    assert body["paused"] is False and not body["failed"]
    assert await _settle(desk) == ["typed" if queued else "continued"]


async def _during_continue(desk: Any, monkeypatch: Any, lands: Any) -> int:
    """The member's own Continue, with *lands* run once its hold has lifted."""
    real = chat_handlers.continue_slot_turn

    async def _here(*args: Any, **kwargs: Any) -> str:
        assert not crew_pause.holds_slot(desk.slot)
        await lands()
        return await real(*args, **kwargs)

    monkeypatch.setattr(chat_handlers, "continue_slot_turn", _here)
    return await _press_continue(desk)


@pytest.mark.asyncio
async def test_a_continue_with_no_stopped_turn_lets_the_agents_own_turn_run(tmp_path, monkeypatch):
    """Nothing would continue it, and what its background command ended with is told in it."""
    desk = _desk(tmp_path, monkeypatch, KEY)
    crew_pause.pause(ROOT, [KEY], [])
    clients: list[Any] = []

    async def _agent() -> None:
        clients.append(await _agent_starts_a_turn(desk, tmp_path, slow=True))

    assert await _during_continue(desk, monkeypatch, _agent) == 409
    clients[0].cancel.assert_not_awaited()
    assert not crew_pause.holds_turn(KEY)
    desk.agent_over.set()
    await async_wait_until(lambda: not desk.slot.running)


@pytest.mark.asyncio
async def test_what_no_person_sent_waits_behind_a_members_own_continue(tmp_path, monkeypatch):
    desk = _desk(tmp_path, monkeypatch, KEY)
    _pause(desk)

    async def _report() -> None:
        assert crew_pause.holds_automatic(desk.slot)
        assert _peer(desk) is False
        # Nor does a drain that comes now start it.
        assert await chat_runner._start_next_queued_turn(desk.state, desk.slot) is False

    assert await _during_continue(desk, monkeypatch, _report) == 200
    assert await _settle(desk) == ["continued", "peer"]
    assert not crew_pause.holds_automatic(desk.slot)


@pytest.mark.asyncio
async def test_the_persons_words_during_a_members_own_continue_are_not_paused(
    tmp_path, monkeypatch
):
    """They carry the thread on, as at Resume all: the stopped turn is not owed after them."""
    desk = _desk(tmp_path, monkeypatch, KEY)
    _pause(desk)
    over = asyncio.Event()

    async def _typed() -> None:
        async def _run() -> None:
            desk.slot._turns_started += 1
            desk.turns.append("typed")
            await over.wait()

        desk.slot.task = asyncio.ensure_future(_run())
        await asyncio.sleep(0)

    assert await _during_continue(desk, monkeypatch, _typed) == 409
    assert not crew_pause.holds_turn(KEY) and not crew_pause.owes(KEY)
    over.set()
    assert await _settle(desk) == ["typed"]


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


def _told(desk: Any) -> bool:
    return pause_cut_note.LINE in desk.slot._pending_subagent_failures


def _type(desk: Any) -> None:
    desk.slot.queue_append("typed", directive_user_origin=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("at", ["paused", "resuming"])
async def test_the_persons_queued_words_say_that_the_pause_cut_the_turn(desk, at):
    _pause(desk, ending=True)
    if at == "paused":
        _type(desk)
    resume = await _resuming(desk)
    if at == "resuming":
        _type(desk)
    desk.ending.set()
    await resume
    await _settle(desk)
    assert _told(desk)


@pytest.mark.asyncio
@pytest.mark.parametrize("queue", _QUEUED)
async def test_a_continued_turn_is_told_nothing(desk, queue):
    _pause(desk)
    queue(desk)
    await _resume(desk)
    await _settle(desk)
    assert not _told(desk)


@pytest.mark.asyncio
async def test_a_session_the_pause_did_not_stop_is_told_nothing(desk):
    crew_pause.pause(ROOT, [KEY], [])
    _type(desk)
    await _resume(desk)
    assert await _settle(desk) == ["typed"]
    assert not _told(desk)


@pytest.mark.asyncio
async def test_a_dropped_message_leaves_no_line(desk):
    _pause(desk)
    _type(desk)
    pause_cut_note.mark(desk.slot)
    desk.slot._queue.clear()
    await _resume(desk)
    await _settle(desk)
    assert not _told(desk)


def _turn(desk: Any, *, recovery: bool = False, person: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        slot=desk.slot,
        _synthetic_recovery_turn=recovery,
        _directive_user_origin=person,
        _turn_actor="",
    )


def test_one_pause_is_told_once(desk):
    pause_cut_note.mark(desk.slot)
    pause_cut_note.tell(desk.slot, [{"_directive_user_origin": True}])
    assert _told(desk)
    # That turn read the line; the person's next message follows a turn that was not cut.
    desk.slot._pending_subagent_failures.clear()
    pause_cut_note.tell(desk.slot, [{"_directive_user_origin": True}])
    pause_cut_note.at_turn(_turn(desk))
    assert not _told(desk)


@pytest.mark.asyncio
@pytest.mark.parametrize("stopped_by_person", [False, True])
async def test_a_members_own_continue_says_it_only_for_work_the_pause_cut(
    tmp_path, monkeypatch, stopped_by_person
):
    desk = _desk(tmp_path, monkeypatch, KEY)
    _pause(desk)
    if stopped_by_person:
        await _stop(desk)
        desk.slot._stop_state = "idle"
    _type(desk)
    assert await _press_continue(desk) == 200
    assert await _settle(desk) == ["typed"]
    assert _told(desk) is not stopped_by_person


def test_a_turn_a_person_stopped_is_not_marked(desk):
    crew_pause.note_stop(desk.slot)
    pause_cut_note.mark(desk.slot)
    pause_cut_note.at_turn(_turn(desk))
    assert not _told(desk)


def test_a_send_that_never_queued_is_told(desk):
    pause_cut_note.mark(desk.slot)
    pause_cut_note.at_turn(_turn(desk, person=False))
    assert not _told(desk)
    pause_cut_note.at_turn(_turn(desk))
    assert _told(desk)


def test_a_continue_carries_the_work_on_without_the_line(desk):
    pause_cut_note.mark(desk.slot)
    pause_cut_note.at_turn(_turn(desk, recovery=True))
    pause_cut_note.at_turn(_turn(desk))
    assert not _told(desk)


@pytest.mark.asyncio
async def test_a_persons_stop_takes_the_line_back(desk):
    desk.slot._pending_subagent_failures.append(pause_cut_note.LINE)
    pause_cut_note.mark(desk.slot)
    await crew_pause.stop_for_person(desk.slot, AsyncMock(return_value={"ok": True})())
    pause_cut_note.at_turn(_turn(desk))
    assert not _told(desk)
    # The stopped turn's own settle must not put it back.
    assert pause_cut_note.still_due(desk.slot, [pause_cut_note.LINE, "other"]) == ["other"]


@pytest.mark.asyncio
async def test_a_declined_stop_keeps_the_line(desk):
    desk.slot._pending_subagent_failures.append(pause_cut_note.LINE)
    await crew_pause.stop_for_person(desk.slot, AsyncMock(return_value={"ok": False})())
    assert _told(desk)


def test_the_line_leaves_who_may_answer_the_cards():
    assert pause_cut_note.brings_no_words(pause_cut_note.LINE)
    assert not pause_cut_note.brings_no_words("a teammate's note")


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
        await crew_pause.save_stops(desk.slot)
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
async def test_a_continue_that_waits_keeps_who_stopped_the_worker(desk):
    _pause(desk)
    worker_ended.note(desk.slot.key, worker_ended.STOPPED)
    await chat_handlers.continue_slot_turn(desk.state, desk.slot, directive_user_origin=False)
    assert await _settle(desk) == []  # queued behind the pause: the worker has not run
    assert worker_ended.current(desk.slot.key) is not None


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


def _restart(desk: Any) -> None:
    """A gateway restart: the pause file is read back, and a slot's Stop mark is gone."""
    forget_and_reload()
    crew_pause.forget_stop(desk.slot)


def _owed_on_disk() -> set[str]:
    """Every session the pause file says Resume all continues."""
    doc = json.loads(crew_pause._path().read_text(encoding="utf-8"))
    owed = [set(rec["stopped"]) - set(rec.get("ended", [])) for rec in doc["paused"].values()]
    return {key for keys in [*owed, *doc.get("resuming", {}).values()] for key in keys}


@pytest.mark.parametrize("pressed", ["stop", "idle"])
@pytest.mark.parametrize("gate", [False, True], ids=["pause-stopped", "gate-ended"])
@pytest.mark.asyncio
async def test_a_stop_while_paused_outlives_a_restart(desk, pressed, gate):
    _pause(desk)
    if gate:
        crew_pause.owe_turn(desk.slot.key)
    if pressed == "stop":
        await _stop(desk)
    else:
        crew_pause.note_idle_stop(desk.slot)
        await crew_pause.save_stops(desk.slot)
    _restart(desk)
    # Still paused, and still listed as stopped, so its own Continue stays on offer.
    assert crew_pause.holds_slot(desk.slot)
    assert crew_pause.record(ROOT)["stopped"] == [desk.slot.key]
    if desk.slot.key == KEY:
        assert handler.pause_view(ROOT)["stopped"] == [KEY]
    await _resume(desk)
    assert await _settle(desk) == [] and crew_pause.record(ROOT) is None


@pytest.mark.parametrize("stopped", [False, True])
@pytest.mark.asyncio
async def test_only_an_owed_turn_makes_resume_wait_for_memory(desk, monkeypatch, stopped):
    _pause(desk)
    if stopped:
        await _stop(desk)
    _restart(desk)
    monkeypatch.setattr(handler, "memory_ready_for_drain", AsyncMock(return_value=False))
    assert (await _resume(desk)).get("code") == (None if stopped else "memory_preparing")
    assert (crew_pause.record(ROOT) is None) is stopped
    assert await _settle(desk) == []


@pytest.mark.asyncio
async def test_a_declined_stop_while_paused_leaves_the_turn_owed(desk):
    _pause(desk)
    declined = AsyncMock(return_value={"ok": True, "compacting": True})
    await crew_pause.stop_for_person(desk.slot, declined())
    _restart(desk)
    await _resume(desk)
    assert await _settle(desk) == ["continued"]


@pytest.mark.asyncio
async def test_a_stop_during_resume_is_stored_before_the_resume_ends(desk):
    _pause(desk, ending=True)
    desk.looks.again.clear()
    resume = await _resuming(desk)
    assert _owed_on_disk() == {desk.slot.key}
    await _stop(desk)
    assert _owed_on_disk() == set()
    desk.ending.set()
    desk.looks.again.set()
    await resume
    assert await _settle(desk) == [] and _owed_on_disk() == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["another press", "another write"])
async def test_a_stop_the_disk_refused_is_said_and_stored_later(desk, monkeypatch, then):
    _pause(desk)
    with monkeypatch.context() as mp:
        mp.setattr(crew_pause, "atomic_write", MagicMock(side_effect=OSError("disk full")))
        await _stop(desk)
    assert _owed_on_disk() == {desk.slot.key} and crew_pause.stop_pressed(desk.slot)
    notices = [m["content"] for m in desk.slot.messages if m.get("role") == "notice"]
    assert len(notices) == 1 and "could not be saved" in notices[0]
    if then == "another press":
        await _stop(desk)
    else:
        crew_pause.pause("chat-other", [], [])
    assert _owed_on_disk() == set()


@pytest.mark.parametrize("at", ["before the write", "in the write"])
@pytest.mark.asyncio
async def test_a_stop_pressed_while_pause_all_writes_is_stored(root_desk, monkeypatch, at):
    """On disk before Pause all stops anything: a restart in between keeps the Stop."""
    desk = root_desk
    ending = asyncio.Event()
    desk.slot.task = asyncio.ensure_future(ending.wait())
    target = "pause" if at == "before the write" else "atomic_write"
    real, loop, presses, owed = getattr(crew_pause, target), asyncio.get_running_loop(), [], []

    def _slow(*args: Any, **kwargs: Any) -> Any:
        if not presses:
            presses.append(asyncio.run_coroutine_threadsafe(_stop(desk), loop))
            if target == "pause":
                presses[0].result(timeout=30)
            else:
                # Accepted, and waiting for this write to end.
                wait_until(lambda: desk.slot.key in crew_pause._stops)
        return real(*args, **kwargs)

    async def _stops(*_a: Any, source: str = "", **_kw: Any) -> dict[str, Any]:
        if source == "dashboard":
            return {"ok": True}  # the person's own press
        await asyncio.wrap_future(presses[0])
        owed.append(_owed_on_disk())
        return {"ok": True}

    monkeypatch.setattr(crew_pause, target, _slow)
    monkeypatch.setattr(chat_handlers, "stop_slot_turn", _stops)
    await _press_pause(desk, monkeypatch)
    assert owed == [set()] and _owed_on_disk() == set()
    ending.set()
    await desk.slot.task


@pytest.mark.asyncio
async def test_a_stop_pressed_while_its_continue_is_refused_is_stored(tmp_path, monkeypatch):
    desk = _desk(tmp_path, monkeypatch, KEY)
    _pause(desk)

    async def _refused(*_a: Any, **_kw: Any) -> None:
        await _stop(desk)
        raise chat_handlers.SlotContinueRefusal("children run", "slot_subagents_running")

    monkeypatch.setattr(chat_handlers, "continue_slot_turn", _refused)
    assert await _press_continue(desk) == 409
    assert crew_pause.record(ROOT)["held"] == [KEY] and _owed_on_disk() == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("restart", [False, True])
async def test_a_members_own_continue_after_its_stop_runs_the_turn_first(
    tmp_path, monkeypatch, restart
):
    desk = _desk(tmp_path, monkeypatch, KEY)
    _pause(desk)
    _queue_peer(desk)
    await _stop(desk)
    desk.slot._stop_state = "idle"
    if restart:
        _restart(desk)
    assert await _press_continue(desk) == 200
    assert await _settle(desk) == ["continued", "auto"]


@pytest.mark.asyncio
async def test_a_stop_from_before_a_restart_outlives_a_refused_continue(tmp_path, monkeypatch):
    desk = _desk(tmp_path, monkeypatch, KEY)
    _pause(desk)
    await _stop(desk)
    _restart(desk)
    refusal = chat_handlers.SlotContinueRefusal("children run", "slot_subagents_running")
    monkeypatch.setattr(chat_handlers, "continue_slot_turn", AsyncMock(side_effect=refusal))
    assert await _press_continue(desk) == 409
    assert crew_pause.record(ROOT)["stopped"] == [KEY] and _owed_on_disk() == set()


def test_a_later_turn_the_gate_ended_is_owed_again(desk):
    _pause(desk)
    desk.slot._stopped_generation = desk.slot._turn_generation
    asyncio.run(crew_pause.save_stops(desk.slot))
    assert _owed_on_disk() == set()
    crew_pause.forget_stop(desk.slot)
    assert crew_pause.owe_turn(desk.slot.key) and _owed_on_disk() == {desk.slot.key}


@pytest.mark.asyncio
async def test_a_pause_file_without_ended_names_no_stop(desk):
    """The file an older version wrote."""
    _pause(desk)
    assert "ended" not in crew_pause._path().read_text(encoding="utf-8")
    _restart(desk)
    assert "ended" not in crew_pause.record(ROOT)
    await _resume(desk)
    assert await _settle(desk) == ["continued"]


@pytest.mark.asyncio
async def test_a_stored_stop_changes_nothing_an_older_version_reads(desk):
    """It reads the fields it knows, and those are as before the Stop."""
    _pause(desk)
    before = json.loads(crew_pause._path().read_text(encoding="utf-8"))
    await _stop(desk)
    after = json.loads(crew_pause._path().read_text(encoding="utf-8"))
    assert after["paused"][ROOT].pop("ended") == [desk.slot.key]
    assert after == before


@pytest.mark.asyncio
async def test_a_channels_stop_cancels_before_it_stores(tmp_path, monkeypatch):
    from kiro_crew.slack.code_channels import stop_helpers

    desk = _desk(tmp_path, monkeypatch, KEY)
    _pause(desk)
    calls: list[str] = []
    store = crew_pause._store_stops

    async def _cancel(_state: Any, slot: Any) -> int:
        calls.append(slot.key)
        return 0

    monkeypatch.setattr(stop_helpers, "_helper_keys", lambda _key: [KEY])
    monkeypatch.setattr(stop_helpers, "_cancel_subagents", _cancel)
    monkeypatch.setattr(crew_pause, "_store_stops", lambda k: calls.append("store") or store(k))
    root = desk.state.get_slot(ROOT)
    await stop_helpers.stop_helpers(desk.state, root, ROOT)
    assert calls == [ROOT, KEY, ROOT, KEY, "store"] and _owed_on_disk() == set()


@pytest.mark.asyncio
async def test_a_stop_the_size_cap_leaves_out_refuses_no_other_write(desk, monkeypatch):
    _pause(desk)
    monkeypatch.setattr(crew_pause, "MAX_FILE_BYTES", crew_pause._path().stat().st_size)
    await _stop(desk)
    assert _owed_on_disk() == {desk.slot.key}
    assert any("could not be saved" in m["content"] for m in desk.slot.messages)
    await _resume(desk)
    assert await _settle(desk) == [] and crew_pause.record(ROOT) is None


@pytest.mark.asyncio
async def test_a_closed_sessions_stop_does_not_reach_the_one_reopened_under_its_key(desk):
    await _stop(desk)
    desk.slot.begin_close()
    _pause(desk)
    assert _owed_on_disk() == {desk.slot.key}


@pytest.mark.asyncio
async def test_a_later_turn_is_continued_when_the_disk_refused_to_record_it(desk, monkeypatch):
    _pause(desk)
    crew_pause.owe_turn(desk.slot.key)
    await _stop(desk)
    crew_pause.forget_stop(desk.slot)  # the slot took a later turn, which the gate ends
    with monkeypatch.context() as mp:
        mp.setattr(crew_pause, "atomic_write", MagicMock(side_effect=OSError("disk full")))
        assert crew_pause.owe_turn(desk.slot.key)
    assert _owed_on_disk() == set() and "ended" not in crew_pause.record(ROOT)
    # The gate's next refusal stores it.
    assert crew_pause.owe_turn(desk.slot.key) and _owed_on_disk() == {desk.slot.key}
    await _resume(desk)
    assert await _settle(desk) == ["continued"]


def _slack_stop(desk: Any, monkeypatch: Any, which: str) -> Any:
    """One Slack Stop of two running sessions the pause stopped, or of the one helper."""
    from kiro_crew.slack.code_channels import resume, routing, stop_helpers

    monkeypatch.setattr(stop_helpers, "_helper_keys", lambda _key: [KEY])
    root = desk.state.get_slot(ROOT)
    if which == "one helper":
        return stop_helpers.stop_one_helper(desk.state, desk.slot)
    if which == "the channel":
        monkeypatch.setattr(routing, "_audit", lambda *_a, **_kw: None)
        return stop_helpers.stop_helpers(
            desk.state,
            root,
            ROOT,
            own=lambda: stop_helpers._stop_channel_session(
                desk.state, root, "U1", "C1", "slack", True
            ),
        )
    monkeypatch.setattr(resume.thread_runtime, "room_id", lambda _b: "C1")
    monkeypatch.setattr(resume, "_resumed_turns", lambda _r: [(KEY, "t"), (ROOT, "t")])
    monkeypatch.setattr(resume, "_is_the_channels_session", lambda *_a: True)
    monkeypatch.setattr(resume, "_is_own_worker", lambda *_a: True)
    monkeypatch.setattr(resume, "_dispatch_token", lambda *_a, **_kw: "t")
    return resume._stop_resumed(desk.state, SimpleNamespace(session_key=ROOT), root, {}, "U1")


_CUT_SHORT = [
    (which, step, how)
    for which, steps in {
        # A stop is cut short after it took; the sweep and the audit row come after it.
        "one helper": ["stop", "sweep"],
        "the channel": ["stop", "sweep"],
        "resumed sessions": ["stop", "audit", "second stop"],
    }.items()
    for step in steps
    for how in ("cancel", "error")
    if (step, how) != ("audit", "cancel")  # not awaited
]


@pytest.mark.parametrize(
    "which, step, how",
    [(w, "", "") for w in ("one helper", "the channel", "resumed sessions")] + _CUT_SHORT,
)
@pytest.mark.asyncio
async def test_a_slack_stop_is_stored_once_however_it_ends(tmp_path, monkeypatch, which, step, how):
    """After its last stop, and also when a gateway shutdown or an error cuts it short."""
    from kiro_crew.slack.code_channels import resume, stop_helpers

    desk = _desk(tmp_path, monkeypatch, KEY)
    crew_pause.pause(ROOT, [KEY], [ROOT, KEY])
    slots = [desk.state.get_slot(ROOT), desk.slot]
    for slot in slots:
        slot.task = asyncio.ensure_future(asyncio.Event().wait())
    calls: list[str] = []
    store, reached = crew_pause._store_stops, asyncio.Event()

    async def _cut() -> None:
        if how == "error":
            raise RuntimeError(step)
        reached.set()
        await asyncio.Event().wait()

    async def _turn(_state: Any, slot: Any, **_kw: Any) -> dict[str, Any]:
        if step == "second stop" and "stop" in calls:
            await _cut()  # before it stopped anything
        calls.append("stop")
        slot._stop_generation += 1
        slot.task.cancel()
        await asyncio.gather(slot.task, return_exceptions=True)
        if step == "stop":
            await _cut()
        return {"ok": True}

    async def _sweep(_state: Any, _slots: Any, _tally: Any) -> None:
        if step == "sweep" and "stop" in calls:
            await _cut()
        calls.append("sweep")

    def _audit(*_a: Any, **_kw: Any) -> None:
        if step == "audit":
            raise RuntimeError(step)

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", _turn)
    monkeypatch.setattr(stop_helpers, "_cancel_all", _sweep)
    monkeypatch.setattr(resume.surface, "audit", _audit)
    monkeypatch.setattr(crew_pause, "_store_stops", lambda k: calls.append("store") or store(k))
    stop = asyncio.ensure_future(_slack_stop(desk, monkeypatch, which))
    if how == "cancel":
        await reached.wait()
        stop.cancel()
    [ended] = await asyncio.gather(stop, return_exceptions=True)
    # An error in one stop is logged and the rest go on; everything else propagates.
    told = asyncio.CancelledError if how == "cancel" else RuntimeError
    cut = how == "cancel" or step in ("sweep", "audit")
    assert isinstance(ended, told) if cut else not isinstance(ended, BaseException), ended
    assert calls.count("store") == 1 and calls[-1] == "store"
    # Resume all still owes only what no Stop reached.
    unstopped = which == "one helper" or step in ("audit", "second stop")
    unstopped = unstopped or (which == "resumed sessions" and how == "cancel")
    assert _owed_on_disk() == ({ROOT} if unstopped else set())
    for slot in slots:
        slot.task.cancel()


@pytest.mark.parametrize("ended_by", [None, asyncio.CancelledError, RuntimeError])
@pytest.mark.asyncio
async def test_a_failed_save_never_hides_what_ended_the_stop(desk, monkeypatch, ended_by):
    monkeypatch.setattr(crew_pause, "save_stops", AsyncMock(side_effect=ValueError("save")))
    with pytest.raises(ended_by or ValueError):
        async with crew_pause.saving_stops([desk.slot]):
            if ended_by:
                raise ended_by


def _unsaved_notices(desk: Any) -> int:
    return sum("could not be saved" in str(m.get("content")) for m in desk.slot.messages)


@pytest.mark.parametrize("disk", ["works", "refuses"])
@pytest.mark.asyncio
async def test_a_stop_is_stored_after_the_hand_backs_writes_failed(desk, monkeypatch, disk):
    """Memory owes the turn nothing any more, and the file still names it."""
    _pause(desk)
    crew_pause.resume(ROOT)
    with monkeypatch.context() as mp:
        mp.setattr(crew_pause, "atomic_write", MagicMock(side_effect=OSError("disk full")))
        assert not crew_pause.forget_resuming([desk.slot.key], root=ROOT)
        assert not crew_pause.forget_resuming([desk.slot.key], root=ROOT)
        if disk == "refuses":
            await _stop(desk)
    assert _owed_on_disk() == {desk.slot.key}
    assert _unsaved_notices(desk) == (1 if disk == "refuses" else 0)
    await _stop(desk)
    assert _owed_on_disk() == set() and _unsaved_notices(desk) == (disk == "refuses")
    _restart(desk)
    assert crew_pause.record(ROOT) is None


@pytest.mark.asyncio
async def test_a_stop_with_an_unreadable_file_says_it_is_not_saved(desk, monkeypatch):
    _pause(desk)
    before = crew_pause._path().read_bytes()
    monkeypatch.setattr(crew_pause, "_loaded_from", None)
    with monkeypatch.context() as mp:
        unreadable = MagicMock(side_effect=OSError("I/O error"))
        mp.setattr(crew_pause, "read_bytes_with_retry", unreadable)
        await _stop(desk)
    assert _unsaved_notices(desk) == 1 and crew_pause._path().read_bytes() == before
    await _stop(desk)
    assert _unsaved_notices(desk) == 1 and _owed_on_disk() == set()


@pytest.mark.asyncio
async def test_a_stop_with_nothing_paused_writes_nothing(desk, monkeypatch):
    crew_pause.load()
    write, store = MagicMock(), MagicMock()
    monkeypatch.setattr(crew_pause, "atomic_write", write)
    monkeypatch.setattr(crew_pause, "_store_stops", store)
    await _stop(desk)
    assert not write.called and not store.called and _unsaved_notices(desk) == 0


@pytest.mark.asyncio
async def test_the_stop_route_stores_a_stop_before_the_file_was_ever_read(desk, monkeypatch):
    """As in a new gateway: a Stop from the request's own task answers, and is stored."""
    _pause(desk)
    monkeypatch.setattr(crew_pause, "_records", {})
    monkeypatch.setattr(crew_pause, "_stored", {})
    monkeypatch.setattr(crew_pause, "_loaded_from", None)
    desk.state.sessions.stop_turn = AsyncMock(return_value="idle")
    desk.state.sessions.is_compacting = MagicMock(return_value=False)
    turn = desk.slot.task = asyncio.ensure_future(asyncio.Event().wait())
    app = web.Application()
    app["state"] = desk.state
    req = make_mocked_request("POST", "/x", app=app, match_info={"slot": desk.slot.key})
    req["app"] = ""
    assert (await asyncio.ensure_future(chat_handlers.api_chat_slot_stop(req))).status == 200
    assert _owed_on_disk() == set() and _unsaved_notices(desk) == 0
    turn.cancel()
