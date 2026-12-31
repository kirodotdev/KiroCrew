"""The overnight restart cuts running turns; the next start resumes them in order.

The overnight update restarts whether or not turns run (the maintainer's ruling),
so the resume carries the work: every chat with a running turn is recorded, in
any phase (streaming, inside a tool call, waiting on an approval card), running
turns in the order their runs started, and the next start dispatches them in
that order. The sub-agent runs it cuts are recorded with them.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from kiro_crew.dashboard import restart_resume


def _slot(*, running: bool = True, started: float | None = None, key: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        _turn_in_flight_generation=1 if running else 0,
        _run_started_at=started,
        _dashboard_card_exempt=False,
        key=key,
    )


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(restart_resume, "config_dir", lambda: tmp_path)
    return tmp_path


@pytest.mark.asyncio
async def test_running_turns_are_recorded_in_the_order_their_runs_started(home):
    state = SimpleNamespace(
        _slots={
            # Names out of start order on purpose: the record follows the clock.
            "a-mid-stream": _slot(started=30.0),
            "b-mid-tool": _slot(started=10.0),
            "c-approval-pending": _slot(started=20.0),
            "d-idle": _slot(running=False, started=None),
        }
    )
    await restart_resume.record_running_slots(state)
    recorded = json.loads(restart_resume.intent_path().read_text(encoding="utf-8"))
    assert recorded == ["b-mid-tool", "c-approval-pending", "a-mid-stream"]


@pytest.mark.asyncio
async def test_a_held_resume_goes_after_the_running_turns(home, monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_resume_all.waiting_names", lambda state: {"held-z", "held-a"}
    )
    state = SimpleNamespace(
        _slots={
            "held-z": _slot(running=False),
            "running": _slot(started=5.0),
            "held-a": _slot(running=False),
        }
    )
    await restart_resume.record_running_slots(state)
    recorded = json.loads(restart_resume.intent_path().read_text(encoding="utf-8"))
    assert recorded == ["running", "held-a", "held-z"]


@pytest.mark.asyncio
async def test_the_sub_agent_runs_of_every_cut_chat_are_recorded(home, monkeypatch):
    seen: dict[str, object] = {}

    def running_ids(subagents, cut_chats):
        seen["cut"] = cut_chats
        return ["run-1"]

    def write_record(run_ids, *, stop, build):
        seen["ids"] = run_ids

    monkeypatch.setattr("kiro_crew.subagent_restart_resume.running_ids", running_ids)
    monkeypatch.setattr("kiro_crew.subagent_restart_resume.write_record", write_record)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils.effective_session_key", lambda slot: slot.key
    )
    state = SimpleNamespace(
        subagents=object(),
        _slots={
            "mid-tool": _slot(started=1.0, key="k-tool"),
            "approval": _slot(started=2.0, key="k-approval"),
            "idle": _slot(running=False, key="k-idle"),
        },
    )
    await restart_resume.record_running_slots(state)
    assert seen["cut"] == frozenset({"k-tool", "k-approval"})
    assert seen["ids"] == ["run-1"]


def test_the_record_is_taken_in_its_written_order_once(home):
    restart_resume.write_intent(["second-name-first", "a-later"])
    assert restart_resume.take_intent_ordered() == ["second-name-first", "a-later"]
    assert restart_resume.take_intent_ordered() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("held", ["read", "delete"])
async def test_a_held_restart_record_does_not_keep_the_update_cut_chats_from_resuming(
    home, monkeypatch, caplog, held
):
    """Windows refuses to delete a file another program holds open."""
    restart_resume.write_intent(["planned"])
    monkeypatch.setattr(restart_resume, "running_build", lambda: "1.0")
    restart_resume.write_last_stop(["stop-cut"])
    monkeypatch.setattr(restart_resume, "running_build", lambda: "2.0")
    record = restart_resume.intent_path()
    owner, name = (restart_resume, "_read") if held == "read" else (type(record), "unlink")
    real = getattr(owner, name)

    def refuse(path, *args, **kwargs):
        if path == record:
            raise PermissionError(13, "being used by another process")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(owner, name, refuse)
    # The open-tab restore must build the stop's chat, or the resume below drops it.
    assert "stop-cut" in restart_resume.recorded_slot_names()
    caplog.clear()
    calls: list[dict] = []

    def start_resume_all(state, claims, **kwargs):
        calls.append(kwargs)
        return 202, {"total": len(kwargs["only"])}

    monkeypatch.setattr("kiro_crew.dashboard.chat_resume_all.start_resume_all", start_resume_all)
    await restart_resume.resume_after_restart(SimpleNamespace())

    assert [call["order"] for call in calls] == [["stop-cut"]]
    assert record.exists(), "a later boot inside the age limit may still take it"
    warnings = [r.getMessage() for r in caplog.records if r.name == restart_resume.__name__]
    assert len([m for m in warnings if str(record) in m]) == 1
    assert "Resume after restart failed" not in warnings


def test_an_unreadable_stop_record_does_not_hide_the_planned_chats_from_the_restore(home):
    restart_resume.write_intent(["planned"])
    restart_resume.last_stop_path().write_text("[]", encoding="utf-8")
    real = restart_resume._read

    def refuse(path):
        if path == restart_resume.last_stop_path():
            raise PermissionError(13, "being used by another process")
        return real(path)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(restart_resume, "_read", refuse)
        assert restart_resume.recorded_slot_names() == frozenset({"planned"})


@pytest.mark.asyncio
async def test_a_stop_records_in_run_start_order_and_a_new_build_takes_it_in_that_order(
    home, monkeypatch
):
    # The desktop app's overnight install stops the gateway: the stop's record is
    # the one the next start, on another build, resumes.
    state = SimpleNamespace(_slots={"z-first": _slot(started=1.0), "a-second": _slot(started=2.0)})
    monkeypatch.setattr(restart_resume, "running_build", lambda: "1.0")
    await restart_resume.record_running_slots(state, stop=True)
    monkeypatch.setattr(restart_resume, "running_build", lambda: "2.0")
    assert restart_resume.take_stop_cut_by_update_ordered() == ["z-first", "a-second"]
    assert restart_resume.take_stop_cut_by_update_ordered() == []


@pytest.mark.asyncio
async def test_the_next_start_dispatches_in_the_recorded_order(home, monkeypatch):
    restart_resume.write_intent(["late-start", "early-name"][::-1])
    calls: list[dict] = []

    def start_resume_all(state, claims, **kwargs):
        calls.append(kwargs)
        return 202, {"total": len(kwargs["only"])}

    monkeypatch.setattr("kiro_crew.dashboard.chat_resume_all.start_resume_all", start_resume_all)
    monkeypatch.setattr(restart_resume, "take_stop_cut_by_update_ordered", lambda: ["stop-cut"])
    await restart_resume.resume_after_restart(SimpleNamespace())
    assert calls and calls[0]["order"] == ["early-name", "late-start", "stop-cut"]
    assert calls[0]["only"] == frozenset({"early-name", "late-start", "stop-cut"})
    assert calls[0]["user_origin"] is False


def test_the_resume_run_dispatches_candidates_in_the_given_order(monkeypatch):
    from kiro_crew.dashboard import chat_resume_all

    started: list[list[str]] = []
    monkeypatch.setattr(
        chat_resume_all,
        "collect_interrupted_idle",
        lambda state, **kw: [("a", object()), ("b", object()), ("c", object())],
    )

    async def run(state, candidates, claims, outcome, *, user_origin, wake=False):
        started.append([name for name, _slot in candidates])

    monkeypatch.setattr(chat_resume_all, "_run_in_background", run)
    monkeypatch.setattr(chat_resume_all, "_track", lambda state, task: None)

    import asyncio

    async def drive():
        status, _body = chat_resume_all.start_resume_all(
            SimpleNamespace(), {"app": ""}, order=["c", "a"], user_origin=False
        )
        await asyncio.sleep(0)
        return status

    assert asyncio.run(drive()) == 202
    assert started == [["c", "a", "b"]]


def test_a_later_chat_dispatches_second_whatever_loads_or_locks_first(monkeypatch):
    import asyncio

    from kiro_crew.dashboard import chat_resume_all

    order: list[str] = []
    first_loaded = asyncio.Event()

    async def load(slot):
        if slot.key == "first":
            # The first chat's transcript read is the slow one.
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            first_loaded.set()

    async def settled(state):
        return None

    async def continue_slot_turn(state, slot, **kw):
        assert "before_dispatch" not in kw, "the next chat waits for this call to return"
        if slot.key == "first":
            # Its slot lock is held a moment by other work.
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        order.append(f"{slot.key} queued")
        if slot.key == "first":
            # The queue drain awaits a lookup before the turn starts.
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        order.append(f"{slot.key} started")

    monkeypatch.setattr(chat_resume_all, "load_window_off_loop", load)
    monkeypatch.setattr(chat_resume_all, "_memory_preparation_settled", settled)
    monkeypatch.setattr(chat_resume_all._ch, "continue_slot_turn", continue_slot_turn)
    monkeypatch.setattr(chat_resume_all, "_slot_replaced_while_queued", None, raising=False)
    slots = [
        ("first", SimpleNamespace(key="first", task=None)),
        ("second", SimpleNamespace(key="second", task=None)),
    ]
    outcome = {"resumed": [], "skipped": [], "failed": []}
    asyncio.run(chat_resume_all._resume_candidates(SimpleNamespace(), slots, {"app": ""}, outcome))
    assert order == ["first queued", "first started", "second queued", "second started"]
    assert outcome["resumed"] == ["first", "second"]


def _idle_chat(tail: list[dict]) -> SimpleNamespace:
    slot = _slot(running=False)
    slot.mode = ""
    slot.messages = [{"role": "user", "content": "go", "ts": "2026-12-13T10:00:00+00:00"}, *tail]
    return slot


_REMOVED = {
    "role": "error",
    "content": "Kiro Crew was updated, and the version this copy runs from was removed",
    "ts": "2026-12-13T10:00:05+00:00",
    "meta": {"notice": "install_removed"},
}

#: The process started before the card above was written.
_STARTED = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc).timestamp()


@pytest.mark.asyncio
async def test_a_chat_an_update_cut_by_removing_the_install_resumes_with_the_restart(home):
    """Once an install manager deletes the version a gateway runs from, no
    agent can start, and every turn ends on the "install removed" card. The restart
    that brings the new version in is the first chance they have to run again, so
    the record names them after the turns it cuts itself."""
    state = SimpleNamespace(
        start_time=_STARTED,
        _slots={
            "cut-by-removal": _idle_chat([_REMOVED]),
            "running": _slot(started=5.0),
            "other-error": _idle_chat([{**_REMOVED, "meta": {"kind": "transient_retry"}}]),
            "answered-after": _idle_chat(
                [_REMOVED, {"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}]
            ),
        },
    )
    await restart_resume.record_running_slots(state)
    recorded = json.loads(restart_resume.intent_path().read_text(encoding="utf-8"))
    assert recorded == ["running", "cut-by-removal"]


@pytest.mark.asyncio
async def test_a_card_an_earlier_process_wrote_is_left_to_the_person(home):
    """A card from before this process started already had its restart: the chat
    is not rerun unattended at every later restart."""
    later = datetime(2026, 12, 13, 11, 0, tzinfo=timezone.utc).timestamp()
    state = SimpleNamespace(
        start_time=later,
        _slots={
            "old-card": _idle_chat([_REMOVED]),
            "no-stamp": _idle_chat([{**_REMOVED, "ts": ""}]),
            "running": _slot(started=5.0),
        },
    )
    await restart_resume.record_running_slots(state)
    recorded = json.loads(restart_resume.intent_path().read_text(encoding="utf-8"))
    assert recorded == ["running"]


@pytest.mark.asyncio
async def test_the_desktop_apps_stop_records_them_too(home):
    state = SimpleNamespace(start_time=_STARTED, _slots={"cut-by-removal": _idle_chat([_REMOVED])})
    await restart_resume.record_running_slots(state, stop=True)
    assert "cut-by-removal" in restart_resume.read_last_stop()
