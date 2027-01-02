"""A worker report a Bot had not been given yet survives a gateway restart, once.

``mate_thread_wakes`` holds a report while the Bot's thread is busy, stopped by a
person or paused, and keeps the same reports on disk (``mate_pending_reports``).
A restart is modelled as a fresh dashboard state, whose in-memory reports are
empty, reading the file back with ``restore_pending_reports``: each report is
delivered once, and a report whose wake already started is never delivered again.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from mate_wake_helpers import wakes_reach_the_model
from off_loop_helpers import off_loop

from kiro_crew import crew_pause, mate_worker
from kiro_crew import members as members_mod
from kiro_crew.cron import CronJob
from kiro_crew.dashboard import chat_persistence
from kiro_crew.dashboard import mate_pending_reports as store
from kiro_crew.dashboard import mate_pending_writer as writer
from kiro_crew.dashboard import mate_thread_wakes as wakes
from kiro_crew.dashboard import slot_queue_repository
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    default_timeout,
    finished,
    wait_until,
)

THREAD = "member-alpha"


class _Thread(SimpleNamespace):
    """A stand-in chat that, like a real one, can be the key of a weak map."""

    __hash__ = object.__hash__


class _State:
    """One gateway process's dashboard state: one crewmate thread, no other slots."""

    def __init__(self, *, running: bool = False, present: bool = True):
        self.thread = _Thread(
            key=THREAD,
            agent="alpha",
            mode=members_mod.DM_SLOT_MODE,
            executor="",
            running=running,
            _queue=[],
            messages=[],
            task=None,
        )
        self._slots = {THREAD: self.thread} if present else {}
        self.dashboard_state = self
        self.deferred_member_slot_keys = {THREAD} if not present else set()
        self.unrestored_slot_keys = {THREAD} if not present else set()
        self.conversation_log = None
        self.memory_startup_task = None
        self._background_tasks: set[asyncio.Task] = set()

    def get_slot(self, key):
        return self._slots.get(key)


@pytest.fixture
def woken(monkeypatch):
    """Every hidden turn a flush starts, with what the file held when it started."""
    turns: list[tuple[str, str, dict]] = []
    from kiro_crew.dashboard import mate_welcome

    monkeypatch.setattr(mate_welcome, "app_is_stopping", lambda state: False)
    # The Bots these tests hold reports for are on the roster, so a start keeps them.
    monkeypatch.setattr(
        "kiro_crew.member_roster.roster_slugs",
        lambda: ({"alpha": ["alpha"], "beta": ["beta"]}, True),
    )

    def _dispatch(state, slot, prompt, *, human_seen, sound_automation=None):
        # Read off the loop, as the writer does: a read on the loop gets one attempt, which
        # on Windows can lose to the rename of another thread's removal write.
        turns.append((slot.key, prompt, off_loop(_kept)))

    monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", _dispatch)
    wakes_reach_the_model(monkeypatch)
    monkeypatch.setattr(wakes, "page_line", lambda slug: "")
    monkeypatch.setattr(wakes, "board_line", lambda member, mounted=None: "")
    return turns


async def _settle():
    # Bounded: a flush that ends can schedule one more (``schedule_flush``'s again), and
    # that one starts only after the tasks it followed have finished.
    for _ in range(20):
        for _ in range(5):
            await asyncio.sleep(0)
        await async_wait_until(
            lambda: all(
                task.get_name() != "mate-pending-writer-busy" for task in asyncio.all_tasks()
            )
        )
        others = [
            t
            for t in asyncio.all_tasks()
            if t is not asyncio.current_task() and t.get_name() != "mate-pending-writer"
        ]
        if not others:
            return
        _, pending = await asyncio.wait(others, timeout=5)
        assert not pending, f"{len(pending)} task(s) still running after 5s"
    raise AssertionError("tasks kept starting after 20 settle rounds")


def _report(state, worker="chat-w1", reply="PR #12 is green"):
    wakes._record_report(state, THREAD, worker, f"worker {worker}", reply)


def _kept() -> dict:
    return store.load(store.record_path())


async def _restart(**kw) -> _State:
    fresh = _State(**kw)
    await wakes.restore_pending_reports(fresh)
    await _settle()
    return fresh


@pytest.mark.asyncio
async def test_a_report_held_for_a_busy_bot_is_delivered_once_after_a_restart(woken):
    busy = _State(running=True)
    _report(busy)
    await _settle()

    assert woken == []
    assert list(_kept()[THREAD]) == ["chat-w1"]

    await _restart()

    assert len(woken) == 1
    key, prompt, kept_at_dispatch = woken[0]
    assert key == THREAD and "PR #12 is green" in prompt
    # Recorded with no thread to name, as while a restart brings it back.
    assert "/members?member=alpha&session=chat-w1" in prompt
    # The kept copy outlasts the start of the wake and is gone once its prompt goes out
    # (test_worker_report_before_the_send), so no restart repeats it.
    assert list(kept_at_dispatch[THREAD]) == ["chat-w1"]
    assert _kept() == {}

    await _restart()
    assert len(woken) == 1


@pytest.mark.asyncio
async def test_a_report_held_by_a_persons_stop_is_delivered_once_after_a_restart(woken):
    # A Stop hold lives in memory, so the next process delivers the kept report.
    stopped = _State()
    wakes.hold_after_stop(stopped, stopped.thread)
    _report(stopped)
    await _settle()

    assert woken == []

    await _restart()

    assert len(woken) == 1
    assert _kept() == {}


@pytest.mark.asyncio
async def test_a_paused_bots_report_waits_through_a_restart_until_it_is_resumed(woken, monkeypatch):
    paused = {"on": True}
    monkeypatch.setattr(crew_pause, "holds_slot", lambda slot: paused["on"])
    before = _State()
    _report(before)
    await _settle()

    after = await _restart()

    assert woken == []
    assert list(_kept()[THREAD]) == ["chat-w1"]

    paused["on"] = False
    wakes.schedule_flush(after, THREAD)
    await _settle()

    assert len(woken) == 1
    assert _kept() == {}


@pytest.mark.asyncio
async def test_two_reports_for_one_bot_arrive_after_a_restart_in_one_wake(woken):
    busy = _State(running=True)
    _report(busy, "chat-w1", "first worker done")
    _report(busy, "chat-w2", "second worker blocked")
    _report(busy, "chat-w2", "second worker done")
    await _settle()

    await _restart()

    assert len(woken) == 1
    prompt = woken[0][1]
    assert "first worker done" in prompt and "second worker done" in prompt
    assert "second worker blocked" not in prompt
    assert _kept() == {}


@pytest.mark.asyncio
async def test_a_report_whose_wake_started_is_not_delivered_again_after_a_restart(woken):
    idle = _State()
    _report(idle)
    await _settle()

    assert len(woken) == 1
    assert _kept() == {}

    await _restart()

    assert len(woken) == 1


@pytest.mark.asyncio
async def test_a_report_that_arrives_before_the_read_back_keeps_both(woken, monkeypatch):
    busy = _State(running=True)
    _report(busy, "chat-w1", "kept from before")
    await _settle()

    fresh = _State(running=True)
    _report(fresh, "chat-w2", "arrived first")
    await _settle()
    await wakes.restore_pending_reports(fresh)
    await _settle()

    assert sorted(_kept()[THREAD]) == ["chat-w1", "chat-w2"]


@pytest.mark.asyncio
async def test_read_back_adds_stored_turns_to_newer_in_memory_metadata(woken):
    stored = {
        "key": "chat-w1",
        "title": "stored title",
        "reply": "stored reply",
        "cut": False,
        "turns": 2,
        "unusable": {"old": "reason"},
    }
    store.save(store.record_path(), {THREAD: {"chat-w1": stored}})
    state = _State(running=True)
    wakes._pending(state)[THREAD] = {
        "chat-w1": {
            "key": "chat-w1-new",
            "title": "new title",
            "reply": "new reply",
            "cut": True,
            "turns": 1,
            "unusable": {"new": "reason"},
        }
    }

    await wakes.restore_pending_reports(state)
    await _settle()

    merged = wakes._pending(state)[THREAD]["chat-w1"]
    assert merged == {
        "key": "chat-w1-new",
        "title": "new title",
        "reply": "new reply",
        "cut": True,
        "turns": 3,
        "unusable": {"new": "reason"},
        "_durable": True,
    }


@pytest.mark.asyncio
async def test_the_boot_read_back_delivers_a_report_the_last_process_kept(woken):
    # The data home as the last process left it: one kept report and nothing in memory.
    kept = {
        "key": "chat-w9",
        "title": "worker 9",
        "reply": "deploy finished",
        "cut": False,
        "turns": 1,
        "unusable": {},
    }
    store.save(store.record_path(), {THREAD: {"chat-w9": kept}})

    # What start_dashboard runs at boot.
    await wakes.restore_pending_reports(_State())
    await _settle()

    assert [(key, "deploy finished" in prompt) for key, prompt, _ in woken] == [(THREAD, True)]
    assert _kept() == {}


@pytest.mark.asyncio
async def test_final_boot_start_flushes_reports_loaded_before_slots(woken):
    kept = {
        "key": "chat-w9",
        "title": "worker 9",
        "reply": "deploy finished",
        "cut": False,
        "turns": 1,
        "unusable": {},
    }
    store.save(store.record_path(), {THREAD: {"chat-w9": kept}})
    state = _State(present=False)
    await wakes.restore_pending_reports(state)
    await _settle()
    assert woken == []

    state._slots[THREAD] = state.thread
    await wakes.restore_pending_reports(state)
    await _settle()

    assert [(key, "deploy finished" in prompt) for key, prompt, _ in woken] == [(THREAD, True)]
    assert _kept() == {}


async def _publish_rehydrated_slot(monkeypatch, state):
    async def publish(_state, slot_name, **_kwargs):
        _state._slots[slot_name] = _state.thread
        return _state.thread

    monkeypatch.setattr(chat_persistence, "_rehydrate_slot_from_history_noted", publish)
    monkeypatch.setattr(chat_persistence._takeover_ordering, "retry_owed_unstamp", lambda *_: None)
    return await chat_persistence.rehydrate_slot_from_history_async(state, THREAD)


@pytest.mark.asyncio
async def test_a_kept_report_flushes_when_the_open_path_later_builds_its_slot(woken, monkeypatch):
    kept = {
        "key": "chat-w9",
        "title": "worker 9",
        "reply": "deploy finished",
        "cut": False,
        "turns": 1,
        "unusable": {},
    }
    store.save(store.record_path(), {THREAD: {"chat-w9": kept}})
    state = _State(present=False)
    state.deferred_member_slot_keys.clear()
    state.unrestored_slot_keys.clear()

    await wakes.restore_pending_reports(state)
    await _settle()
    assert woken == []

    assert await _publish_rehydrated_slot(monkeypatch, state) is state.thread
    await _settle()

    assert [(key, "deploy finished" in prompt) for key, prompt, _ in woken] == [(THREAD, True)]
    assert _kept() == {}


@pytest.mark.asyncio
async def test_a_restored_parked_send_the_drain_never_starts_does_not_hold_back_reports(
    woken, monkeypatch
):
    """A reopened thread holding a restored, accepted parked send that no drain
    starts still gets its kept report: the held send never blocks delivery."""
    from kiro_crew.shared_crew import admission_gate
    from kiro_crew.shared_crew.admission import OperationState
    from kiro_crew.shared_crew.admission_entry import QUEUED_WORK_META_KEY

    kept = {
        "key": "chat-w9",
        "title": "worker 9",
        "reply": "deploy finished",
        "cut": False,
        "turns": 1,
        "unusable": {},
    }
    store.save(store.record_path(), {THREAD: {"chat-w9": kept}})
    state = _State(present=False)
    state.thread._queue.append(
        {
            "id": "parked-send",
            "content": "accepted, never started",
            "meta": {QUEUED_WORK_META_KEY: "work-1"},
            slot_queue_repository.RESTORED_QUEUE_KEY: True,
        }
    )
    work = SimpleNamespace(
        session_key=f"dashboard:{THREAD}",
        extra={admission_gate.PARKED_KEY: True},
        runtime=None,
        state=OperationState.CANCELLED,
        reason=None,
    )

    class Service:
        enabled = True

        async def ensure_ready(self):
            return None

        async def current_work(self, work_id):
            return work

    monkeypatch.setattr(admission_gate, "installed_service", lambda: Service())
    await wakes.restore_pending_reports(state)
    await _settle()
    assert woken == []

    assert await _publish_rehydrated_slot(monkeypatch, state) is state.thread
    await _settle()

    assert [(key, "deploy finished" in prompt) for key, prompt, _ in woken] == [(THREAD, True)]
    assert _kept() == {}


@pytest.mark.asyncio
async def test_a_failed_removal_write_starts_no_wake_until_a_write_lands(woken, monkeypatch):
    state = _State(running=True)
    _report(state)
    await _settle()
    real_save = writer._save
    attempted = asyncio.Event()

    def fail_save(snapshot, *fenced):
        attempted_loop.call_soon_threadsafe(attempted.set)
        raise OSError(28, "No space left on device")

    attempted_loop = asyncio.get_running_loop()
    monkeypatch.setattr(writer, "_save", fail_save)
    monkeypatch.setattr(wakes, "PENDING_WRITE_RETRY_SECS", 0)
    state.thread.running = False
    wakes.schedule_flush(state, THREAD)
    await await_until(attempted, what="the failed removal write")
    assert woken == []

    monkeypatch.setattr(writer, "_save", real_save)
    await _settle()
    wakes.schedule_flush(state, THREAD)
    await _settle()
    assert len(woken) == 1
    assert _kept() == {}


@pytest.mark.usefixtures("no_disk_sync")
@pytest.mark.asyncio
async def test_a_post_replace_sync_failure_forgets_the_writer_cache(woken, monkeypatch):
    state = _State(running=True)
    _report(state)
    await _settle()
    real_fsync = store.fsync_dir
    broken = True
    failures = 0

    def sync(path):
        nonlocal failures
        if broken:
            failures += 1
            raise OSError(5, "EIO")
        real_fsync(path)

    monkeypatch.setattr(store, "fsync_dir", sync)
    # Not zero: the disk stays broken for several retries, and the loop must stay free.
    monkeypatch.setattr(wakes, "PENDING_WRITE_RETRY_SECS", 0.01)  # flake-ok: interval, no deadline
    state.thread.running = False
    wakes.schedule_flush(state, THREAD)
    await async_wait_until(lambda: failures > 0 and not wakes._tasks(state))

    # No write has landed, so the report is still owed.
    assert woken == []

    # Only the writer's own retry and the flush it schedules can deliver from here.
    broken = False
    await async_wait_until(lambda: len(woken) == 1)
    await _settle()
    assert len(woken) == 1
    assert _kept() == {}


@pytest.mark.asyncio
async def test_an_over_cap_removal_after_a_post_replace_failure_lands_before_its_wake(
    woken, monkeypatch
):
    state = _State(running=True)
    loop = asyncio.get_running_loop()
    failed = asyncio.Event()
    real_fsync = store.fsync_dir

    def fail_first_sync(path):
        monkeypatch.setattr(store, "fsync_dir", real_fsync)
        loop.call_soon_threadsafe(failed.set)
        raise OSError(5, "EIO")

    monkeypatch.setattr(store, "fsync_dir", fail_first_sync)
    _report(state)
    await await_until(failed, what="the first report replacement to fail its sync")
    await _settle()
    monkeypatch.setattr(store, "_MAX_BYTES", store.record_path().stat().st_size)

    wakes._record_report(state, "member-beta", "chat-b1", "worker b1", "x" * 3000)
    await _settle()
    state.thread.running = False
    wakes.schedule_flush(state, THREAD)
    await _settle()

    # A record at its cap still takes the write that starts a wake, and the one that
    # removes its report.
    assert [key for key, _, _ in woken] == [THREAD]
    assert THREAD not in wakes._pending(state)
    assert "member-beta" in wakes._pending(state)
    assert THREAD not in _kept()


@pytest.mark.asyncio
async def test_a_failed_first_write_of_a_new_report_is_tried_again(woken, monkeypatch):
    real_save = writer._save
    calls = 0

    def fail_once(snapshot, *previous):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError(28, "No space left on device")
        return real_save(snapshot, *previous)

    monkeypatch.setattr(writer, "_save", fail_once)
    monkeypatch.setattr(wakes, "PENDING_WRITE_RETRY_SECS", 0)
    _report(_State(running=True))
    await _settle()
    await _settle()

    assert calls == 2
    assert list(_kept()[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_failed_writes_of_several_reports_arm_one_retry(woken, monkeypatch):
    def fail_save(snapshot, *fenced):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(writer, "_save", fail_save)
    loop = asyncio.get_running_loop()
    timers = []
    real_call_later = loop.call_later

    def counting(delay, callback, *args):
        handle = real_call_later(delay, callback, *args)
        if delay == wakes.PENDING_WRITE_RETRY_SECS:
            timers.append(handle)
        return handle

    monkeypatch.setattr(loop, "call_later", counting)
    busy = _State(running=True)
    for n in range(3):
        _report(busy, f"chat-w{n}", "held")
    await _settle()
    try:
        assert len(timers) == 1
    finally:
        for handle in timers:
            handle.cancel()


@pytest.mark.asyncio
async def test_an_unreadable_record_is_never_replaced_before_it_is_read(woken, monkeypatch):
    before = _State(running=True)
    _report(before, "chat-w1", "kept from before")
    await _settle()

    real_load = store.load_record
    monkeypatch.setattr(store, "load_record", lambda path: (_ for _ in ()).throw(OSError(5, "EIO")))
    fresh = _State(running=True)
    _report(fresh, "chat-w2", "arrived while unreadable")
    await _settle()
    monkeypatch.setattr(store, "load_record", real_load)

    assert list(_kept()[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_a_record_that_is_not_valid_is_moved_aside_and_reads_as_none(woken):
    path = store.record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json", encoding="utf-8")

    await wakes.restore_pending_reports(_State())
    await _settle()

    assert woken == [] and not path.exists()
    assert [p.read_text(encoding="utf-8") for p in path.parent.glob("pending.json.damaged-*")] == [
        "not json"
    ]


@pytest.mark.asyncio
async def test_a_new_report_over_the_cap_stays_in_memory_without_changing_the_file(
    woken, monkeypatch, caplog
):
    busy = _State(running=True)
    _report(busy, "chat-w1", "held for the busy bot")
    await _settle()
    path = store.record_path()
    before = path.read_bytes()
    monkeypatch.setattr(store, "_MAX_BYTES", len(before))
    caplog.clear()

    other = "member-beta"
    wakes._record_report(busy, other, "chat-b1", "worker b1", "x" * 3000)
    await _settle()

    assert path.read_bytes() == before
    assert other in wakes._pending(busy)
    target = [
        record
        for record in caplog.records
        if record.name == writer.__name__
        and record.getMessage()
        == "pending worker report record is full: new reports kept in memory only"
    ]
    assert len(target) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["live", "startup"])
async def test_a_larger_replacement_keeps_the_last_durable_report(woken, monkeypatch, source):
    old_reply = "last durable reply"
    new_reply = "x" * 3000
    if source == "live":
        state = _State(running=True)
        _report(state, "chat-w1", old_reply)
        await _settle()
        monkeypatch.setattr(store, "_MAX_BYTES", store.record_path().stat().st_size)
        _report(state, "chat-w1", new_reply)
    else:
        stored = {
            "key": "chat-w1",
            "title": "worker chat-w1",
            "reply": old_reply,
            "cut": False,
            "turns": 1,
            "unusable": {},
        }
        store.save(store.record_path(), {THREAD: {"chat-w1": stored}})
        monkeypatch.setattr(store, "_MAX_BYTES", store.record_path().stat().st_size)
        state = _State(running=True)
        wakes._pending(state)[THREAD] = {
            "chat-w1": {
                **stored,
                "reply": new_reply,
            }
        }
        await wakes.restore_pending_reports(state)
        await _settle()
        wakes._pending_changed(state)
    await _settle()

    assert _kept()[THREAD]["chat-w1"]["reply"] == old_reply
    assert wakes._pending(state)[THREAD]["chat-w1"]["reply"] == new_reply


@pytest.mark.asyncio
async def test_a_delivery_removal_lands_while_new_reports_exceed_the_cap(woken, monkeypatch):
    busy = _State(running=True)
    _report(busy, "chat-w1", "held for the busy bot")
    await _settle()
    monkeypatch.setattr(store, "_MAX_BYTES", store.record_path().stat().st_size)
    other = "member-beta"
    wakes._record_report(busy, other, "chat-b1", "worker b1", "x" * 3000)
    await _settle()

    busy.thread.running = False
    wakes.schedule_flush(busy, THREAD)
    await _settle()

    assert [key for key, _, _ in woken] == [THREAD]
    assert _kept() == {}
    assert other in wakes._pending(busy)


@pytest.mark.asyncio
async def test_a_declined_wake_restores_the_report_before_another_write(woken, monkeypatch):
    state = _State(running=True)
    _report(state)
    await _settle()
    from kiro_crew.dashboard import mate_welcome

    monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", lambda *args, **kwargs: False)
    state.thread.running = False
    wakes.schedule_flush(state, THREAD)
    await _settle()

    assert list(_kept()[THREAD]) == ["chat-w1"]
    assert list(wakes._pending(state)[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_a_user_action_queued_during_the_exact_removal_runs_before_report(woken, monkeypatch):
    state = _State(running=True)
    _report(state)
    await _settle()
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), Event()
    real_save = writer._save

    def hold_removal(snapshot, *previous):
        if THREAD not in snapshot:
            loop.call_soon_threadsafe(entered.set)
            wait_until(release.is_set)
        return real_save(snapshot, *previous)

    monkeypatch.setattr(writer, "_save", hold_removal)
    state.thread.running = False
    wakes.schedule_flush(state, THREAD)
    try:
        await await_until(entered, what="the target report removal")
        assert wakes.queue_user_action(state, THREAD, "- answered the card")
    finally:
        release.set()
    await async_wait_until(lambda: len(woken) == 2)

    assert "answered the card" in woken[0][1]
    assert "PR #12 is green" in woken[1][1]


@pytest.mark.asyncio
async def test_cancelling_the_exact_removal_restores_before_the_flush_ends(woken, monkeypatch):
    state = _State(running=True)
    _report(state)
    await _settle()
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), Event()
    real_save = writer._save

    def hold_removal(snapshot, *previous):
        if THREAD not in snapshot:
            loop.call_soon_threadsafe(entered.set)
            wait_until(release.is_set)
        return real_save(snapshot, *previous)

    monkeypatch.setattr(writer, "_save", hold_removal)
    state.thread.running = False
    wakes.schedule_flush(state, THREAD)
    task = wakes._tasks(state)[THREAD]
    try:
        await await_until(entered, what="the target report removal")
        task.cancel()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await finished(task, "the cancelled report flush")
    await _settle()

    assert woken == []
    assert list(wakes._pending(state)[THREAD]) == ["chat-w1"]
    assert list(_kept()[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_reports_dropped_during_a_flushs_read_start_no_wake(woken, monkeypatch):
    state = _State()

    def page_while_deleted(slug):
        wakes._pending(state).pop(THREAD, None)
        return ""

    monkeypatch.setattr(wakes, "page_line", page_while_deleted)
    _report(state)
    await _settle()
    assert woken == []


@pytest.mark.asyncio
async def test_a_cron_report_is_not_acknowledged_until_its_own_write_lands(monkeypatch):
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), Event()
    real_save = writer._save

    def held_save(snapshot, *previous):
        if "cron:hourly" in snapshot.get(THREAD, {}):
            loop.call_soon_threadsafe(entered.set)
            wait_until(release.is_set)
        return real_save(snapshot, *previous)

    monkeypatch.setattr(writer, "_save", held_save)
    monkeypatch.setattr(mate_worker, "cron_worker_execution", lambda execution, config=None: True)
    monkeypatch.setattr(members_mod, "read_dm_binding", lambda slug: {"slot_key": THREAD})
    execution = ExecutionContext(
        "alpha", MemoryStoreRef("member-alpha", "alpha"), "member", "kirocrew"
    )
    job = CronJob(
        id="hourly",
        name="digest",
        message="read updates",
        member_id="alpha",
        execution_context=execution.to_record(),
    )
    state = _State(running=True)
    delivery = asyncio.create_task(wakes.note_cron_result(state, job, "cron:hourly", "done"))
    try:
        await await_until(entered, what="the cron report write")
        assert not delivery.done()
    finally:
        release.set()

    assert await delivery is True
    assert _kept()[THREAD]["cron:hourly"]["reply"] == "done"


@pytest.mark.asyncio
async def test_cancelling_a_cron_write_still_delivers_once_when_idle(woken, monkeypatch):
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), Event()
    real_save = store.save

    def held_save(path, pending, *fenced):
        if "cron:hourly" in pending.get(THREAD, {}):
            loop.call_soon_threadsafe(entered.set)
            wait_until(release.is_set)
        return real_save(path, pending, *fenced)

    def hold_flush_read(slug):
        wait_until(entered.is_set)
        return ""

    monkeypatch.setattr(store, "save", held_save)
    monkeypatch.setattr(wakes, "page_line", hold_flush_read)
    monkeypatch.setattr(mate_worker, "cron_worker_execution", lambda execution, config=None: True)
    monkeypatch.setattr(members_mod, "read_dm_binding", lambda slug: {"slot_key": THREAD})
    execution = ExecutionContext(
        "alpha", MemoryStoreRef("member-alpha", "alpha"), "member", "kirocrew"
    )
    job = CronJob(
        id="hourly",
        name="digest",
        message="read updates",
        member_id="alpha",
        execution_context=execution.to_record(),
    )
    state = _State()
    delivery = asyncio.create_task(wakes.note_cron_result(state, job, "cron:hourly", "done"))
    try:
        await await_until(entered, what="the cron report write")
        delivery.cancel()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await finished(delivery, "the cancelled cron delivery")
    await _settle()

    assert len(woken) == 1, "cancelled cron save did not schedule its report flush"
    assert "done" in woken[0][1]
    assert wakes._pending(state) == {}
    assert _kept() == {}


@pytest.mark.asyncio
async def test_shutdown_drain_waits_for_the_in_flight_writer(monkeypatch):
    monkeypatch.setattr(writer, "DRAIN_TIMEOUT_SECS", default_timeout())
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), Event()
    real_save = store.save

    def held_save(path, pending, *fenced):
        if THREAD in pending:
            loop.call_soon_threadsafe(entered.set)
            wait_until(release.is_set)
        return real_save(path, pending, *fenced)

    monkeypatch.setattr(store, "save", held_save)
    state = _State(running=True)
    _report(state)
    await await_until(entered, what="the pending report write at shutdown")

    try:
        drain = asyncio.create_task(wakes.drain_pending_writes(state))
    except Exception:
        release.set()
        raise
    try:
        await async_wait_until(
            lambda: bool(getattr(state, "_mate_pending_write_waiters", [])),
            describe=lambda: "the shutdown drain has not joined the writer",
        )
        assert not drain.done()
    finally:
        release.set()

    assert await finished(drain, "the pending-report shutdown drain") is True
    assert list(_kept()[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_shutdown_drain_retries_the_latest_failed_write_immediately(monkeypatch):
    monkeypatch.setattr(writer, "DRAIN_TIMEOUT_SECS", default_timeout())
    loop = asyncio.get_running_loop()
    attempted = asyncio.Event()
    calls = 0
    real_save = writer._save

    def fail_once(snapshot, *previous):
        nonlocal calls
        calls += 1
        loop.call_soon_threadsafe(attempted.set)
        if calls == 1:
            raise OSError(5, "EIO")
        return real_save(snapshot, *previous)

    monkeypatch.setattr(writer, "_save", fail_once)
    state = _State(running=True)
    _report(state)
    await await_until(attempted, what="the first pending-report write attempt")
    await async_wait_until(
        lambda: getattr(state, "_mate_pending_write_result", None)
        == (wakes._pending_generation(state), False)
    )

    assert await wakes.drain_pending_writes(state) is True
    assert calls == 2
    assert list(_kept()[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_timed_out_drain_keeps_the_last_good_file(monkeypatch):
    monkeypatch.setattr(writer, "DRAIN_TIMEOUT_SECS", 0)
    state = _State(running=True)
    _report(state)
    await _settle()
    before = _kept()
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), Event()
    real_save = writer._save

    def hold_newer_write(snapshot, *fenced):
        if "chat-w2" in snapshot.get(THREAD, {}):
            loop.call_soon_threadsafe(entered.set)
            wait_until(release.is_set)
        return real_save(snapshot, *fenced)

    monkeypatch.setattr(writer, "_save", hold_newer_write)
    _report(state, "chat-w2", "newer report")
    await await_until(entered, what="the newer pending-report write")
    try:
        assert await wakes.drain_pending_writes(state) is False
        assert _kept() == before
    finally:
        release.set()
    await _settle()


@pytest.mark.asyncio
async def test_drain_closes_removals_before_an_awaiting_flush_resumes(woken, monkeypatch):
    from kiro_crew.dashboard import mate_welcome

    state = _State(running=True)
    _report(state)
    await _settle()
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), Event()
    stopping = {"on": False}

    def hold_page_read(_slug):
        loop.call_soon_threadsafe(entered.set)
        wait_until(release.is_set)
        return ""

    monkeypatch.setattr(wakes, "page_line", hold_page_read)
    monkeypatch.setattr(mate_welcome, "app_is_stopping", lambda _state: stopping["on"])
    state.thread.running = False
    wakes.schedule_flush(state, THREAD)
    await await_until(entered, what="the flush read before taking its report")

    try:
        assert await wakes.drain_pending_writes(state) is True
        stopping["on"] = True
    finally:
        release.set()
    await _settle()

    assert woken == []
    assert list(wakes._pending(state)[THREAD]) == ["chat-w1"]
    assert list(_kept()[THREAD]) == ["chat-w1"]
    assert getattr(state, "_mate_pending_removals_closed", False) is True


@pytest.mark.asyncio
async def test_two_threads_flushing_together_never_write_a_delivered_report_back(
    woken,
):
    other = "member-beta"
    entry = {"title": "worker", "cut": False, "turns": 1, "unusable": {}}
    store.save(
        store.record_path(),
        {
            THREAD: {"chat-w1": {**entry, "key": "chat-w1", "reply": "alpha done"}},
            other: {"chat-b1": {**entry, "key": "chat-b1", "reply": "beta done"}},
        },
    )
    fresh = _State()
    fresh._slots[other] = _Thread(**{**vars(fresh.thread), "key": other, "agent": "beta"})

    await wakes.restore_pending_reports(fresh)
    await _settle()

    assert sorted(key for key, _, _ in woken) == [THREAD, other]
    assert _kept() == {}
    await _restart()
    assert len(woken) == 2


@pytest.mark.asyncio
async def test_a_cron_report_with_a_failed_write_stays_claimed_for_one_retry(monkeypatch):
    def fail_save(snapshot, *fenced):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(writer, "_save", fail_save)
    monkeypatch.setattr(mate_worker, "cron_worker_execution", lambda execution, config=None: True)
    monkeypatch.setattr(members_mod, "read_dm_binding", lambda slug: {"slot_key": THREAD})
    execution = ExecutionContext(
        "alpha", MemoryStoreRef("member-alpha", "alpha"), "member", "kirocrew"
    )
    job = CronJob(
        id="hourly",
        name="digest",
        message="read updates",
        member_id="alpha",
        execution_context=execution.to_record(),
    )
    state = _State(running=True)

    reported = await wakes.note_cron_result(state, job, "cron:hourly", "done")

    assert reported is True
    assert wakes._pending(state)[THREAD]["cron:hourly"]["reply"] == "done"


@pytest.mark.asyncio
async def test_api_only_start_restores_a_pending_worker_report(woken, tmp_path, monkeypatch):
    from test_dashboard_server_coverage import _start_api

    kept = {
        "key": "chat-w9",
        "title": "worker 9",
        "reply": "deploy finished",
        "cut": False,
        "turns": 1,
        "unusable": {},
    }
    store.save(store.record_path(), {THREAD: {"chat-w9": kept}})

    runner, state = await _start_api(tmp_path, monkeypatch, assume_kiro_ready=True)
    try:
        state.get_or_create_slot(THREAD, agent="alpha", mode=members_mod.DM_SLOT_MODE)
        await async_wait_until(
            lambda: len(woken) == 1,
            describe=lambda: "API-only startup did not restore the pending worker report",
        )
        await async_wait_until(lambda: _kept() == {})

        assert [(key, "deploy finished" in prompt) for key, prompt, _ in woken] == [
            (THREAD, True)
        ], "API-only startup did not restore the pending worker report"
        assert _kept() == {}
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_shutdown_saves_a_report_queued_behind_an_in_flight_write(monkeypatch):
    from kiro_crew import cli as cli_mod
    from kiro_crew import pre_exec_stops
    from kiro_crew import session as session_mod
    from kiro_crew import skill_usage
    from kiro_crew.apps import hooks_integration
    from kiro_crew.dashboard import crash_dump_store, kept_wake_marks
    from kiro_crew.shared_crew import admission_gate
    from kiro_crew.slack import gateway as gw

    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), Event()
    release_writer = Event()
    real_save = store.save

    def held_save(path, pending, *fenced):
        if THREAD in pending:
            loop.call_soon_threadsafe(entered.set)
            wait_until(release.is_set)
        return real_save(path, pending, *fenced)

    monkeypatch.setattr(store, "save", held_save)
    state = _State(running=True)
    _report(state)
    await await_until(entered, what="the pending worker report write")

    kept_at_exit: dict[str, dict[str, dict[str, object]]] = {}
    exit_reached = Event()

    def fake_exit(_code: int) -> None:
        kept_at_exit.update(store.load(store.record_path()))
        exit_reached.set()
        release_writer.set()

    no_exit = SimpleNamespace(_exit=MagicMock(side_effect=fake_exit))
    monkeypatch.setattr(gw, "os", no_exit)
    monkeypatch.setattr(gw, "drain_sign_in_refresher", AsyncMock())
    monkeypatch.setattr(gw, "_stop_session_environments", AsyncMock())
    monkeypatch.setattr(gw, "flush_audit_queue_before_hard_exit", AsyncMock())
    monkeypatch.setattr(gw, "run_pre_exec_stops", AsyncMock())
    monkeypatch.setattr(gw, "shutdown_exit_code", lambda _watchdog: 0)
    monkeypatch.setattr(gw, "persistence_lost_exit_code", lambda _task: 0)
    monkeypatch.setattr(gw, "listener_guard_exit_code", lambda _guard: 0)
    monkeypatch.setattr(gw, "bind_refused_exit_code", lambda _state: 0)
    monkeypatch.setattr(session_mod, "cleanup_orphaned_sessions", MagicMock())
    monkeypatch.setattr(hooks_integration, "stop_spawned_backends_at_exit", AsyncMock())
    monkeypatch.setattr(admission_gate, "shutdown_cleanup", AsyncMock(return_value=0))
    monkeypatch.setattr(skill_usage, "flush_all_for_shutdown", MagicMock(return_value=True))
    monkeypatch.setattr(pre_exec_stops, "drain_queued_writes", AsyncMock())
    monkeypatch.setattr(cli_mod, "drain_log_queue_before_hard_exit", AsyncMock())
    monkeypatch.setattr(crash_dump_store, "mark_clean_exit", AsyncMock())
    monkeypatch.setattr(kept_wake_marks, "save_at_exit", AsyncMock())

    orchestrator = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    orchestrator.dashboard_state = state
    orchestrator._dashboard_port = 0
    orchestrator._sign_in_refresher_task = None
    orchestrator._shutdown = AsyncMock()

    def release_when_shutdown_is_ready() -> None:
        wait_until(release_writer.is_set)
        release.set()

    releaser = Thread(target=release_when_shutdown_is_ready, name="test-pending-writer-release")
    releaser.start()
    shutdown = asyncio.create_task(orchestrator._shutdown_and_exit())
    try:
        await async_wait_until(
            lambda: bool(getattr(state, "_mate_pending_write_waiters", []))
            or exit_reached.is_set(),
            describe=lambda: "shutdown neither joined the writer nor reached the exit",
        )
        if getattr(state, "_mate_pending_write_waiters", []):
            release_writer.set()
        await finished(shutdown, "the gateway shutdown")
    finally:
        release_writer.set()
        release.set()
        releaser.join(FALLBACK_TIMEOUT_SECS)
        assert not releaser.is_alive(), "the pending-writer release thread did not finish"

    no_exit._exit.assert_called_once_with(0)
    assert list(kept_at_exit.get(THREAD, {})) == [
        "chat-w1"
    ], "shutdown exited before the queued worker report reached pending.json"


@pytest.mark.asyncio
async def test_a_declined_delivery_keeps_its_reserved_disk_room(woken, monkeypatch):
    state = _State(running=True)
    _report(state)
    await _settle()
    monkeypatch.setattr(store, "_MAX_BYTES", store.record_path().stat().st_size)
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), Event()
    real_save = writer._save

    def hold_removal(snapshot, *previous):
        if THREAD not in snapshot:
            loop.call_soon_threadsafe(entered.set)
            wait_until(release.is_set)
        return real_save(snapshot, *previous)

    monkeypatch.setattr(writer, "_save", hold_removal)
    state.thread.running = False
    wakes.schedule_flush(state, THREAD)
    try:
        await await_until(entered, what="the reserved report removal")
        _report(state, "chat-b1", "memory only")
        state.thread.running = True
    finally:
        release.set()
    await _settle()

    assert list(_kept()[THREAD]) == ["chat-w1"]
    assert set(wakes._pending(state)) == {THREAD}
    assert set(wakes._pending(state)[THREAD]) == {"chat-w1", "chat-b1"}


def _hold_removal(monkeypatch):
    """Hold the delivery removal write until the returned event is set."""
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), Event()
    real_save = writer._save

    def hold_removal(snapshot, *previous):
        if THREAD not in snapshot:
            loop.call_soon_threadsafe(entered.set)
            wait_until(release.is_set)
        return real_save(snapshot, *previous)

    monkeypatch.setattr(writer, "_save", hold_removal)
    return entered, release


@pytest.mark.asyncio
async def test_a_declined_batch_never_saves_its_older_reply_over_a_newer_saved_one(
    woken, monkeypatch
):
    state = _State(running=True)
    _report(state, "chat-u", "x" * 3000)
    _report(state, "chat-w", "older reply")
    await _settle()
    entered, release = _hold_removal(monkeypatch)
    state.thread.running = False
    wakes.schedule_flush(state, THREAD)
    try:
        await await_until(entered, what="the delivery removal")
        _report(state, "chat-w", "newer reply")
        newer = writer._plain(wakes._pending(state)[THREAD]["chat-w"])
        in_delivery = wakes._delivering(state)[THREAD]
        # The newer reply fits exactly beside both reservations of the batch.
        exact = {
            THREAD: {"chat-w": newer},
            f"{THREAD}\0chat-u": {"chat-u": writer._plain(in_delivery["chat-u"])},
            f"{THREAD}\0chat-w": {"chat-w": writer._plain(in_delivery["chat-w"])},
        }
        monkeypatch.setattr(store, "_MAX_BYTES", len(store._serialized(exact).encode("utf-8")))
        state.thread.running = True
    finally:
        release.set()
    await _settle()

    assert woken == []
    assert _kept()[THREAD]["chat-w"]["reply"] == "newer reply"
    held = wakes._pending(state)[THREAD]["chat-w"]
    assert held["reply"] == "newer reply" and held["turns"] == 2


@pytest.mark.asyncio
async def test_a_declined_merge_is_sized_with_every_report_its_batch_returns(
    woken, monkeypatch, caplog
):
    state = _State(running=True)
    for _ in range(9):
        _report(state, "chat-a", "short")
    _report(state, "chat-b", "the other worker")
    await _settle()
    assert list(_kept()[THREAD]) == ["chat-a", "chat-b"]
    entered, release = _hold_removal(monkeypatch)
    state.thread.running = False
    wakes.schedule_flush(state, THREAD)
    try:
        await await_until(entered, what="the two-report delivery removal")
        _report(state, "chat-a", "a longer newer reply")
        newer = writer._plain(wakes._pending(state)[THREAD]["chat-a"])
        other = writer._plain(wakes._delivering(state)[THREAD]["chat-b"])
        assert newer["turns"] == 1
        # The newer reply fits beside the returned chat-b with one turn. Merged
        # back with the declined nine turns it is one byte longer, so it fits
        # only while chat-b is left out of the size check.
        exact = {THREAD: {"chat-a": newer, "chat-b": other}}
        monkeypatch.setattr(store, "_MAX_BYTES", len(store._serialized(exact).encode("utf-8")))
        state.thread.running = True
    finally:
        release.set()
    await _settle()

    assert woken == []
    assert state._mate_pending_write_result[1] is True
    assert "exceed the record size limit" not in caplog.text
    assert _kept()[THREAD] == {"chat-a": newer, "chat-b": other}
    held = wakes._pending(state)[THREAD]
    assert held["chat-a"]["turns"] == 10 and set(held) == {"chat-a", "chat-b"}


@pytest.mark.asyncio
async def test_a_declined_memory_only_report_cannot_push_the_record_over_the_cap(
    woken, monkeypatch, caplog
):
    state = _State(running=True)
    monkeypatch.setattr(store, "_MAX_BYTES", len(store._serialized({}).encode("utf-8")))
    for _ in range(9):
        _report(state, "chat-w", "older memory-only reply")
    await _settle()
    assert wakes._pending(state)[THREAD]["chat-w"]["turns"] == 9
    assert _kept() == {}
    monkeypatch.setattr(store, "_MAX_BYTES", 1 << 20)
    entered, release = _hold_removal(monkeypatch)
    state.thread.running = False
    wakes.schedule_flush(state, THREAD)
    try:
        await await_until(entered, what="the memory-only delivery removal")
        _report(state, "chat-w", "newer reply")
        newer = writer._plain(wakes._pending(state)[THREAD]["chat-w"])
        assert newer["turns"] == 1
        # The newer reply fills the cap to the byte with one turn.
        exact = {THREAD: {"chat-w": newer}}
        monkeypatch.setattr(store, "_MAX_BYTES", len(store._serialized(exact).encode("utf-8")))
        state.thread.running = True
    finally:
        release.set()
    await _settle()

    assert woken == []
    assert state._mate_pending_write_result[1] is True
    assert not [
        record
        for record in caplog.records
        if record.getMessage() == "pending worker reports could not be kept on disk"
    ]
    assert _kept()[THREAD]["chat-w"] == newer
    assert wakes._pending(state)[THREAD]["chat-w"]["turns"] == 10


@pytest.mark.asyncio
async def test_a_newer_same_worker_report_does_not_keep_the_delivered_reply_on_disk(
    woken, monkeypatch
):
    state = _State(running=True)
    _report(state)
    await _settle()
    loop = asyncio.get_running_loop()
    blocked, release = asyncio.Event(), Event()
    limit: dict[str, int] = {}
    real_save = writer._save

    def hold_older_snapshot(snapshot, *previous):
        if not blocked.is_set() and "member-beta" in snapshot:
            limit["bytes"] = len(store._serialized(snapshot).encode("utf-8"))
            loop.call_soon_threadsafe(blocked.set)
            wait_until(release.is_set)
        return real_save(snapshot, *previous)

    monkeypatch.setattr(writer, "_save", hold_older_snapshot)
    wakes._record_report(state, "member-beta", "chat-b1", "worker b1", "held")
    await await_until(blocked, what="the older snapshot before same-worker replacement")
    monkeypatch.setattr(store, "_MAX_BYTES", limit["bytes"])
    state.thread.running = False
    wakes.schedule_flush(state, THREAD)
    await async_wait_until(lambda: not wakes._pending(state).get(THREAD))
    _report(state, "chat-w1", "x" * 3000)
    release.set()
    await _settle()

    assert woken and "PR #12 is green" in woken[0][1]
    assert THREAD not in _kept()


@pytest.mark.asyncio
async def test_a_failed_write_cannot_acknowledge_an_unchanged_stale_read_back(woken, monkeypatch):
    state = _State(running=True)
    _report(state)
    await _settle()
    loop = asyncio.get_running_loop()
    blocked, release = asyncio.Event(), Event()
    fail = {"next": True}
    limit: dict[str, int] = {}
    real_save = writer._save

    def fail_after_new_generation(snapshot, *previous):
        if fail["next"] and "member-beta" in snapshot:
            limit["bytes"] = len(store._serialized(snapshot).encode("utf-8"))
            loop.call_soon_threadsafe(blocked.set)
            wait_until(release.is_set)
            fail["next"] = False
            raise OSError(5, "EIO")
        return real_save(snapshot, *previous)

    monkeypatch.setattr(writer, "_save", fail_after_new_generation)
    wakes._record_report(state, "member-beta", "chat-b1", "worker b1", "held")
    await await_until(blocked, what="the write that clears the writer's prior state")
    monkeypatch.setattr(store, "_MAX_BYTES", limit["bytes"])
    state.thread.running = False
    wakes.schedule_flush(state, THREAD)
    await async_wait_until(lambda: not wakes._pending(state).get(THREAD))
    _report(state, "chat-w1", "x" * 3000)
    release.set()
    await _settle()

    assert woken and "PR #12 is green" in woken[0][1]
    assert THREAD not in _kept()
    if len(woken) == 1:
        assert wakes._pending(state)[THREAD]["chat-w1"]["reply"] == "x" * 3000
    else:
        assert "x" * 100 in woken[1][1]


@pytest.mark.asyncio
async def test_startup_merge_finishes_before_a_new_report_can_be_removed(woken, monkeypatch):
    stored = {
        "key": "chat-w1",
        "title": "stored",
        "reply": "stored reply",
        "cut": False,
        "turns": 1,
        "unusable": {},
    }
    store.save(store.record_path(), {THREAD: {"chat-w1": stored}})
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), Event()
    real_load = writer._load_or_set_aside

    def hold_load():
        loop.call_soon_threadsafe(entered.set)
        wait_until(release.is_set)
        return real_load()

    monkeypatch.setattr(writer, "_load_or_set_aside", hold_load)
    state = _State()
    restoring = asyncio.create_task(wakes.restore_pending_reports(state))
    await await_until(entered, what="the startup pending-report read")
    _report(state, "chat-w1", "new reply")
    await async_wait_until(
        lambda: not wakes._pending(state).get(THREAD) or THREAD not in wakes._tasks(state)
    )
    assert wakes._pending(state)[THREAD]["chat-w1"]["reply"] == "new reply"
    assert woken == []
    release.set()
    await finished(restoring, "the startup pending-report restore")
    await _settle()

    assert len(woken) == 1
    assert "new reply" in woken[0][1] and "stored reply" not in woken[0][1]


@pytest.mark.asyncio
async def test_a_report_being_removed_remains_visible_to_every_pending_check(woken, monkeypatch):
    state = _State(running=True)
    _report(state)
    await _settle()
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), Event()
    real_save = writer._save

    def hold_removal(snapshot, *previous):
        if THREAD not in snapshot:
            loop.call_soon_threadsafe(entered.set)
            wait_until(release.is_set)
        return real_save(snapshot, *previous)

    monkeypatch.setattr(writer, "_save", hold_removal)
    state.thread.running = False
    wakes.schedule_flush(state, THREAD)
    try:
        await await_until(entered, what="the visible report removal")
        assert wakes.has_pending_report(state, THREAD)
        assert wakes.has_pending(state, THREAD)
    finally:
        release.set()
    await _settle()


@pytest.mark.asyncio
async def test_shutdown_drain_follows_a_declined_deliverys_repair_write(woken, monkeypatch):
    monkeypatch.setattr(writer, "DRAIN_TIMEOUT_SECS", default_timeout())
    state = _State(running=True)
    _report(state)
    await _settle()
    loop = asyncio.get_running_loop()
    removal_entered, removal_release = asyncio.Event(), Event()
    repair_entered, repair_release = asyncio.Event(), Event()
    real_save = writer._save

    def hold_writes(snapshot, *previous):
        if THREAD not in snapshot:
            loop.call_soon_threadsafe(removal_entered.set)
            wait_until(removal_release.is_set)
        else:
            loop.call_soon_threadsafe(repair_entered.set)
            wait_until(repair_release.is_set)
        return real_save(snapshot, *previous)

    monkeypatch.setattr(writer, "_save", hold_writes)
    state.thread.running = False
    wakes.schedule_flush(state, THREAD)
    await await_until(removal_entered, what="the delivery removal before shutdown")
    state.thread.running = True
    drain = asyncio.create_task(wakes.drain_pending_writes(state))
    removal_release.set()
    try:
        await await_until(repair_entered, what="the declined delivery repair write")
        assert not drain.done()
    finally:
        repair_release.set()
    assert await finished(drain, "the stable pending-report drain") is True
    await _settle()


@pytest.mark.asyncio
async def test_in_place_restart_drains_pending_reports_after_cut_turns(monkeypatch):
    from test_restart_waits_for_cut_turns import _dashboard_restart, _Restart

    restart = _Restart()
    drained: list[object] = []

    async def drain(state: object) -> bool:
        drained.append(state)
        restart.order.append("drain")
        return True

    monkeypatch.setattr(wakes, "drain_pending_writes", drain)
    restarting = asyncio.ensure_future(_dashboard_restart(restart, monkeypatch))
    waited_on = asyncio.ensure_future(restart.turn.waited_on.wait())
    try:
        await asyncio.wait_for(
            asyncio.wait({waited_on, restarting}, return_when=asyncio.FIRST_COMPLETED),
            default_timeout(),
        )
        # The cut turn records its save, then ends.
        restart.order.append("saved")
        restart.turn.set_result(None)
        await asyncio.wait_for(restarting, timeout=default_timeout())
    finally:
        waited_on.cancel()
        restart.turn.cancel()
        await asyncio.gather(waited_on, restarting, return_exceptions=True)

    assert restart.order == ["close_all", "waits", "saved", "drain", "exec"], restart.order
    assert drained == [restart.state]


def test_the_first_write_syncs_the_directory_it_creates(tmp_path, monkeypatch):
    synced: list[Path] = []
    monkeypatch.setattr(store, "fsync_dir", lambda path, **kw: synced.append(path))
    path = tmp_path / "member-records" / "worker-reports" / "pending.json"
    report = {
        "key": "chat-w1",
        "title": "w",
        "reply": "r",
        "cut": False,
        "turns": 1,
        "unusable": {},
    }

    store.save(path, {THREAD: {"chat-w1": report}})
    store.save(path, {THREAD: {"chat-w1": report}})

    assert synced == [path.parent, path.parent.parent, path.parent, path.parent.parent]


def test_a_failed_parent_directory_sync_is_retried_on_the_next_save(tmp_path, monkeypatch):
    synced: list[Path] = []
    path = tmp_path / "member-records" / "worker-reports" / "pending.json"
    record_parent = path.parent.parent
    failed = False

    def fail_first_parent_sync(directory: Path, **kwargs) -> None:
        nonlocal failed
        synced.append(directory)
        if directory == record_parent and not failed:
            failed = True
            raise OSError(5, "EIO")

    monkeypatch.setattr(store, "fsync_dir", fail_first_parent_sync)
    report = {
        "key": "chat-w1",
        "title": "w",
        "reply": "r",
        "cut": False,
        "turns": 1,
        "unusable": {},
    }

    with pytest.raises(OSError, match="EIO"):
        store.save(path, {THREAD: {"chat-w1": report}})
    store.save(path, {THREAD: {"chat-w1": report}})

    assert synced == [path.parent, record_parent, path.parent, record_parent]


def test_a_damaged_row_is_left_out_and_the_others_are_kept(tmp_path):
    path = tmp_path / "pending.json"
    good = {"key": "k", "title": "t", "reply": "r", "cut": False, "turns": 1, "unusable": {}}
    store.save(path, {THREAD: {"good": good}})
    raw = path.read_text(encoding="utf-8").replace('"threads": {', '"threads": {"x": {"bad": 1}, ')
    path.write_text(raw, encoding="utf-8")

    assert store.load(path) == {THREAD: {"good": good}}
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError):
        store.load(path)
