"""The boot after a planned restart (``restart_resume``), through the Resume-all run.

Pins the record a planned restart writes and the next boot reads once: the boot
resumes the chats it names through ``start_resume_all`` and clears it, a Bot thread
(slot mode ``member``) among them, with no resumed turn counted as one the person
sent; a record older than a restart takes, an empty record and a crash boot with no
record resume nothing, and a too-old record that names chats is logged; a recorded chat the run refuses is reported by its code; and
the dashboard boot schedules the pass once every saved chat is back, never awaiting it.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from chat_resume_all_helpers import dispatched_fixture  # noqa: F401
from chat_resume_all_helpers import _drain, _frames, _interrupted
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_handlers as ch
from kiro_crew.dashboard import chat_resume_all as mod
from kiro_crew.dashboard import chat_utils
from kiro_crew.testing.clock import ManualClock


def _record(monkeypatch, tmp_path, names: list[str] | None) -> Path:
    """Point the record at *tmp_path*; write *names* as a planned restart would."""
    from kiro_crew.dashboard import restart_resume

    path = tmp_path / "resume-intent.json"
    monkeypatch.setattr(restart_resume, "intent_path", lambda: path)
    if names is not None:
        restart_resume.write_intent(names)
    return path


def _boot(state) -> MagicMock:
    from kiro_crew.dashboard import restart_resume

    async def _go() -> None:
        await restart_resume.resume_after_restart(state)
        await _drain(state)

    frames = _frames(state)
    asyncio.run(_go())
    return frames


def test_a_planned_restart_resumes_only_the_chats_it_recorded_once(
    tmp_path, dispatched, monkeypatch
):
    state = _make_state(tmp_path)
    _interrupted(state.get_or_create_slot("cut"))
    _interrupted(state.get_or_create_slot("crashed-earlier"))
    path = _record(monkeypatch, tmp_path, ["cut"])

    ((event, outcome),) = [c.args for c in _boot(state).call_args_list]

    assert event == mod.RESUME_ALL_DONE_FRAME
    assert outcome["resumed"] == ["cut"]
    assert not path.exists(), "the record is cleared after its one attempt"
    dispatched.started.assert_awaited_once()
    # The next boot finds no record and resumes nothing, so it never loops.
    _boot(state)
    dispatched.started.assert_awaited_once()


@pytest.mark.parametrize("asked", ["2020-01-01T00:00:00Z", ""], ids=["old", "fresh"])
def test_a_planned_restart_goes_on_with_the_wake_up_it_cut_not_with_an_older_turn(
    tmp_path, dispatched, monkeypatch, asked
):
    """A request that a crash cut waits for the person, also below a cut wake-up."""
    cut = {"kind": "gateway_restart_interruption"}

    def _chat(state):
        slot = state.get_or_create_slot("chat")
        slot.append("user", "count the files", "msg", asked, meta={"mid": "m-count"})
        slot.append("error", "The gateway restarted", "msg", asked, meta=cut)
        slot.append("user", "note RED", "msg", meta={"inboxDeliveryId": "sch_a_1"})
        slot.append("error", "The gateway restarted", "msg", meta=cut)
        return slot

    state = _make_state(tmp_path)
    slot = _chat(state)
    _record(monkeypatch, tmp_path, ["chat"])
    ((_event, outcome),) = [c.args for c in _boot(state).call_args_list]

    assert outcome["resumed"] == ["chat"]
    (entry,) = list(slot._queue)
    assert "cutTurn" not in entry["meta"]

    if not asked:  # an old one is left to the Resume of its own chat
        pressed = _make_state(tmp_path)
        slot = _chat(pressed)

        async def _press() -> None:
            assert mod.start_resume_all(pressed, {"app": ""})[0] == 202
            await _drain(pressed)

        asyncio.run(_press())
        (entry,) = list(slot._queue)
        assert entry["meta"]["cutTurn"]


def _lineage_from_these_slots(monkeypatch) -> None:
    """The Crew Mode lineage from the test's own slots, as the shared count
    fixture builds it, so no root a test sees is remembered past it."""
    from kiro_crew import crew_mode

    monkeypatch.setattr(crew_mode, "_known_roots", set())
    monkeypatch.setattr(crew_mode, "_known_mate_roots", set())
    monkeypatch.setattr(crew_mode, "persisted_parents", dict)
    monkeypatch.setattr(crew_mode, "_live_cfg", lambda: None)


def test_a_planned_restart_resumes_a_bot_thread_it_recorded_once(tmp_path, dispatched, monkeypatch):
    """A Bot thread (slot mode ``member``) resumes with the chat page's sessions.

    The Resume-all button still counts the chat page's sessions only: a Bot
    thread has a Resume of its own on the Bot's page.
    """
    _lineage_from_these_slots(monkeypatch)
    state = _make_state(tmp_path)
    _interrupted(state.get_or_create_slot("chat"))
    dm = state.get_or_create_slot("dm")
    _interrupted(dm)
    dm.mode = "member"
    path = _record(monkeypatch, tmp_path, ["chat", "dm"])

    assert [name for name, _ in mod.collect_interrupted_idle(state, crew_mode=True)] == ["chat"]
    ((_event, outcome),) = [c.args for c in _boot(state).call_args_list]

    assert sorted(outcome["resumed"]) == ["chat", "dm"]
    assert [e["content"] for e in dm._queue] == [chat_utils._AUTO_RESUME_MSG]
    assert not path.exists()
    assert dispatched.started.await_count == 2
    _boot(state)
    assert dispatched.started.await_count == 2


def test_a_planned_restart_resumes_a_crew_mode_worker_with_its_conductor(
    tmp_path, dispatched, monkeypatch
):
    """A worker chat the restart cut resumes by itself, in the recorded order.

    The Resume-all button leaves a listed conductor's worker to its conductor
    (``crew_mode``); the gateway's own restart resume owns every chat it cut.
    """
    _lineage_from_these_slots(monkeypatch)
    state = _make_state(tmp_path)
    _interrupted(state.get_or_create_slot("conductor"))
    _interrupted(state.get_or_create_slot("worker"))
    monkeypatch.setattr(mod, "_crew_roots", lambda _state: {"worker": "conductor"})
    path = _record(monkeypatch, tmp_path, ["worker", "conductor"])

    # The button still leaves the worker with its conductor.
    assert [name for name, _ in mod.collect_interrupted_idle(state, crew_mode=True)] == [
        "conductor"
    ]
    ((_event, outcome),) = [c.args for c in _boot(state).call_args_list]

    assert outcome["resumed"] == ["worker", "conductor"]
    assert dispatched.started.await_count == 2
    assert not path.exists()


def test_a_planned_restart_resumes_no_chat_as_a_turn_the_person_sent(
    tmp_path, dispatched, monkeypatch
):
    """The gateway resumes the recorded chats, not a person: the cut turn may have
    been a check-in, a cron or a loop wake, and the record is a data-home file.
    So no resumed turn carries the person's origin, a Bot thread's or a chat
    page session's."""
    _lineage_from_these_slots(monkeypatch)
    state = _make_state(tmp_path)
    chat = state.get_or_create_slot("chat")
    _interrupted(chat)
    dm = state.get_or_create_slot("dm")
    _interrupted(dm)
    dm.mode = "member"
    _record(monkeypatch, tmp_path, ["chat", "dm"])

    _boot(state)

    for slot in (chat, dm):
        (entry,) = list(slot._queue)
        assert entry["content"] == chat_utils._AUTO_RESUME_MSG
        assert entry.get("_directive_user_origin") is not True, slot.key


def test_a_planned_restart_resumes_a_bot_threads_workers_and_a_listed_roots(
    tmp_path, dispatched, monkeypatch
):
    """A session a Bot thread dispatched resumes beside the Bot thread, and a Crew
    Mode worker whose root is listed resumes too: nothing else wakes it."""
    _lineage_from_these_slots(monkeypatch)
    state = _make_state(tmp_path)
    state.get_or_create_slot("dm").mode = "member"
    state.get_or_create_slot("bot-worker")._created_by = "dm"
    state.get_or_create_slot("conductor").agent = "kirocrew-conductor"
    crew_worker = state.get_or_create_slot("crew-worker")
    crew_worker._created_by = "conductor"
    names = ["dm", "bot-worker", "conductor", "crew-worker"]
    for name in names:
        _interrupted(state._slots[name])
    _record(monkeypatch, tmp_path, names)

    ((_event, outcome),) = [c.args for c in _boot(state).call_args_list]

    assert sorted(outcome["resumed"]) == ["bot-worker", "conductor", "crew-worker", "dm"]
    assert [e["content"] for e in crew_worker._queue] == [chat_utils._AUTO_RESUME_MSG]


def _approval_pending(state, slot) -> None:
    pending = MagicMock()
    pending.done.return_value = False
    slot._approval_futures = {"tool-1": pending}


def _queued_now(state, slot) -> None:
    slot.queue_append("a card queued in this process")


def _children_running(state, slot) -> None:
    key = ch.effective_session_key(slot)
    state.subagents = SimpleNamespace(running_agents_for=lambda k: ["child"] if k == key else [])


@pytest.mark.parametrize(
    ("hold", "skipped"),
    [
        (_approval_pending, [{"slot": "dm", "code": "slot_approval_pending"}]),
        (_queued_now, [{"slot": "dm", "code": "slot_queue_pending"}]),
        # Never a candidate, so no run starts and no frame is sent.
        (_children_running, None),
    ],
    ids=["approval", "queue", "sub-agents"],
)
def test_a_recorded_bot_thread_is_refused_as_any_chat_is(
    hold, skipped, tmp_path, dispatched, monkeypatch
):
    _lineage_from_these_slots(monkeypatch)
    state = _make_state(tmp_path)
    dm = state.get_or_create_slot("dm")
    _interrupted(dm)
    dm.mode = "member"
    hold(state, dm)
    _record(monkeypatch, tmp_path, ["dm"])

    frames = [c.args for c in _boot(state).call_args_list]

    dispatched.started.assert_not_awaited()
    if skipped is None:
        assert frames == []
    else:
        ((_event, outcome),) = frames
        assert outcome["resumed"] == []
        assert outcome["skipped"] == skipped


def test_a_record_left_by_a_restart_that_never_happened_resumes_nothing(
    tmp_path, dispatched, monkeypatch
):
    """A record older than a restart takes belongs to a restart that did not run.

    A later crash boot must not resume those chats, and the record is still
    cleared so no boot reads it again.
    """
    import os
    import time

    from kiro_crew.dashboard import restart_resume

    state = _make_state(tmp_path)
    _interrupted(state.get_or_create_slot("cut"))
    path = _record(monkeypatch, tmp_path, ["cut"])
    old = time.time() - restart_resume._INTENT_MAX_AGE_SECS - 60
    os.utime(path, (old, old))

    assert _boot(state).call_args_list == []
    dispatched.started.assert_not_awaited()
    assert not path.exists()


@pytest.mark.parametrize(
    ("record", "age_min", "resumed", "warned"),
    [
        (b'["cut-a", "cut-b"]', 31, [], True),
        (b'["cut-a", "cut-b"]', 29, ["cut-a", "cut-b"], False),
        (b"[]", 31, [], False),
    ],
    ids=["too-old", "fresh", "too-old-and-empty"],
)
def test_a_record_too_old_to_resume_logs_its_age_and_how_many_chats_it_named(
    tmp_path, monkeypatch, caplog, record, age_min, resumed, warned
):
    """Without the line, the chats stay interrupted and nothing in the log says why."""
    from kiro_crew.dashboard import restart_resume

    path = _record(monkeypatch, tmp_path, None)
    path.write_bytes(record)
    clock = ManualClock()
    clock.install(monkeypatch, restart_resume)
    then = clock.time() - age_min * 60
    os.utime(path, (then, then))

    with caplog.at_level(logging.WARNING, logger=restart_resume.__name__):
        assert restart_resume.take_intent_ordered() == resumed

    lines = [r.getMessage() for r in caplog.records if r.name == restart_resume.__name__]
    expected = (
        "Resume after restart: 2 chat(s) not resumed: the restart's record is "
        "31 min old, over the 30 min limit"
    )
    assert lines == ([expected] if warned else [])
    assert not path.exists()


def test_a_planned_restart_with_no_running_chat_clears_an_earlier_record(tmp_path, monkeypatch):
    """An empty record removes a stale one, so it cannot outlive this restart."""
    from kiro_crew.dashboard import restart_resume

    path = _record(monkeypatch, tmp_path, ["left-over"])
    assert path.exists()
    restart_resume.write_intent([])
    assert not path.exists()


@pytest.mark.parametrize("mode", ["", "member"], ids=["chat", "bot-thread"])
def test_a_boot_with_no_record_resumes_nothing(mode, tmp_path, dispatched, monkeypatch):
    """A crash writes no record: its chats keep Resume and wait for the owner."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("crashed")
    slot.mode = mode
    _interrupted(slot)
    path = _record(monkeypatch, tmp_path, None)

    assert _boot(state).call_args_list == []
    dispatched.started.assert_not_awaited()
    # The chat is left exactly as the crash left it: one unanswered user row.
    assert [(m["role"], m["content"]) for m in slot.messages] == [("user", "refactor the parser")]
    assert not path.exists()


def test_a_recorded_chat_waiting_on_an_approval_is_refused_and_cleared(
    tmp_path, dispatched, monkeypatch
):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("asks")
    _interrupted(slot)
    path = _record(monkeypatch, tmp_path, ["asks"])
    pending = MagicMock()
    pending.done.return_value = False
    slot._approval_futures = {"tool-1": pending}

    ((_event, outcome),) = [c.args for c in _boot(state).call_args_list]

    assert outcome["skipped"] == [{"slot": "asks", "code": "slot_approval_pending"}]
    assert not path.exists()
    dispatched.started.assert_not_awaited()


def test_the_dashboard_boot_schedules_the_resume_once_ready_and_never_awaits_it():
    """Off the boot path: one call behind ``state.ready`` and the last chat, not awaited."""
    from kiro_crew.dashboard import server

    after = inspect.getsource(server._start_after_tabs)
    assert after.count("schedule_resume_after_restart(state)") == 1
    # A plain function awaits nothing.
    assert not inspect.iscoroutinefunction(server._start_after_tabs)
    start = inspect.getsource(server.start_dashboard)
    assert start.index("state.ready = True") < start.index("_start_after_tabs")


@pytest.mark.parametrize("taken", [True, False])
def test_the_chats_step_of_the_restore_ends_once_both_records_are_taken(
    tmp_path, dispatched, monkeypatch, taken
):
    from kiro_crew.dashboard import crash_dump_store, restart_resume

    steps: list[str] = []
    monkeypatch.setattr(crash_dump_store, "restore_step_ended", steps.append)
    _record(monkeypatch, tmp_path, ["cut"])
    if not taken:
        monkeypatch.setattr(restart_resume, "take_intent_ordered", MagicMock(side_effect=OSError))
    _boot(_make_state(tmp_path))
    assert steps == (["chats"] if taken else [])
