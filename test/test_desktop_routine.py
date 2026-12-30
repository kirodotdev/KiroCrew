"""A scheduled job that works in apps: who may make one, and how a run of it goes.

The cron tool and the turn are stand-ins; the hold runs on fakes; the chats are real
slots.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from cron_gateway_integration_helpers import _make_gw_for_llm, _make_llm_job
from test_crew_api_schedule_cron_branch import _execute

from kiro_crew import member_memory_auth
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent.hold import Hold
from kiro_crew.config.loader import config_dir
from kiro_crew.cron import CronService
from kiro_crew.cron_service import run_mode
from kiro_crew.cron_service.execution import close_run
from kiro_crew.cron_service.model import ROUTINE_CHANGED_NOTE
from kiro_crew.dashboard import chat_runner, chat_trust_restart, deferred_approvals
from kiro_crew.dashboard import desktop_routine as routine
from kiro_crew.dashboard import full_chat_waits, mate_welcome
from kiro_crew.dashboard.answering_mode import chat_trusts
from kiro_crew.dashboard.chat_api import turn_stop
from kiro_crew.dashboard.chat_delivery import steer_into_running_turn
from kiro_crew.dashboard.chat_turn import turn_ending
from kiro_crew.dashboard.desktop_run import Ask
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as desk
from kiro_crew.dashboard.handlers import cron
from kiro_crew.dashboard.handlers import desktop_agent_sessions_routes as panel_routes
from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer
from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
from kiro_crew.dashboard.state_parts.slot_directory import SlotOrigin
from kiro_crew.messaging.commands import note_user_stop
from kiro_crew.slack.turn_requester import forget_turn_requester
from kiro_crew.testing.wait import async_wait_until, finished

JOB = SimpleNamespace(
    id="job1",
    name="Weekday summary",
    message="Write my summary in Notes.",
    schedule=SimpleNamespace(at_ts=None),
)
ARGS = {
    "name": "Weekday summary",
    "message": "Write my summary in Notes.",
    "cron_expr": "0 9 * * 1-5",
    "works_in_apps": True,
}


class _State:
    def __init__(self) -> None:
        self.sessions = MagicMock()
        self._slots: dict[str, _ChatSlot] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self.subagents = None
        self.looks: list[str] = []
        self.helpers_cards: dict[str, list[dict[str, Any]]] = {}
        self.answered: list[tuple[str, bool]] = []

    def get_slot(self, name: str) -> Any:
        return self._slots.get(name)

    def get_or_create_slot(self, name: "str | None", *, origin: Any = None) -> _ChatSlot:
        name = name or f"chat-new-{len(self._slots)}"
        slot = self._slots.setdefault(name, _ChatSlot(name))
        slot._origin = origin
        return slot

    def live_slot_count(self) -> int:
        return len(self._slots)

    def push_slots_update(self) -> None:
        pass

    def pending_coordinator_approvals(self, slot_key: str) -> list[dict[str, Any]]:
        self.looks.append(slot_key)
        return self.helpers_cards.get(slot_key, [])

    def resolve_approval(self, approval_id: str, approved: bool) -> None:
        self.answered.append((approval_id, approved))


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    hold = Hold(idle_reader=lambda _t: 3600.0, frontmost=lambda _p: True)
    monkeypatch.setattr(hold, "_start_poller_locked", lambda: None)
    monkeypatch.setattr(hold_mod, "_HOLD", hold)
    monkeypatch.setattr(routine, "_LOOK_SECS", 0.0)
    state = _State()
    agent = desk.DesktopAgent(state, is_macos=lambda: True, hold=hold)
    agent.read_facts = lambda: desk.Facts(computer_use_on=True, preview=True)
    state._desktop_agent = agent  # type: ignore[attr-defined]
    chat = state.get_or_create_slot("desk", origin=SlotOrigin.DESKTOP_AGENT)
    made = SimpleNamespace(state=state, agent=agent, hold=hold, chat=chat, turns=[], here=True)
    made.asked, made.holds_back, made.notices = [], False, []
    made.looks = state.looks

    async def gate(job: Any) -> bool:
        made.asked.append(job)
        return made.holds_back

    made.gate = gate

    def dispatch(_state: Any, slot: Any, prompt: str, **_kw: Any) -> bool:
        made.turns.append((slot, prompt))
        slot._task = asyncio.get_running_loop().create_future()
        return True

    async def takes_run(_state: Any) -> bool:
        return made.here

    monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", dispatch)
    monkeypatch.setattr(
        "kiro_crew.dashboard.state.append_and_surface",
        lambda _state, _slot, *row, meta: made.notices.append((*row, meta)),
    )
    monkeypatch.setattr(panel_routes, "panel_takes_run", takes_run)
    monkeypatch.setattr(routine, "_screen_locked", lambda: False)
    yield made
    for slot in state._slots.values():
        slot._task = None
    hold.reset()


async def _running(world: SimpleNamespace) -> _ChatSlot:
    await async_wait_until(lambda: bool(world.turns), describe=lambda: "the routine's turn")
    return world.turns[0][0]


# ── making one ──


def _person_asks(world: SimpleNamespace) -> None:
    """The panel's chat does the person's own request."""
    world.hold.start_run("dashboard:desk")
    world.chat._turn_owner_sent = True


@pytest.mark.parametrize(
    "source",
    [
        "a sub-agent",
        "a job",
        "another chat",
        "an app",
        "a channel",
        "nobody named",
        "the panel's chat, no request going",
        "the panel's chat, its request paused",
        "the panel's chat, its request stopped",
        "the panel's chat, a request of its other chat",
        "the panel's chat, a report or someone else's words",
    ],
)
def test_only_the_persons_request_makes_one(world, source: str) -> None:
    keys = {
        "a sub-agent": "subagent:a1",
        "a job": "cron:job1",
        "another chat": "dashboard:chat-1",
        "an app": "dashboard:app-1",
        "a channel": "slack:C1:1.0",
        "nobody named": "",
    }
    key = keys.get(source, "dashboard:desk")
    # Everything but the source is as in the person's own request.
    world.hold.start_run(key)
    world.chat._turn_owner_sent = True
    assert routine.refusal(world.state, "dashboard:desk", dict(ARGS)) == (
        "" if key == "dashboard:desk" else routine.NOT_FROM_HERE
    )
    origins = {"an app": SlotOrigin.APP}
    if key.startswith("dashboard:") and source in keys:
        other = world.state.get_or_create_slot(
            key.removeprefix("dashboard:"), origin=origins.get(source, SlotOrigin.USER)
        )
        other._turn_owner_sent = True
    if source.endswith("no request going"):
        world.hold.turn_ended("dashboard:desk")
    elif source.endswith("paused"):
        world.hold.pause()
    elif source.endswith("stopped"):
        world.hold.stop()
    elif source.endswith("other chat"):
        world.hold.start_run("dashboard:desk-2")
    elif source.endswith("words"):
        world.chat._turn_owner_sent = False
    assert routine.refusal(world.state, key, dict(ARGS)) == routine.NOT_FROM_HERE


def test_it_takes_only_words_and_a_time(world) -> None:
    _person_asks(world)
    assert (
        routine.refusal(world.state, "dashboard:desk", {**ARGS, "agent": None, "silent": False})
        == ""
    )
    for extra in (
        {"command": "ls"},
        {"approval_mode": "auto"},
        {"wait_for_host_sign_in": False},
        {"channel": "C1"},
    ):
        said = routine.refusal(world.state, "dashboard:desk", {**ARGS, **extra})
        assert said.startswith("Error") and next(iter(extra)) in said


@pytest.fixture
def tool(tmp_path, monkeypatch) -> Any:
    """``cron_add`` as the gateway's route calls it, on a store of its own."""
    from kiro_crew import mcp_cron
    from kiro_crew.mcp_caller import CallerContext, current_caller, set_current_caller

    monkeypatch.setattr(mcp_cron, "config_dir", lambda: tmp_path)

    def call(args: dict[str, Any], *, checked: bool) -> str:
        before = current_caller()
        caller = CallerContext(session_key="dashboard:desk", from_gateway=True)
        set_current_caller(replace(caller, works_in_apps=checked))
        try:
            return mcp_cron._call_tool_locally("cron_add", args)
        finally:
            set_current_caller(before)

    return call


def test_the_answer_names_the_routine_and_its_time_and_no_other_place(tool, tmp_path) -> None:
    answer = tool({**ARGS, "strict_schedule": True}, checked=True)
    [job] = CronService(tmp_path).list_jobs()
    assert job.works_in_apps is True and "Weekday summary" in answer and "9:00" in answer
    assert "chat tab" not in answer and "bell" not in answer


def test_a_caller_the_route_did_not_check_makes_none(tool, tmp_path) -> None:
    assert tool(dict(ARGS), checked=False) == routine.NOT_FROM_HERE
    assert tool({**ARGS, "works_in_apps": False}, checked=False).startswith("Added")
    [job] = CronService(tmp_path).list_jobs()
    assert job.works_in_apps is False


@pytest.mark.parametrize(
    ("edit", "stays"),
    [
        ({"name": "Summary"}, True),
        ({"message": "Write my summary in Notes.", "cron_expr": "0 9 * * 1-5"}, True),
        ({"message": "Empty the Trash."}, False),
        ({"cron_expr": "0 10 * * 1-5"}, False),
        ({"timezone": "Asia/Tokyo"}, False),
        ({"folder_id": "f1"}, True),
        ({"channel": "C0123456789"}, False),
        ({"agent_id": "someone"}, False),
        ({"timeout_secs": 60}, False),
        ({"strict_schedule": False}, False),
        ({"wait_for_host_sign_in": False}, False),
        # The owner's own switch, alone.
        ({"approval_mode": "auto"}, True),
        ({"approval_mode": "auto", "message": "Send it."}, False),
    ],
)
def test_other_words_or_another_time_are_not_what_the_person_asked_the_panel(
    tmp_path, edit: dict[str, Any], stays: bool
) -> None:
    crons = CronService(tmp_path)
    kwargs = {"cron_expr": "0 9 * * 1-5", "strict_schedule": True}
    job = crons.add_job("r", "Write my summary in Notes.", works_in_apps=True, **kwargs)
    crons.update_job(job.id, **edit)
    after = CronService(tmp_path).get_job(job.id)
    assert after.works_in_apps is stays and after.enabled is stays
    assert after.user_paused is not stays
    assert after.last_error == (None if stays else ROUTINE_CHANGED_NOTE)
    assert after.approval_mode == ("auto" if edit == {"approval_mode": "auto"} else "")
    # Resumed, it is an ordinary job.
    crons.enable_job(job.id, True)
    resumed = CronService(tmp_path).get_job(job.id)
    assert resumed.enabled is True and resumed.works_in_apps is stays


def test_trust_goes_with_what_it_was_for_and_reads_is_not_offered(tmp_path) -> None:
    crons = CronService(tmp_path)
    job = crons.add_job("r", "Write it.", works_in_apps=True, cron_expr="0 9 * * *")
    crons.update_job(job.id, approval_mode="trust")
    with pytest.raises(ValueError, match="on Normal or on Trust"):
        crons.update_job(job.id, approval_mode="trust_reads")
    assert CronService(tmp_path).get_job(job.id).approval_mode == "auto"
    crons.update_job(job.id, message="Send it.")
    after = CronService(tmp_path).get_job(job.id)
    assert (after.works_in_apps, after.enabled, after.approval_mode) == (False, False, "")


# ── running one ──


def test_one_that_would_open_a_chat_more_than_once_a_day_is_refused(tool) -> None:
    said = tool({**ARGS, "cron_expr": "0 * * * *"}, checked=True)
    assert said.startswith("Error") and "at most once a day" in said


@pytest.mark.parametrize(
    ("wait", "routine_", "enabled", "due"),
    [
        (routine.READY_SECS - 5, True, True, True),
        (routine.READY_SECS + 60, True, True, False),
        (routine.READY_SECS - 5, False, True, False),
        (routine.READY_SECS - 5, True, False, False),
    ],
)
def test_the_app_is_told_of_a_routine_that_is_due_soon(
    tmp_path, wait: float, routine_: bool, enabled: bool, due: bool
) -> None:
    crons = CronService(tmp_path)
    kwargs = {"at_ts": time.time() + wait, "works_in_apps": routine_, "enabled": enabled}
    crons.add_job("r", "Tidy up.", **kwargs)
    assert routine.due_soon(SimpleNamespace(crons=crons)) is due
    assert routine.due_soon(SimpleNamespace(crons=None)) is False


def test_the_app_is_told_of_the_last_seconds_before_a_day_that_the_routine_skips(
    tmp_path, monkeypatch
) -> None:
    crons = CronService(tmp_path)
    at = datetime(2030, 5, 1, 23, 59, 55, tzinfo=timezone.utc).timestamp()
    kwargs: dict[str, Any] = {"at_ts": at, "timezone": "UTC", "skip_dates": ["2030-05-02"]}
    crons.add_job("r", "Tidy up.", works_in_apps=True, **kwargs)
    monkeypatch.setattr(routine, "time", SimpleNamespace(time=lambda: at - 45))
    assert routine.due_soon(SimpleNamespace(crons=crons)) is True


def test_the_app_is_not_told_of_a_day_that_the_routine_skips(tmp_path) -> None:
    crons = CronService(tmp_path)
    at = datetime.now(timezone.utc) + timedelta(seconds=routine.READY_SECS - 5)
    kwargs: dict[str, Any] = {"at_ts": at.timestamp(), "timezone": "UTC", "works_in_apps": True}
    job = crons.add_job("r", "Tidy up.", **kwargs)
    assert routine.due_soon(SimpleNamespace(crons=crons)) is True
    crons.update_job(job.id, skip_dates=[at.strftime("%Y-%m-%d")])
    assert routine.due_soon(SimpleNamespace(crons=crons)) is False


@pytest.mark.parametrize(
    ("clock", "due"), [("09:00:00", False), ("23:50:10", True), ("23:55:00", True)]
)
def test_a_one_time_routine_on_a_skipped_day_is_due_at_midnight_only_when_it_still_runs_then(
    tmp_path, monkeypatch, clock: str, due: bool
) -> None:
    crons = CronService(tmp_path)
    at = datetime.fromisoformat(f"2030-05-01T{clock}+00:00").timestamp()
    kwargs: dict[str, Any] = {"at_ts": at, "timezone": "UTC", "skip_dates": ["2030-05-01"]}
    crons.add_job("r", "Tidy up.", works_in_apps=True, **kwargs)
    late = datetime(2030, 5, 1, 23, 59, 20, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(routine, "time", SimpleNamespace(time=lambda: late))
    assert routine.due_soon(SimpleNamespace(crons=crons)) is due


def test_a_yearly_routine_with_skipped_days_is_asked_about_without_a_warning(
    tmp_path, monkeypatch, caplog
) -> None:
    crons = CronService(tmp_path)
    skipped = ["2031-01-01", "2032-01-01"]
    kwargs: dict[str, Any] = {"cron_expr": "0 9 1 1 *", "timezone": "UTC", "skip_dates": skipped}
    crons.add_job("r", "Tidy up.", works_in_apps=True, **kwargs)
    now = datetime(2030, 5, 1, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(routine, "time", SimpleNamespace(time=lambda: now))
    caplog.clear()
    for _ in range(3):
        assert routine.due_soon(SimpleNamespace(crons=crons)) is False
    assert not [record for record in caplog.records if record.name == "kiro_crew.cron"]


@pytest.mark.parametrize(
    ("clock", "due"),
    [
        ("2026-03-08T01:58:30-05:00", False),
        ("2026-03-08T03:28:30-04:00", True),
        ("2026-03-09T02:27:30-04:00", False),
        ("2026-03-09T02:28:30-04:00", True),
    ],
)
def test_the_app_is_told_when_the_scheduler_will_run_it_also_as_the_clock_changes(
    tmp_path, monkeypatch, clock: str, due: bool
) -> None:
    # There is no 02:30 on the 8th: the scheduler runs it at 03:30, in the new time.
    crons = CronService(tmp_path)
    kwargs: dict[str, Any] = {"cron_expr": "30 2 * * *", "timezone": "America/Toronto"}
    crons.add_job("r", "Tidy up.", works_in_apps=True, **kwargs)
    at = datetime.fromisoformat(clock).timestamp()
    monkeypatch.setattr(routine, "time", SimpleNamespace(time=lambda: at))
    assert routine.due_soon(SimpleNamespace(crons=crons)) is due


def _fire(world: SimpleNamespace, job: Any = JOB, *, manual: bool = False) -> Any:
    return routine.fire(world.state, job, manual=manual, gates=(world.gate,))


async def _over(world: SimpleNamespace, slot: _ChatSlot, *rows: tuple[str, str]) -> None:
    for role, content in rows:
        slot.messages.append({"role": role, "content": content})
    slot._task = None
    world.hold.turn_ended(desk._session_key(slot))


@pytest.mark.asyncio
async def test_each_run_is_a_run_in_a_new_chat_of_the_panel(world) -> None:
    world.agent.slot_name = "desk"
    seen = []
    for said in ("Written.", "Written again."):
        fired = asyncio.create_task(_fire(world))
        slot = await _running(world)
        world.turns.clear()
        run = world.hold.snapshot()
        assert slot._origin == SlotOrigin.DESKTOP_AGENT and slot.title == JOB.name
        assert run.state == "running" and run.session_key == desk._session_key(slot)
        assert world.agent.current_slot() is slot
        # Its request entry is a routine's own, and says nothing of what is in front now.
        assert [entry["source"] for entry in slot._pending_context] == [desk.CONTEXT_SOURCE]
        entry = str(slot._pending_context)
        assert "nobody at the Mac to allow" in entry
        assert not [w for w in ("shortest route", "Front app", "cron_add") if w in entry]
        await _over(world, slot, ("assistant", said))
        assert await finished(fired, "the run") == (routine.DONE, said)
        seen.append(slot)
    assert seen[0] is not seen[1] and world.chat not in seen


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rows", "how"),
    [
        ([("error", "Not signed in.")], (routine.FAILED, "Not signed in.")),
        ([("assistant", "I start."), ("error", "Cut off.")], (routine.FAILED, "Cut off.")),
        ([("error", "Again."), ("assistant", "Written.")], (routine.DONE, "Written.")),
        ([], (routine.FAILED, "The routine ended with no answer")),
    ],
)
async def test_a_turn_that_failed_is_a_failure(world, rows: Any, how: tuple[str, str]) -> None:
    fired = asyncio.create_task(_fire(world))
    await _over(world, await _running(world), *rows)
    assert await finished(fired, "the run") == how


def _on_trust(world: SimpleNamespace) -> SimpleNamespace:
    job = SimpleNamespace(**vars(JOB), works_in_apps=True, enabled=True, approval_mode="auto")
    world.state.crons = SimpleNamespace(get_job=lambda _id: job)
    return job


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ends", ["over", "stop", "fails", "cancelled", "switched off", "no routine", "removed"]
)
async def test_the_owners_trust_holds_for_the_run_alone(world, ends: str) -> None:
    job = _on_trust(world)
    fired = asyncio.create_task(_fire(world, job))
    slot = await _running(world)
    # For its own calls and for those of what it starts; the chat's own mode is not written.
    assert chat_trusts(slot) and chat_trusts(slot, granted=True)
    assert (slot._trust, slot._trust_reads, slot._trust_scope) == (False, False, "")
    assert not chat_trusts(world.chat)
    if ends == "over":
        await _over(world, slot, ("assistant", "Written."))
    elif ends == "stop":
        world.hold.stop("person")
    elif ends == "fails":
        await _over(world, slot, ("error", "Cut off."))
    elif ends == "cancelled":
        fired.cancel()
        await asyncio.gather(fired, return_exceptions=True)
    elif ends == "switched off":
        job.approval_mode = ""
        run_mode.jobs_stored([job])
        job.approval_mode = "auto"  # back on in the middle: for the next run
    elif ends == "no routine":
        job.works_in_apps = False
    else:
        run_mode.forget(job.id)
    assert not chat_trusts(slot) and not chat_trusts(slot, granted=True)
    if not fired.done():
        # The run itself goes on, and its cards still have their two minutes.
        assert run_mode.routine_runs(slot.key)
        await _over(world, slot, ("assistant", "Done."))
        await finished(fired, "the run")
    assert slot.key not in run_mode._ROUTINES and slot.key not in run_mode._LENT


def test_an_update_that_leaves_trust_takes_nothing_back(tmp_path, monkeypatch) -> None:
    crons = CronService(tmp_path)
    job = crons.add_job("r", "Write it.", works_in_apps=True, cron_expr="0 9 * * *")
    crons.update_job(job.id, approval_mode="trust")
    slot = _ChatSlot("chat-r")
    with run_mode.lent_to_chat("chat-r", job.id, lambda: "auto"):
        crons.update_job(job.id, name="Another name")
        assert run_mode.lends_tab(slot)
        with monkeypatch.context() as broken, pytest.raises(OSError):
            broken.setattr(crons, "_save", MagicMock(side_effect=OSError("disk full")))
            crons.update_job(job.id, approval_mode="")
        assert run_mode.lends_tab(slot), "a save that failed changed nothing"
        crons.update_job(job.id, approval_mode="")
        assert not run_mode.lends_tab(slot)


@pytest.mark.asyncio
async def test_trust_turned_off_from_a_terminal_is_taken_back_and_not_given_again(tmp_path) -> None:
    gateway = CronService(tmp_path)
    job = gateway.add_job("r", "Write it.", works_in_apps=True, cron_expr="0 9 * * *")
    gateway.update_job(job.id, approval_mode="trust")
    slot = _ChatSlot("chat-r")
    with run_mode.lent_to_chat("chat-r", job.id, lambda: "auto"):
        # The CLI is a process of its own: the gateway learns of it as it reads the store again.
        terminal = CronService(tmp_path)
        with _in_another_process():
            terminal.update_job(job.id, approval_mode="")
        assert run_mode.lends_tab(slot)
        await gateway.list_jobs_async(True)
        assert not run_mode.lends_tab(slot)
        with _in_another_process():
            terminal.update_job(job.id, approval_mode="trust")
        await gateway.list_jobs_async(True)
        assert not run_mode.lends_tab(slot), "back on is for the next run"


def _in_another_process() -> Any:
    """As in a process that runs no routine."""
    return patch.object(run_mode, "jobs_stored")


@pytest.fixture
def lent(tmp_path, monkeypatch) -> Iterator[Any]:
    """A real chat that a routine on Trust runs in, its own turn over, a helper at work."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    slot = state.get_or_create_slot("chat-r")
    with run_mode.lent_to_chat("chat-r", "job1", lambda: "auto"):
        yield SimpleNamespace(state=state, slot=slot)


def test_a_restart_brings_back_no_trust_that_a_routine_lent(lent) -> None:
    # What the gateway writes down of its chats' modes, to give them back after a restart.
    assert chat_trusts(lent.slot, granted=True)
    assert not chat_trust_restart._held_now(lent.state)
    lent.slot._trust = True
    assert [held.mode for held in chat_trust_restart._held_now(lent.state)] == ["trust"]


def _turn_is_over(slot: Any) -> None:
    """What ``queue_cycle`` clears of a turn at its end."""
    slot._turn_steered = slot._turn_user_sent = slot._turn_owner_sent = False


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["the owner", "another chat's agent"])
async def test_words_steered_in_end_it_for_a_helper_too_with_no_call_in_between(lent, who) -> None:
    task = MagicMock()
    task.done.return_value = False
    lent.slot.task = task
    lent.slot._acp_client = MagicMock(supports_steer=True, steer=AsyncMock(return_value=True))
    person = who == "the owner"
    await steer_into_running_turn(
        lent.state, lent.slot, "wait", user_origin=person, owner_origin=person, admission={}
    )
    _turn_is_over(lent.slot)
    assert not chat_trusts(lent.slot, granted=True)
    assert run_mode.routine_runs("chat-r")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("actor", "keeps"),
    [("", False), ("app", False), ("cron", False), ("gateway", True), ("subagent", True)],
)
async def test_a_new_turn_that_is_not_the_routines_own_ends_it(lent, actor: str, keeps) -> None:
    # The panel, the chat page, regenerate, a queued message: each is a turn of this chat. A
    # read-only chat refuses it after this point, so no backend is needed.
    lent.slot.executor = "remote"
    await chat_runner._run_chat(lent.state, lent.slot, "and one more thing", _turn_actor=actor)
    _turn_is_over(lent.slot)
    assert chat_trusts(lent.slot, granted=True) is keeps
    assert run_mode.routine_runs("chat-r") is keeps


def test_text_queued_for_the_chat_ends_it_and_reading_the_queue_does_not(lent) -> None:
    forget_turn_requester(lent.slot, queued=True)
    assert chat_trusts(lent.slot, granted=True)
    # The source is the sender's to name.
    entry = {"content": "note", "source": desk.CONTEXT_SOURCE, "injectedAt": time.time()}
    assert lent.slot.append_pending_context(entry)
    assert not chat_trusts(lent.slot, granted=True)


def test_kiro_crews_own_note_takes_nothing_back(lent) -> None:
    turn_ending._correct_leak_on_next_turn(lent.slot)
    assert [entry["content"] for entry in lent.slot._pending_context]
    assert chat_trusts(lent.slot, granted=True)
    # The same entry from anyone else does: whose it is says the caller, not its text or source.
    assert lent.slot.append_pending_context(dict(lent.slot._pending_context[0]))
    assert not chat_trusts(lent.slot, granted=True)


@pytest.mark.parametrize(
    ("origin", "ends"),
    [
        ({"directive_user_origin": True}, True),
        ({"directive_user_origin": True, "directive_channel_origin": True}, True),
        ({"directive_teammate_origin": ("tailscale:42",)}, True),
        ({"kind": "subagent_completion"}, False),
    ],
)
def test_a_persons_message_ends_it_as_it_is_queued(lent, origin: Any, ends: bool) -> None:
    lent.slot.queue_append("and one more thing", **origin)
    assert chat_trusts(lent.slot, granted=True) is not ends


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["discord", "telegram", "teams"])
async def test_a_message_in_a_conversation_that_resumed_the_chat_ends_it(
    lent, tmp_path, channel: str
) -> None:
    await _write_in(channel, "dashboard:chat-r", tmp_path)
    assert not chat_trusts(lent.slot, granted=True)
    assert not run_mode.routine_runs("chat-r")


@pytest.mark.asyncio
async def test_a_message_in_a_conversation_of_its_own_takes_nothing_back(lent, tmp_path) -> None:
    await _write_in("telegram", None, tmp_path)
    assert chat_trusts(lent.slot, granted=True)


async def _write_in(channel: str, resumed: "str | None", tmp_path: Any) -> None:
    """A person writes in a direct message of *channel*, which resumed *resumed*."""
    import discord_sessions_helpers as discord
    import telegram_sessions_helpers as telegram
    import test_teams_sessions as teams

    from kiro_crew.messaging.link import ChannelLink
    from kiro_crew.messaging.session_resume import RoutingDecision

    if channel == "teams":
        sessions = teams._Sessions()
        sessions.set_mirror_link(resumed, ChannelLink("teams", "CONV"), accepts_inbound=True)
        log = teams._ConversationLog(teams._rows("Launch plan"))
        dispatcher = teams._dispatcher(sessions, teams._Client(), log)
        await dispatcher.handle_message(teams._inbound("carry on"))
        return
    if channel == "discord":
        dispatcher, _client, sessions = discord._dispatcher({"u1"}, discord._log())
        message = discord._message("carry on")
    else:
        dispatcher, _client, sessions, _ = telegram._dispatcher(tmp_path)
        message = telegram._dm("carry on")
    route = RoutingDecision(resumed_key=resumed)
    dispatcher._session_resume.route = AsyncMock(return_value=route)
    await dispatcher.handle_message(message)
    if resumed:
        assert sessions.last_key == resumed


@pytest.mark.asyncio
async def test_a_stop_in_that_conversation_ends_it(lent) -> None:
    await note_user_stop(MagicMock(), "dashboard:chat-r", "")
    assert not chat_trusts(lent.slot, granted=True)


def test_an_answer_typed_on_a_card_ends_it(lent) -> None:
    forget_turn_requester(lent.slot)
    assert not chat_trusts(lent.slot, granted=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", [False, True])
async def test_words_to_a_helper_itself_end_it_and_the_parents_do_not(lent, agent: bool) -> None:
    helper = SimpleNamespace(
        done=False, root_session_key="dashboard:chat-r", parent_session_key="dashboard:chat-r"
    )
    lent.state.subagents = MagicMock(_agents={"h1": helper})
    lent.state.subagents.get.return_value = helper
    lent.state.subagents.follow_up_run = AsyncMock(return_value=(True, ""))

    @web.middleware
    async def who(request: web.Request, handler: Any) -> Any:
        request["internal_auth"] = agent
        return await handler(request)

    app = web.Application(middlewares=[who])
    app["state"] = lent.state
    app.router.add_post("/api/spawn/{agent_id}/steer", api_spawn_steer)
    async with TestClient(TestServer(app)) as client:
        body = {"message": "do it", "mode": "follow_up"}
        assert (await client.post("/api/spawn/h1/steer", json=body)).status == 200
    assert chat_trusts(lent.slot, granted=True) is agent


@pytest.mark.asyncio
async def test_a_routine_on_normal_lends_nothing(world) -> None:
    job = _on_trust(world)
    job.approval_mode = ""
    fired = asyncio.create_task(_fire(world, job))
    slot = await _running(world)
    assert not chat_trusts(slot)
    await _over(world, slot, ("assistant", "Written."))
    assert await finished(fired, "the run") == (routine.DONE, "Written.")


def _card(world: SimpleNamespace, slot: _ChatSlot, whose: str) -> asyncio.Future[str]:
    card: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    if whose == "its own":
        slot._approval_futures["r1"] = card
    else:
        world.state.helpers_cards = {slot.key: [{"id": "a1"}]}
    world.looks.clear()
    return card


@pytest.mark.asyncio
@pytest.mark.parametrize("whose", ["its own", "a sub-agent's"])
async def test_a_step_nobody_allows_in_two_minutes_ends_the_run_there(
    world, monkeypatch, whose: str
) -> None:
    fired = asyncio.create_task(_fire(world))
    slot = await _running(world)
    card = _card(world, slot, whose)
    for _ in range(5):
        await asyncio.sleep(0)
    assert not fired.done() and world.hold.snapshot().state == "running"
    monkeypatch.setattr(routine, "CARD_SECS", 0.0)
    said = "Not done: nobody was there to allow one of its steps"
    assert await finished(fired, "the run") == (routine.FAILED, said)
    assert world.hold.snapshot().state == "stopped"
    # Closed by then, so a later Allow does nothing.
    if whose == "its own":
        assert card.result() == "rejected"
    else:
        assert world.state.answered == [("a1", False)]


@pytest.mark.asyncio
async def test_after_a_word_of_the_persons_it_does_not_say_that_nobody_was_there(
    world, monkeypatch
) -> None:
    monkeypatch.setattr(routine, "CARD_SECS", 0.0)
    fired = asyncio.create_task(_fire(world))
    slot = await _running(world)
    slot.messages.append({"role": "user", "content": "wait a moment", "meta": {"steer": True}})
    _card(world, slot, "its own")
    said = "Not done: one of its steps was not allowed in time"
    assert await finished(fired, "the run") == (routine.FAILED, said)


@pytest.mark.asyncio
async def test_a_connectors_form_is_no_step_to_allow(world, monkeypatch) -> None:
    monkeypatch.setattr(routine, "CARD_SECS", 0.0)
    fired = asyncio.create_task(_fire(world))
    slot = await _running(world)
    full_chat_waits.open_question(slot, _card(world, slot, "its own"))
    await async_wait_until(lambda: bool(world.looks), describe=lambda: "a look at the form")
    assert not fired.done() and world.hold.snapshot().state == "running"
    await _over(world, slot, ("assistant", "Written."))
    assert await finished(fired, "the run") == (routine.DONE, "Written.")


@pytest.mark.asyncio
async def test_a_shorter_wait_of_the_owners_ends_it_at_the_first_card_too(world) -> None:
    fired = asyncio.create_task(_fire(world))
    slot = await _running(world)
    card = _card(world, slot, "its own")
    await async_wait_until(lambda: bool(world.looks), describe=lambda: "a look at the card")
    card.cancel()
    assert (await finished(fired, "the run"))[0] == routine.FAILED


@pytest.mark.asyncio
@pytest.mark.parametrize("whose", ["its own", "a sub-agent's"])
async def test_no_card_ends_the_run_once_the_person_asked_for_something_there(
    world, monkeypatch, whose: str
) -> None:
    monkeypatch.setattr(routine, "CARD_SECS", 0.0)
    fired = asyncio.create_task(_fire(world))
    slot = await _running(world)
    # Its own turn is over, a sub-agent works on, and the person asks in the panel's field.
    world.hold.turn_left_helpers(world.hold.snapshot().run_id)
    run = world.hold.start_run(desk._session_key(slot))
    run_mode.taken_over(slot.key)
    _card(world, slot, whose)
    await async_wait_until(lambda: bool(world.looks), describe=lambda: "a look at the card")
    assert not fired.done() and world.hold.snapshot().state == "running"
    assert world.hold.snapshot().run_id == run.run_id
    await _over(world, slot, ("assistant", "Done."))
    assert (await finished(fired, "the run"))[0] == routine.DONE


@pytest.mark.asyncio
async def test_a_card_answered_in_time_changes_nothing(world, monkeypatch) -> None:
    clock = [0.0]
    monkeypatch.setattr(routine, "_now", lambda: clock[0])
    fired = asyncio.create_task(_fire(world))
    slot = await _running(world)
    for _ in range(3):
        card = _card(world, slot, "its own")
        await async_wait_until(lambda: bool(world.looks), describe=lambda: "a look at the card")
        clock[0] += routine.CARD_SECS - 1
        card.set_result("approved")
    await _over(world, slot, ("assistant", "Written."))
    assert await finished(fired, "the run") == (routine.DONE, "Written.")


def test_a_routines_turn_waits_at_its_card_and_another_chats_goes_on(world, monkeypatch) -> None:
    monkeypatch.setattr(deferred_approvals, "call_is_agents_own", lambda _event: True)
    monkeypatch.setattr(deferred_approvals, "opener_of", lambda _slot, _turn: "chat")
    goes_on = lambda: deferred_approvals.outlives_wait(world.chat, None, None)  # noqa: E731
    assert goes_on() is True
    with run_mode.lent_to_chat("desk", "job1", lambda: ""):
        assert goes_on() is False
        run_mode.taken_over("desk")
        assert goes_on() is True
    assert goes_on() is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("what", "why"),
    [
        ("preview", "Ask Kiro Crew is off"),
        ("computer use", "Computer Use is off"),
        ("locked", "the Mac was locked"),
        (
            "no panel",
            "open Ask Kiro Crew once and leave Kiro Crew running",
        ),
        ("a run", "your own request was still running"),
        ("a turn", "your own request was still running"),
        ("words on their way", "your own request was still running"),
        ("asks meanwhile", "your own request was still running"),
        ("chats", "too many chats are open. Close some for the next run"),
        ("unchecked", "Kiro Crew could not check that you asked for it"),
        ("missed", "Kiro Crew was not running at that time"),
    ],
)
async def test_it_does_not_start_and_says_why(world, monkeypatch, what: str, why: str) -> None:
    job = JOB
    if what == "preview":
        world.agent.read_facts = lambda: desk.Facts(computer_use_on=True)
    elif what == "computer use":
        world.agent.read_facts = lambda: desk.Facts(preview=True)
    elif what == "locked":
        monkeypatch.setattr(routine, "_screen_locked", lambda: True)
    elif what == "no panel":
        world.here = False
    elif what == "a run":
        world.hold.start_run("dashboard:desk")
    elif what == "a turn":
        world.chat._task = asyncio.get_running_loop().create_future()
    elif what == "words on their way":
        world.chat._desktop_ask = Ask(None, "desktop-1", (0, 0), asyncio.get_running_loop().time())
    elif what == "asks meanwhile":

        async def asks(_state: Any) -> bool:
            world.hold.start_run("dashboard:desk")
            return True

        monkeypatch.setattr(panel_routes, "panel_takes_run", asks)
    elif what == "chats":
        monkeypatch.setattr("kiro_crew.dashboard.state.MAX_LIVE_SLOTS", 1)
    elif what == "unchecked":
        monkeypatch.setattr("kiro_crew.cron_service.auto_vouch.auto_withheld", lambda: True)
    else:
        at = time.time() - routine.LATE_SECS - 1
        job = SimpleNamespace(**{**vars(JOB), "schedule": SimpleNamespace(at_ts=at)})
    assert await _fire(world, job) == (routine.SKIPPED, f"Not run: {why}")
    assert world.turns == []
    # A time that was missed, and a request that goes on, wait on nothing.
    assert world.asked == (
        [] if what in ("a run", "a turn", "words on their way", "missed") else [job]
    )


@pytest.mark.asyncio
async def test_a_gate_of_the_scheduler_that_holds_it_back_starts_nothing(world) -> None:
    world.holds_back = True
    assert await _fire(world) == (routine.GATED, "")
    assert world.turns == []


@pytest.mark.asyncio
async def test_a_name_with_a_credential_is_kept_redacted_and_never_told_the_agent(world) -> None:
    key = "xoxb-" + "123456789012-123456789012-" + "abcdefghijklmnopqrstuvwx"
    job = SimpleNamespace(**{**vars(JOB), "name": f"Report {key}"})
    fired = asyncio.create_task(_fire(world, job))
    slot = await _running(world)
    assert key not in slot.title and key not in world.turns[0][1]
    [(role, text, _cls, meta)] = world.notices
    assert role == "notice" and text == f"Routine: {meta['routine']}" and key not in text
    assert slot._created_by == "cron:job1"
    await _over(world, slot, ("assistant", "Written."))
    await finished(fired, "the run")


@pytest.mark.asyncio
async def test_a_stop_with_the_next_request_right_behind_it_is_still_a_stop(world) -> None:
    fired = asyncio.create_task(_fire(world))
    slot = await _running(world)
    world.agent.schedule_push = lambda _run=None: None
    world.hold.set_listener(world.agent.run_changed)
    # It had said something already, and its sub-agents went on.
    slot.append("assistant", "The first part is written.")
    run = world.hold.stop(ending=True)
    slot._task = None
    world.hold.stop_done(run.run_id)
    world.hold.start_run("dashboard:desk")
    assert await finished(fired, "the run") == (routine.STOPPED, "Stopped by you")


@pytest.mark.asyncio
@pytest.mark.parametrize("meanwhile", ["stop", "the last chat", "paused", "changed"])
async def test_what_comes_while_the_panel_is_asked_counts(world, monkeypatch, meanwhile) -> None:
    record = SimpleNamespace(**vars(JOB), works_in_apps=True, enabled=True, approval_mode="")
    world.state.crons = SimpleNamespace(get_job=lambda _id: record)

    async def asked(_state: Any) -> bool:
        if meanwhile == "stop":
            world.hold.stop("person")
        elif meanwhile == "paused":
            record.enabled = False
        elif meanwhile == "changed":
            record.works_in_apps = False
        else:
            monkeypatch.setattr("kiro_crew.dashboard.state.MAX_LIVE_SLOTS", 1)
        return True

    monkeypatch.setattr(panel_routes, "panel_takes_run", asked)
    changed = (routine.SKIPPED, "Not run: it was paused or changed right before")
    full = (routine.SKIPPED, "Not run: too many chats are open. Close some for the next run")
    said = {"stop": (routine.STOPPED, "Stopped by you"), "the last chat": full}
    assert await _fire(world) == said.get(meanwhile, changed)
    assert world.turns == []


@pytest.mark.asyncio
async def test_a_panel_that_does_not_answer_in_time_takes_no_run(monkeypatch) -> None:
    asked: list[Any] = []

    async def deliver(event: str, data: dict[str, Any]) -> int:
        asked.append((event, data["run"]))
        return 1

    monkeypatch.setattr(panel_routes, "OPEN_ANSWER_TIMEOUT_S", 0.01)  # flake-ok: no answer comes
    state = SimpleNamespace(deliver_ws_host_owners=deliver)
    assert await panel_routes.panel_takes_run(state) is False
    assert asked == [(panel_routes.OPEN_EVENT, True)]


@pytest.mark.asyncio
async def test_the_person_may_start_a_missed_one_by_hand(world) -> None:
    schedule = SimpleNamespace(at_ts=time.time() - routine.LATE_SECS - 1)
    job = SimpleNamespace(**{**vars(JOB), "schedule": schedule})
    fired = asyncio.create_task(_fire(world, job, manual=True))
    await _over(world, await _running(world), ("assistant", "Written."))
    assert (await finished(fired, "the run"))[0] == routine.DONE


@pytest.mark.asyncio
async def test_an_ask_whose_words_never_came_stops_no_routine(world) -> None:
    at = asyncio.get_running_loop().time() - routine._ASK_SECS - 1
    world.chat._desktop_ask = Ask(None, "desktop-1", (0, 0), at)
    fired = asyncio.create_task(_fire(world))
    await _over(world, await _running(world), ("assistant", "Written."))
    assert (await finished(fired, "the run"))[0] == routine.DONE


@pytest.mark.asyncio
async def test_the_persons_stop_is_neither_a_success_nor_a_failure(world) -> None:
    fired = asyncio.create_task(_fire(world))
    slot = await _running(world)
    run = world.hold.stop(ending=True)
    slot._task = None
    world.hold.stop_done(run.run_id)
    assert await finished(fired, "the run") == (routine.STOPPED, "Stopped by you")


@pytest.mark.asyncio
async def test_the_schedulers_deadline_stops_the_run(world, monkeypatch) -> None:
    stopped: list[Any] = []
    monkeypatch.setattr(desk, "begin_stop", lambda _agent, run: stopped.append(run))
    fired = asyncio.create_task(_fire(world))
    await _running(world)
    fired.cancel()
    with pytest.raises(asyncio.CancelledError):
        await finished(fired, "the run")
    assert [run.state for run in stopped] == ["stopped"]


@pytest.mark.asyncio
async def test_that_deadline_leaves_what_the_person_asked_for_there_alone(
    world, monkeypatch
) -> None:
    stopped: list[Any] = []
    monkeypatch.setattr(desk, "begin_stop", lambda _agent, run: stopped.append(run))
    fired = asyncio.create_task(_fire(world))
    slot = await _running(world)
    world.hold.turn_left_helpers(world.hold.snapshot().run_id)
    world.hold.start_run(desk._session_key(slot))
    run_mode.taken_over(slot.key)
    fired.cancel()
    with pytest.raises(asyncio.CancelledError):
        await finished(fired, "the run")
    assert stopped == [] and world.hold.snapshot().state == "running"


@pytest.mark.asyncio
async def test_a_stop_on_the_chat_page_is_no_success_whatever_it_said_before(world) -> None:
    fired = asyncio.create_task(_fire(world))
    slot = await _running(world)
    slot.append("assistant", "I open Notes now.")
    turn_stop._open_stop_event_card(slot, "stopping")
    await _over(world, slot)
    assert await finished(fired, "the run") == (routine.STOPPED, "Stopped by you")


# ── the scheduler's branch and the tool's route ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("how", "row"),
    [
        (routine.DONE, "success"),
        (routine.SKIPPED, "skipped"),
        (routine.STOPPED, "stopped"),
        (routine.FAILED, "failure"),
    ],
)
async def test_the_scheduler_counts_only_what_ran(
    tmp_path, monkeypatch, how: str, row: str
) -> None:
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.works_in_apps, job.consecutive_failures, job.last_status = True, 2, "error"
    gw._alert_cron_failure = AsyncMock(return_value=True)
    fire = AsyncMock(return_value=(how, "What to say."))
    monkeypatch.setattr(routine, "fire", fire)
    await _execute(gw, job, tmp_path)
    fire.assert_awaited_once_with(gw.dashboard_state, job, manual=False, gates=ANY)
    gw.sessions.get_or_create.assert_not_awaited()
    ran = how in (routine.DONE, routine.FAILED)
    assert job.run_skipped is not ran
    _, status, _ = close_run(job, started_at=1.0, generation=1, being_cancelled=False)
    assert status == row
    assert job.last_status == ("ok" if how == routine.DONE else "error")
    if how == routine.DONE:
        assert job.consecutive_failures == 0
    elif not ran:
        assert job.consecutive_failures == 2 and job.last_result == "What to say."
    else:
        assert job.consecutive_failures == 3 and job.last_error == "What to say."
        gw._alert_cron_failure.assert_awaited_once_with(job, "What to say.")


@pytest.mark.asyncio
@pytest.mark.parametrize("asks", ["the person", "another chat"])
async def test_the_route_makes_one_for_the_person_only(tmp_path, monkeypatch, asks: str) -> None:
    async def store(_request: Any, _state: Any, _operation: str) -> Any:
        return "", None

    monkeypatch.setattr(cron, "resolve_lesson_memory_store", store)
    key = "dashboard:desk" if asks == "the person" else "dashboard:chat-1"
    monkeypatch.setattr(member_memory_auth, "memory_request_identity", lambda _r: (key, True))
    state = _make_state(tmp_path / "log")
    state.crons = CronService(base_dir=config_dir())
    persons = {"dashboard:desk"}
    monkeypatch.setattr(routine, "_persons_request", lambda _state, session: session in persons)

    @web.middleware
    async def internal(request: web.Request, handler: Any) -> Any:
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[internal])
    app["state"] = state
    app.router.add_post("/api/crons/tools", cron.api_cron_tools)
    async with TestClient(TestServer(app)) as client:
        made = await client.post(
            "/api/crons/tools",
            json={"name": "cron_add", "arguments": {**ARGS, "hide_in_chat": False}},
            headers={"X-Session-Key": key},
        )
        said = (await made.json())["result"]
    jobs = CronService(base_dir=config_dir()).list_jobs()
    if asks == "the person":
        assert said.startswith("Added job") and said.endswith(routine.MADE)
        assert [(job.works_in_apps, job.strict_schedule) for job in jobs] == [(True, True)]
        for words in (
            "removed on the Schedule page",
            "Somebody must be there",
            "Approval is set to Trust",
        ):
            assert words in said
        # Facts alone: an order to say them brought answers in another language.
        assert "Say " not in routine.MADE and "language" not in routine.MADE
    else:
        assert said == routine.NOT_FROM_HERE and jobs == []
