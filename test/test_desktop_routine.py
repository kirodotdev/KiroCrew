"""A scheduled job that works in apps: who may make one, and how a run of it goes.

The cron tool and the turn are stand-ins; the hold runs on fakes; the chats are real
slots.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from cron_gateway_integration_helpers import _make_gw_for_llm, _make_llm_job
from test_crew_api_schedule_cron_branch import _execute

from kiro_crew import member_memory_auth, platform_compat
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent.hold import Hold
from kiro_crew.config.loader import config_dir
from kiro_crew.cron import CronJob, CronSchedule, CronService
from kiro_crew.cron_service import run_mode
from kiro_crew.cron_service.claims import _RunClaim
from kiro_crew.cron_service.execution import close_run
from kiro_crew.dashboard import chat_runner, chat_trust_restart, deferred_approvals
from kiro_crew.dashboard import desktop_routine as routine
from kiro_crew.dashboard import full_chat_waits, mate_welcome
from kiro_crew.dashboard.answering_mode import chat_trusts
from kiro_crew.dashboard.chat_api import turn_stop
from kiro_crew.dashboard.chat_delivery import steer_into_running_turn
from kiro_crew.dashboard.chat_turn import turn_ending
from kiro_crew.dashboard.chat_utils_injected_rows import SUBAGENT_COMPLETION_KIND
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

JOB = CronJob(
    id="job1",
    name="Weekday summary",
    message="Write my summary in Notes.",
    schedule=CronSchedule(kind="every", every_secs=86400),
    works_in_apps=True,
)


def _job(**changes: Any) -> CronJob:
    """*JOB*, or another edition of it, as an object of its own."""
    return replace(JOB, **changes)


def _stored(world: SimpleNamespace, record: Any) -> Any:
    """The scheduler holds *record* as the job."""
    world.state.crons = SimpleNamespace(
        get_job=lambda _id: record,
        raise_if_store_unreadable=lambda: None,
        list_jobs_async=AsyncMock(return_value=[]),
        **{"get_job_async": AsyncMock(return_value=record), "file_later_end": AsyncMock()},
    )
    return record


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
    monkeypatch.setattr(routine, "_WAIT_LOOK_SECS", 0.0)
    monkeypatch.setattr(routine, "PANEL_SECS", 0.0)
    state = _State()
    agent = desk.DesktopAgent(state, is_macos=lambda: True, hold=hold)
    agent.read_facts = lambda: desk.Facts(computer_use_on=True, preview=True)
    state._desktop_agent = agent  # type: ignore[attr-defined]
    chat = state.get_or_create_slot("desk", origin=SlotOrigin.DESKTOP_AGENT)
    made = SimpleNamespace(state=state, agent=agent, hold=hold, chat=chat, turns=[], here=True)
    made.asked, made.holds_back, made.notices, made.own_store = [], False, [], None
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

    def notice(_state: Any, slot: Any, *row: str, meta: dict[str, Any]) -> dict[str, Any]:
        made.notices.append((*row, meta))
        slot.messages.append({"role": row[0], "content": row[1]})
        return slot.messages[-1]

    monkeypatch.setattr("kiro_crew.dashboard.state.append_and_surface", notice)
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
def test_words_or_a_time_that_a_tool_changed_are_not_what_the_person_asked_the_panel(
    tmp_path, edit: dict[str, Any], stays: bool
) -> None:
    crons = CronService(tmp_path)
    kwargs = {"cron_expr": "0 9 * * 1-5", "strict_schedule": True}
    job = crons.add_job("r", "Write my summary in Notes.", works_in_apps=True, **kwargs)
    crons.update_job(job.id, **edit)
    after = CronService(tmp_path).get_job(job.id)
    assert after.works_in_apps is stays and after.enabled is stays
    assert after.user_paused is not stays
    assert (after.last_error, after.routine_ended) == (None, not stays)
    assert after.approval_mode == ("auto" if edit == {"approval_mode": "auto"} else "")
    # Resumed, it is an ordinary job.
    crons.enable_job(job.id, True)
    resumed = CronService(tmp_path).get_job(job.id)
    assert resumed.enabled is True and resumed.works_in_apps is stays


@pytest.mark.parametrize(
    ("edit", "stays"),
    [
        ({"message": "Empty the Trash."}, True),
        ({"cron_expr": "*/20 * * * *"}, True),
        ({"every_secs": 3600, "timezone": "Asia/Tokyo"}, True),
        ({"skip_dates": ["2031-01-01"], "timeout_secs": 60}, True),
        ({"strict_schedule": False, "wait_for_host_sign_in": False}, True),
        # Who acts, where it runs and what it reaches are not the owner's words or time.
        ({"message": "Send it.", "channel": "C0123456789"}, False),
        ({"agent_id": "someone"}, False),
        ({"model": "other"}, False),
    ],
)
def test_the_owners_own_edit_leaves_it_their_routine_with_its_trust(
    tmp_path, edit: dict[str, Any], stays: bool
) -> None:
    crons = CronService(tmp_path)
    job = crons.add_job("r", "Write it.", works_in_apps=True, cron_expr="0 9 * * 1-5")
    crons.update_job(job.id, approval_mode="trust")
    crons.update_job(job.id, by_owner=True, **edit)
    after = CronService(tmp_path).get_job(job.id)
    assert (after.works_in_apps, after.enabled, after.routine_ended) == (stays, stays, not stays)
    assert after.approval_mode == ("auto" if stays else "")
    assert after.message == edit.get("message", "Write it.")
    if stays:  # and what a tool does to it next still ends it
        crons.update_job(job.id, message="Something else.")
        assert CronService(tmp_path).get_job(job.id).works_in_apps is False


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["the owner", "a teammate", "an app", "a pane of another machine"])
async def test_only_the_owners_own_hand_on_the_schedule_page_counts(
    tmp_path, monkeypatch, who: str
) -> None:
    from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER

    monkeypatch.setattr(cron, "require_owner_dashboard_request", AsyncMock(return_value=None))
    state = _make_state(tmp_path / "log")
    state.crons, state.owner_id = CronService(base_dir=config_dir()), "me"
    job = state.crons.add_job("r", "Write it.", works_in_apps=True, cron_expr="0 9 * * *")
    if who == "an app":
        monkeypatch.setattr(cron, "_refuse_foreign_app_job", AsyncMock(return_value=None))

    @web.middleware
    async def caller(request: web.Request, handler: Any) -> Any:
        request["user"] = "them" if who == "a teammate" else "me"
        request["app"] = "notes" if who == "an app" else ""
        return await handler(request)

    app = web.Application(middlewares=[caller])
    app["state"] = state
    app.router.add_patch("/api/crons/{job_id}", cron.api_cron_update)
    headers = {PANE_RELAY_MARKER: "1"} if who.startswith("a pane") else {}
    async with TestClient(TestServer(app)) as client:
        done = await client.patch(
            f"/api/crons/{job.id}", json={"message": "Tidy it."}, headers=headers
        )
        assert done.status == 200
    after = CronService(base_dir=config_dir()).get_job(job.id)
    assert after.message == "Tidy it." and after.works_in_apps is (who == "the owner")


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


def test_one_may_run_more_than_once_a_day(tool, tmp_path) -> None:
    assert tool({**ARGS, "cron_expr": "0 * * * *"}, checked=True).startswith("Added job")
    [job] = CronService(tmp_path).list_jobs()
    assert job.works_in_apps is True and job.schedule.cron_expr == "0 * * * *"


async def _fire(
    world: SimpleNamespace,
    job: Any = None,
    *,
    manual: bool = False,
    since: "float | None" = None,
    was_on: bool = True,
    begins: Any = None,
) -> tuple[str, str]:
    """A run as the scheduler has it: the wait, the routine, and the wait again."""
    job = job or _job()
    if getattr(world.state, "crons", None) is None or world.state.crons is world.own_store:
        _stored(world, job)  # what no case says of its own
        world.own_store = world.state.crons
    trigger = "manual" if manual else "scheduled"
    claim = _RunClaim(trigger, routine.time.time(), due_at=since, was_on=was_on)
    claim.begins = AsyncMock(side_effect=begins)
    world.claim = claim
    while True:
        claim.waits_again = False
        await routine.wait_to_start(world.state, job, claim)
        ended = await routine.fire(world.state, job, gates=(world.gate,), claim=claim)
        if not claim.waits_again:
            return ended


async def _over(world: SimpleNamespace, slot: _ChatSlot, *rows: tuple[str, str]) -> None:
    for role, content in rows:
        slot.messages.append({"role": role, "content": content})
    slot._task = None
    world.hold.turn_ended(desk._session_key(slot))


@pytest.mark.asyncio
async def test_each_run_is_a_run_in_the_routines_own_chat_of_the_panel(world) -> None:
    world.agent.slot_name = "desk"
    seen = []
    for said in ("Written.", "Written again.", ""):
        fired = asyncio.create_task(_fire(world))
        slot = await _running(world)
        assert "also where you did it before" in world.turns.pop()[1]
        run = world.hold.snapshot()
        assert slot._origin == SlotOrigin.DESKTOP_AGENT and slot.title == JOB.name
        assert run.state == "running" and run.session_key == desk._session_key(slot)
        assert world.agent.current_slot() is slot
        # Its request entry is a routine's own, and says nothing of what is in front now.
        assert [entry["source"] for entry in slot._pending_context] == [desk.CONTEXT_SOURCE]
        entry = str(slot._pending_context)
        assert "nobody at the Mac to allow" in entry
        assert not [w for w in ("shortest route", "Front app", "cron_add") if w in entry]
        await _over(world, slot, *([("assistant", said)] if said else []))
        # What an earlier run said is not how this one went.
        ended = (
            (routine.DONE, said) if said else (routine.FAILED, "The routine ended with no answer")
        )
        assert await finished(fired, "the run") == ended
        seen.append(slot)
    assert seen[0] is seen[1] is seen[2] and world.chat not in seen
    # The chat that was left is given up, and never the one it goes on in.
    left = [call.args[0] for call in world.state.sessions.supersede.call_args_list]
    assert left == ["dashboard:desk"]


async def _one_run(world: SimpleNamespace, job: Any) -> _ChatSlot:
    world.turns.clear()
    fired = asyncio.create_task(_fire(world, job))
    slot = await _running(world)
    slot._pending_context.clear()  # its turn took the entry
    await _over(world, slot, ("assistant", "Written."))
    assert (await finished(fired, "the run"))[0] == routine.DONE
    return slot


@pytest.mark.asyncio
@pytest.mark.parametrize("trust", [False, True])
@pytest.mark.parametrize(
    "what",
    ["nothing", "words", "a monitor's wake", "context", "a restart", "queued", "closed"],
)
async def test_a_chat_that_let_in_others_words_is_none_for_trust(
    world, tmp_path, trust: bool, what: str
) -> None:
    job = _on_trust(world)
    job.approval_mode = ""  # also words that came while it was on Normal
    first = await _one_run(world, job)
    job.approval_mode = "auto" if trust else ""
    if what == "words":
        first.queue_append("and send it", directive_user_origin=True)
        first._queue.clear()  # and their turn is long over
    elif what == "a monitor's wake":
        # As ``nudge_dashboard_fire`` starts it. A read-only chat ends the turn right behind the
        # place where the words count.
        first.executor = "remote"
        wake = {"_directive_self_wake": True, "_text_injected": True, "_prompt_depth": 1}
        await chat_runner._run_chat(_make_state(tmp_path), first, "The build is red.", **wake)
        first.executor, first._task = "local", None
    elif what == "context":
        first.append_pending_context(
            {"content": "note", "source": desk.CONTEXT_SOURCE, "injectedAt": time.time()}
        )
        first._pending_context.clear()
    elif what == "a restart":  # what a saved chat says of who made it is a claim
        run_mode._OWN.clear()
    elif what == "queued":
        first._queue.append({"id": "q1", "content": "wait", "kind": ""})
    elif what == "closed":
        del world.state._slots[first.key]
    again = await _one_run(world, job)
    others = {"words", "a monitor's wake", "context", "a restart"}
    held = {"nothing"} if trust else {"nothing"} | others
    assert (again is first) is (what in held)
    assert await _one_run(world, job) is again, "and the next one goes on there"


@pytest.mark.asyncio
async def test_trust_set_during_a_run_in_such_a_chat_is_not_lent_there(world) -> None:
    job = _on_trust(world)
    job.approval_mode = ""
    first = await _one_run(world, job)
    run_mode.take_back(first.key)
    world.turns.clear()
    fired = asyncio.create_task(_fire(world, job))
    assert await _running(world) is first
    job.approval_mode = "auto"
    assert not chat_trusts(first, granted=True)
    await _over(world, first, ("assistant", "Written."))
    await finished(fired, "the run")


@pytest.mark.asyncio
async def test_a_stop_costs_a_routine_its_run_and_not_its_chat(world) -> None:
    job = _on_trust(world)
    first = await _one_run(world, job)
    world.agent.schedule_push = lambda _run=None: None
    world.hold.set_listener(world.agent.run_changed)
    world.hold.start_run(desk._session_key(first))
    world.hold.stop("person")
    world.hold.set_listener(None)
    assert run_mode.is_own(first.key)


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
    return _stored(world, _job(approval_mode="auto"))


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
@pytest.mark.parametrize("depth", [0, 1])
async def test_a_new_turn_that_is_not_the_routines_own_ends_it(
    lent, actor: str, keeps: bool, depth: int
) -> None:
    # The panel, the chat page, regenerate, a queued message: each is a turn of this chat. A
    # read-only chat refuses it after this point, so no backend is needed.
    lent.slot.executor = "remote"
    words = lent.state, lent.slot, "and one more thing"
    await chat_runner._run_chat(*words, _turn_actor=actor, _prompt_depth=depth)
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
async def test_a_card_has_no_time_of_the_routines_own(world, monkeypatch, whose: str) -> None:
    fired = asyncio.create_task(_fire(world))
    slot = await _running(world)
    card = _card(world, slot, whose)
    for _ in range(5):
        await asyncio.sleep(0)
    assert not fired.done() and world.hold.snapshot().state == "running" and not card.done()
    await _over(world, slot, ("assistant", "Written."))
    assert await finished(fired, "the run") == (routine.DONE, "Written.")


def _went_on_without_it(world: SimpleNamespace, slot: _ChatSlot) -> SimpleNamespace:
    """The turn waited as long as any chat's does and ended with the card still open."""
    row = slot.append("permission", "", '{"request_id": "r1"}')
    card = SimpleNamespace(request_id="r1", future=_card(world, slot, "its own"), row=row)
    slot._deferred_approvals["r1"] = card
    slot._task = None
    world.hold.turn_left_helpers(world.hold.snapshot().run_id)
    return card


@pytest.mark.asyncio
async def test_a_card_nobody_answered_stays_open_with_its_run(world) -> None:
    fired = asyncio.create_task(_fire(world))
    slot = await _running(world)
    card = _went_on_without_it(world, slot)
    how, said = await finished(fired, "the run")
    assert how == routine.FAILED and said == routine.CARD_WAITS
    # The person's yes still finds its card and a run to act in.
    assert not card.future.done() and world.hold.snapshot().turn_open


MAIL = {"id": "job2", "name": "Mail", "message": "Read my mail."}


async def _at_its_card(world: SimpleNamespace, job: Any = None) -> tuple[_ChatSlot, Any]:
    """A run of *job* whose turn went on without the answer to a command's card, and is over for
    the scheduler: its chat, and the card."""
    world.turns.clear()
    fired = asyncio.create_task(_fire(world, job))
    slot = await _running(world)
    card = _went_on_without_it(world, slot)
    assert await finished(fired, "the run") == (routine.FAILED, routine.CARD_WAITS)
    world.turns.clear()
    return slot, card


def _answered(slot: _ChatSlot, card: Any) -> None:
    """The person answered *card*, and the agent was told."""
    card.future.set_result("approved")
    slot._deferred_approvals.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["over", "a stop"])
async def test_an_open_card_of_one_routine_holds_back_no_other(world, ends: str) -> None:
    first, card = await _at_its_card(world)
    fired = asyncio.create_task(_fire(world, _job(**MAIL)))
    second = await _running(world)
    # It has the run and the panel. The card of the first stays, and may still be allowed.
    assert second is not first and world.agent.current_slot() is second
    assert world.hold.snapshot().session_key == desk._session_key(second)
    assert not card.future.done() and world.hold.is_aside(desk._session_key(first))
    if ends == "over":
        await _over(world, second, ("assistant", "Read."))
        assert await finished(fired, "the run") == (routine.DONE, "Read.")
    else:
        run = world.hold.stop(ending=True)
        second._task = None
        world.hold.stop_done(run.run_id)
        assert await finished(fired, "the run") == (routine.STOPPED, "Stopped by you")
    # The panel shows the card again. After a Stop it would show it as answered.
    assert world.agent.current_slot() is (first if ends == "over" else second)
    # The turn that hears the person's yes hours later has a run to act in.
    _answered(first, card)
    await world.agent.goes_on(first)
    run = world.hold.snapshot()
    assert (run.state, run.session_key) == ("running", desk._session_key(first))
    assert world.agent.current_slot() is first and world.hold.aside() == ()


@pytest.mark.asyncio
async def test_the_panel_stays_where_the_person_went_after_such_a_run(world) -> None:
    await _at_its_card(world)
    fired = asyncio.create_task(_fire(world, _job(**MAIL)))
    second = await _running(world)
    world.agent.slot_name = "desk"
    await _over(world, second, ("assistant", "Read."))
    await finished(fired, "the run")
    assert world.agent.current_slot() is world.chat


@pytest.mark.asyncio
async def test_a_card_answered_while_another_routine_works_takes_the_screen_from_nobody(
    world,
) -> None:
    first, card = await _at_its_card(world)
    fired = asyncio.create_task(_fire(world, _job(**MAIL)))
    second = await _running(world)
    going = world.hold.snapshot()
    _answered(first, card)
    await world.agent.goes_on(first)
    assert world.hold.snapshot() == going and world.agent.current_slot() is second
    assert world.hold.is_aside(desk._session_key(first)), "its command may still run"
    # At a card of its own the second one works no more: the first goes on.
    other = _went_on_without_it(world, second)
    assert await finished(fired, "the run") == (routine.FAILED, routine.CARD_WAITS)
    await world.agent.goes_on(first)
    assert world.hold.snapshot().session_key == desk._session_key(first)
    assert world.hold.is_aside(desk._session_key(second)) and not other.future.done()


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["at its card", "right before the next one starts"])
async def test_a_paused_run_at_its_card_holds_the_next_one_and_stays_paused(
    world, looks: _Looks, when: str
) -> None:
    """Only Resume ends a pause: no routine clicks, and the answer lets the first click no more."""
    first, card = await _at_its_card(world)
    at_card = when == "at its card"
    if at_card:
        world.hold.pause()
    begins = None if at_card else world.hold.pause
    fired = asyncio.create_task(_fire(world, _job(**MAIL), begins=begins))
    await looks.more()
    paused = world.hold.snapshot()
    assert paused.state == "paused" and not fired.done() and world.turns == []
    _answered(first, card)
    await world.agent.goes_on(first)
    await looks.more()
    assert not fired.done() and world.turns == [] and world.hold.snapshot() == paused
    click = "computer_click", desk._session_key(first)
    assert world.hold.refusal_for(*click) == hold_mod.REFUSAL_PAUSED
    world.hold.resume()
    assert world.hold.refusal_for(*click) is None
    await _over(world, first, ("assistant", "Written."))
    second = await _running(world)
    assert second is not first
    await _over(world, second, ("assistant", "Read."))
    assert await finished(fired, "the run") == (routine.DONE, "Read.")


@pytest.mark.asyncio
async def test_a_pause_of_the_other_run_stays_on_when_the_first_goes_on(world) -> None:
    first, card = await _at_its_card(world)
    fired = asyncio.create_task(_fire(world, _job(**MAIL)))
    second = await _running(world)
    world.hold.pause()
    _answered(first, card)
    await world.agent.goes_on(first)
    assert world.hold.snapshot().session_key == desk._session_key(second)
    await _over(world, second, ("assistant", "You paused it."))
    assert await finished(fired, "the run") == (routine.DONE, "You paused it.")
    await world.agent.goes_on(first)
    run = world.hold.snapshot()
    assert (run.state, run.session_key) == ("paused", desk._session_key(first))
    assert world.hold.resume().state == "running"


@pytest.mark.asyncio
async def test_one_that_another_went_before_at_once_was_not_stopped(world) -> None:
    fired = asyncio.create_task(_fire(world))
    _went_on_without_it(world, await _running(world))
    # Before the run itself has looked at its card.
    world.hold.start_run("dashboard:desk", past=world.hold.snapshot().run_id)
    assert await finished(fired, "the run") == (routine.FAILED, routine.CARD_WAITS)


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["answered", "too late"])
@pytest.mark.parametrize("past", [False, True])
async def test_the_same_routine_waits_for_its_own_card(
    world, monkeypatch, looks: _Looks, ends: str, past: bool
) -> None:
    """Else one that runs every hour asks the same each time, in one more chat."""
    first, card = await _at_its_card(world)
    if past:
        fired = asyncio.create_task(_fire(world, _job(**MAIL)))
        await _over(world, await _running(world), ("assistant", "Read."))
        await finished(fired, "the run")
        world.turns.clear()
    clock = [time.time()]
    monkeypatch.setattr(routine, "time", SimpleNamespace(time=lambda: clock[0]))
    fired = asyncio.create_task(_fire(world))
    await looks.more()
    assert not fired.done() and world.turns == []
    if ends == "too late":
        clock[0] += routine.WAIT_SECS
        why = "Not run: an earlier run was still waiting for your OK" + _LONG
        assert await finished(fired, "the run") == (routine.SKIPPED, why)
        assert world.turns == [] and not card.future.done()
        return
    _answered(first, card)
    world.hold.turn_ended(desk._session_key(first))
    assert await _running(world) is first
    await _over(world, first, ("assistant", "Written."))
    assert await finished(fired, "the run") == (routine.DONE, "Written.")


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["works", "is being stopped", "a helper works"])
async def test_a_routine_waits_for_another_that_goes_on_and_says_so(
    world, monkeypatch, looks: _Looks, what: str
) -> None:
    from kiro_crew.subagent_manager import spawn_tree

    first = asyncio.create_task(_fire(world))
    slot = await _running(world)
    if what != "works":
        _went_on_without_it(world, slot)
    if what == "is being stopped":
        world.hold.stop(ending=True)
    elif what == "a helper works":
        world.state.subagents = object()
        monkeypatch.setattr(spawn_tree, "tree_at_work", AsyncMock(return_value={"a helper"}))
    world.turns.clear()
    clock = [time.time()]
    monkeypatch.setattr(routine, "time", SimpleNamespace(time=lambda: clock[0]))
    second = asyncio.create_task(_fire(world, _job(**MAIL)))
    await looks.more()
    assert not second.done() and world.turns == []
    clock[0] += routine.WAIT_SECS
    why = "Not run: another routine was still running" + _LONG
    assert await finished(second, "the run") == (routine.SKIPPED, why)
    if what == "is being stopped":
        world.hold.stop_done(world.hold.snapshot().run_id)
        assert await finished(first, "the run") == (routine.STOPPED, "Stopped by you")
    world.hold.reset()
    slot._task = None
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)


@pytest.mark.asyncio
async def test_it_does_not_leave_while_a_helper_works_beside_the_card(world, monkeypatch) -> None:
    from kiro_crew.subagent_manager import spawn_tree

    at_work: list[set[str]] = [{"a helper"}]
    world.state.subagents = object()
    monkeypatch.setattr(spawn_tree, "tree_at_work", AsyncMock(side_effect=lambda *_: at_work[0]))
    fired = asyncio.create_task(_fire(world))
    _went_on_without_it(world, await _running(world))
    await async_wait_until(
        lambda: spawn_tree.tree_at_work.await_count > 2, describe=lambda: "looks at the helper"
    )
    assert not fired.done()
    at_work[0] = set()
    assert await finished(fired, "the run") == (routine.FAILED, routine.CARD_WAITS)


@pytest.mark.asyncio
async def test_a_yes_during_the_look_at_the_helpers_is_no_card_that_waits(
    world, monkeypatch
) -> None:
    from kiro_crew.dashboard import desktop_run_end
    from kiro_crew.subagent_manager import spawn_tree

    world.hold.start_run("dashboard:desk")
    card = _went_on_without_it(world, world.chat)

    async def at_work(*_: Any) -> set[str]:
        card.future.set_result("approved")
        return set()

    world.state.subagents = object()
    monkeypatch.setattr(spawn_tree, "tree_at_work", at_work)
    waits = desktop_run_end.only_a_card_waits(world.state, world.chat, "dashboard:desk")
    assert await waits is False


@pytest.mark.asyncio
async def test_a_card_is_not_all_that_waits_while_a_helpers_report_is_summed_up(world) -> None:
    from kiro_crew.dashboard import desktop_run_end

    world.hold.start_run("dashboard:desk")
    _went_on_without_it(world, world.chat)
    world.chat._synthesis_inflight = True
    ask = world.state, world.chat, "dashboard:desk"
    assert await desktop_run_end.only_a_card_waits(*ask) is False
    world.chat._synthesis_inflight = False
    for owed in ("a summary", "a report"):
        world.chat._pending_synthesis = owed == "a summary"
        world.chat._queue[:] = [{"kind": SUBAGENT_COMPLETION_KIND}] if owed == "a report" else []
        assert await desktop_run_end.only_a_card_waits(*ask) is False, owed
    world.chat._queue.clear()
    assert await desktop_run_end.only_a_card_waits(*ask) is True


@pytest.mark.asyncio
async def test_a_connectors_form_is_no_step_to_allow(world) -> None:
    fired = asyncio.create_task(_fire(world))
    slot = await _running(world)
    form = _card(world, slot, "its own")
    full_chat_waits.open_question(slot, form)
    await asyncio.sleep(0)
    form.cancel()
    await asyncio.sleep(0)
    assert not fired.done() and world.hold.snapshot().state == "running"
    await _over(world, slot, ("assistant", "Written."))
    assert await finished(fired, "the run") == (routine.DONE, "Written.")


@pytest.mark.asyncio
@pytest.mark.parametrize("theirs", [False, True])
async def test_a_card_that_ran_out_ends_the_run_at_the_first_one_unless_it_is_the_persons(
    world, monkeypatch, theirs: bool
) -> None:
    looked: list[Any] = []
    cards = routine._open_cards
    monkeypatch.setattr(
        routine, "_open_cards", lambda slot: looked.append(cards(slot)) or looked[-1]
    )
    fired = asyncio.create_task(_fire(world))
    slot = await _running(world)
    card = _card(world, slot, "its own")
    if theirs:  # someone asked for something else there
        run_mode.taken_over(slot.key)
    await async_wait_until(lambda: [card] in looked, describe=lambda: "a look at the card")
    card.cancel()  # a click's, which cannot outlive the wait
    if not theirs:
        assert await finished(fired, "the run") == (routine.FAILED, routine._NOBODY)
        assert world.hold.snapshot().state == "stopped"
        # The chat says it too, and the panel shows a run that is not done.
        assert (world.notices[-1][:2], world.notices[-1][3]["ending"]) == (
            ("assistant", routine._NOBODY),
            "not-done",
        )
        return
    for _ in range(5):
        await asyncio.sleep(0)
    assert not fired.done() and world.hold.snapshot().state == "running"
    await _over(world, slot, ("assistant", "Done."))
    assert (await finished(fired, "the run"))[0] == routine.DONE


def test_a_routines_card_outlives_its_turn_as_another_chats_does(world, monkeypatch) -> None:
    monkeypatch.setattr(deferred_approvals, "call_is_agents_own", lambda _event: True)
    monkeypatch.setattr(deferred_approvals, "opener_of", lambda _slot, _turn: "chat")
    with run_mode.lent_to_chat("desk", "job1", lambda: ""):
        assert deferred_approvals.outlives_wait(world.chat, None, None) is True


_LONG = " for longer than a routine waits"


class _Looks:
    """Counts the routine's looks at what keeps it, so that a test acts after one."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.taken, look = 0, routine._look

        async def counted(*of: Any, **kept: Any) -> Any:
            answer = await look(*of, **kept)
            self.taken += 1
            return answer

        monkeypatch.setattr(routine, "_look", counted)

    async def more(self) -> None:
        """Two whole looks from now."""
        upto = self.taken + 3
        await async_wait_until(lambda: self.taken >= upto, describe=lambda: f"look {upto}")


@pytest.fixture
def looks(monkeypatch: pytest.MonkeyPatch) -> _Looks:
    return _Looks(monkeypatch)


def _person_stops(world: SimpleNamespace) -> None:
    """What the panel's Stop says to a routine that waits."""
    world.agent.stopped_at = platform_compat.awake_now()


async def _kept_by(world: SimpleNamespace, monkeypatch: Any, what: str) -> Any:
    """What keeps a routine from starting now, and how to end it."""
    if what == "locked":
        locked = [True]
        monkeypatch.setattr(routine, "_screen_locked", lambda: locked[0])
        return lambda: locked.__setitem__(0, False)
    if what == "a run":
        world.hold.start_run("dashboard:desk")
        return lambda: world.hold.turn_ended("dashboard:desk")
    if what == "a turn":
        world.chat._task = asyncio.get_running_loop().create_future()
    else:
        world.chat._desktop_ask = Ask(None, "desktop-1", (0, 0), asyncio.get_running_loop().time())

    def ends() -> None:
        world.chat._task = world.chat._desktop_ask = None

    return ends


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["locked", "a run", "a turn", "words on their way"])
@pytest.mark.parametrize("ends", ["in time", "too late", "behind a stop"])
async def test_it_waits_for_what_ends_by_itself_and_then_runs_once(
    world, monkeypatch, looks: _Looks, what: str, ends: str
) -> None:
    release = await _kept_by(world, monkeypatch, what)
    clock = [time.time()]
    monkeypatch.setattr(routine, "time", SimpleNamespace(time=lambda: clock[0]))
    fired = asyncio.create_task(_fire(world))
    await looks.more()
    assert not fired.done() and world.turns == []
    assert (await world.agent.payload())["routine_due"] is True, "the app has the page ready"
    clock[0] += routine.WAIT_SECS - 60
    await looks.more()
    assert not fired.done()
    if ends == "behind a stop":
        # The Stop was of what goes on. The routine is no part of it, and does not start at once.
        _person_stops(world)
        release()
        await looks.more()
        assert not fired.done() and world.turns == []
        monkeypatch.setattr(routine, "STOP_QUIET_SECS", 0.0)
    if ends == "too late":
        clock[0] += 120
        why = "the Mac was locked" if what == "locked" else "your own request was still running"
        assert await finished(fired, "the run") == (routine.SKIPPED, f"Not run: {why}{_LONG}")
        assert world.turns == [] and world.asked == []
        assert world.agent.routines == 0
        return
    release()
    await _over(world, await _running(world), ("assistant", "Written."))
    assert await finished(fired, "the run") == (routine.DONE, "Written.")
    assert len(world.turns) == 1
    # A look that was under way as the person pressed Stop can have let it through to the gates.
    assert len(world.asked) == 1 or ends == "behind a stop"


@pytest.mark.asyncio
async def test_a_wait_that_was_over_while_the_mac_slept_starts_nothing(
    world, monkeypatch, looks: _Looks
) -> None:
    release = await _kept_by(world, monkeypatch, "locked")
    clock = [time.time()]
    monkeypatch.setattr(routine, "time", SimpleNamespace(time=lambda: clock[0]))
    fired = asyncio.create_task(_fire(world))
    await looks.more()
    # Asleep past the end of its time, and unlocked at once: the next look finds both.
    clock[0] += routine.WAIT_SECS + 60
    release()
    said = f"Not run: the Mac was locked{_LONG}"
    assert await finished(fired, "the run") == (routine.SKIPPED, said)


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["free", "forbidden"])
async def test_a_request_that_comes_while_the_panel_is_asked_goes_first(
    world, monkeypatch, looks: _Looks, then: str
) -> None:
    asked = []

    async def asks(_state: Any) -> bool:
        asked.append(1)
        if len(asked) == 1:
            world.hold.start_run("dashboard:desk")
        return True

    monkeypatch.setattr(panel_routes, "panel_takes_run", asks)
    fired = asyncio.create_task(_fire(world))
    await async_wait_until(lambda: bool(asked), describe=lambda: "the panel is asked")
    await looks.more()
    assert not fired.done() and world.turns == []
    # What the scheduler allowed is asked again: the wait can have been long.
    world.holds_back = then == "forbidden"
    world.hold.turn_ended("dashboard:desk")
    if then == "forbidden":
        assert await finished(fired, "the run") == (routine.GATED, "") and world.turns == []
        return
    await _over(world, await _running(world), ("assistant", "Written."))
    assert (await finished(fired, "the run"))[0] == routine.DONE
    assert len(asked) == len(world.asked) == 2


@pytest.mark.asyncio
async def test_a_schedule_that_cannot_be_read_starts_nothing_until_it_can(
    world, looks: _Looks
) -> None:
    _stored(world, _job())  # as it was read last

    def unreadable() -> None:
        raise OSError("not read")

    world.state.crons.raise_if_store_unreadable = unreadable
    fired = asyncio.create_task(_fire(world))
    await looks.more()
    assert not fired.done() and world.turns == []
    world.state.crons.raise_if_store_unreadable = lambda: None
    await _over(world, await _running(world), ("assistant", "Written."))
    assert (await finished(fired, "the run"))[0] == routine.DONE


@pytest.mark.asyncio
@pytest.mark.parametrize("was_on", [True, False])
async def test_a_pause_ends_a_run_by_hand_that_waits_and_one_before_it_does_not(
    world, monkeypatch, looks: _Looks, was_on: bool
) -> None:
    record = _stored(world, _job(enabled=was_on))
    release = await _kept_by(world, monkeypatch, "locked")
    fired = asyncio.create_task(_fire(world, manual=True, was_on=was_on))
    await looks.more()
    record.enabled = False
    if was_on:
        said = "Not run: it was paused or changed right before"
        assert await finished(fired, "the run") == (routine.SKIPPED, said)
        return
    release()
    await _over(world, await _running(world), ("assistant", "Written."))
    assert (await finished(fired, "the run"))[0] == routine.DONE


@pytest.mark.asyncio
async def test_a_paused_one_started_by_hand_heeds_a_pause_that_comes_after_a_resume(
    world, monkeypatch, looks: _Looks
) -> None:
    record = _stored(world, _job(enabled=False))
    await _kept_by(world, monkeypatch, "locked")
    fired = asyncio.create_task(_fire(world, manual=True, was_on=False))
    await looks.more()
    record.user_pause_generation += 2  # both between two looks
    assert (await finished(fired, "the run"))[0] == routine.SKIPPED


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["_trust", "_trust_reads", "_trust_scope", "yolo"])
async def test_a_chat_with_a_mode_of_its_own_does_not_answer_for_the_routine(
    world, monkeypatch, mode: str
) -> None:
    from kiro_crew.dashboard import effective_mode

    first = await _one_run(world, _job())
    if mode == "yolo":
        monkeypatch.setattr(effective_mode, "chat_yolo_reaches", lambda slot, **_: slot is first)
    else:
        setattr(first, mode, "apps" if mode == "_trust_scope" else True)
    assert await _one_run(world, _job()) is not first


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["its time is over", "the Mac is locked"])
async def test_what_comes_while_the_panels_page_loads_counts(
    world, monkeypatch, looks: _Looks, what: str
) -> None:
    clock, locked = [time.time()], [False]
    monkeypatch.setattr(routine, "time", SimpleNamespace(time=lambda: clock[0]))
    monkeypatch.setattr(routine, "_screen_locked", lambda: locked[0])

    loaded: list[int] = []

    async def loads(_state: Any) -> bool:
        loaded.append(1)
        if len(loaded) == 1:
            clock[0] += routine.WAIT_SECS + 1 if what == "its time is over" else 0
            locked[0] = what == "the Mac is locked"
        return True

    monkeypatch.setattr(panel_routes, "panel_takes_run", loads)
    fired = asyncio.create_task(_fire(world))
    if what == "its time is over":
        said = "Not run: its time was over before it could start"
        assert await finished(fired, "the run") == (routine.SKIPPED, said)
        return
    await looks.more()
    assert world.turns == []
    locked[0] = False
    await _over(world, await _running(world), ("assistant", "Written."))
    assert (await finished(fired, "the run"))[0] == routine.DONE


@pytest.mark.asyncio
async def test_a_restart_before_its_turn_leaves_it_as_not_begun(world, monkeypatch) -> None:
    job, asked = _job(), []

    async def never(_state: Any) -> bool:
        asked.append(1)
        if len(asked) == 1:
            await asyncio.Event().wait()
        return True

    monkeypatch.setattr(panel_routes, "panel_takes_run", never)
    fired = asyncio.create_task(_fire(world, job))
    await async_wait_until(lambda: bool(asked), describe=lambda: "the panel is asked")
    fired.cancel()
    await asyncio.gather(fired, return_exceptions=True)
    assert job.run_never_started is True
    asked.append(1)
    fired = asyncio.create_task(_fire(world, job))
    await _running(world)
    assert job.run_never_started is False
    fired.cancel()
    await asyncio.gather(fired, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "words",
        "another time",
        "another zone",
        "skipped today",
        "paused",
        "no routine",
        "removed",
    ],
)
async def test_what_the_owner_changes_while_it_waits_counts(
    world, monkeypatch, looks: _Looks, change: str
) -> None:
    nine = datetime(2026, 12, 1, 9, 0, 20, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(routine, "time", SimpleNamespace(time=lambda: nine + 60))
    daily = CronSchedule(kind="cron", cron_expr="0 9 * * *")
    job = _job(schedule=daily, timezone="UTC")
    crons = _stored(world, replace(job))
    release = await _kept_by(world, monkeypatch, "locked")
    # By hand too: new times drop what waits.
    fired = asyncio.create_task(_fire(world, job, since=nine, manual=change == "another zone"))
    await looks.more()
    edits: dict[str, dict[str, Any]] = {
        "words": {"message": "Write it in Pages."},
        "another time": {"schedule": CronSchedule(kind="cron", cron_expr="0 9,15 * * *")},
        "another zone": {"timezone": "Asia/Tokyo"},
        "skipped today": {"skip_dates": ["2026-12-01"]},
        "paused": {"enabled": False},
        "no routine": {"works_in_apps": False},
    }
    edited = None if change == "removed" else replace(crons, **edits[change])
    world.state.crons.get_job = lambda _id: edited
    if change == "words":
        release()
        await _over(world, await _running(world), ("assistant", "Written."))
        assert edited is not None and edited.message in world.turns[0][1]
        assert (await finished(fired, "the run"))[0] == routine.DONE
        # The run is settled by the words it did.
        assert job.message == edited.message
        return
    said = "Not run: it was paused or changed right before"
    assert await finished(fired, "the run") == (routine.SKIPPED, said)
    # The scheduler leaves the job's last run as it was.
    assert world.claim.superseded is (change != "removed")


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [False, True])
async def test_the_panels_page_is_loaded_for_it_also_by_hand(world, monkeypatch, manual) -> None:
    monkeypatch.setattr(routine, "PANEL_SECS", 60.0)  # flake-ok: the third question ends it
    told = []

    async def takes_run(_state: Any) -> bool:
        # The app reads the State, loads the page, and the page answers the next question.
        told.append((await world.agent.payload())["routine_due"])
        return len(told) > 2

    monkeypatch.setattr(panel_routes, "panel_takes_run", takes_run)
    fired = asyncio.create_task(_fire(world, manual=manual))
    await _over(world, await _running(world), ("assistant", "Written."))
    assert (await finished(fired, "the run"))[0] == routine.DONE
    assert told == [True] * 3 and (await world.agent.payload())["routine_due"] is False


@pytest.mark.asyncio
async def test_the_panel_is_not_shown_for_a_run_the_scheduler_holds_back(
    world, monkeypatch
) -> None:
    asks = AsyncMock(return_value=True)
    monkeypatch.setattr(panel_routes, "panel_takes_run", asks)
    world.holds_back = True
    assert await _fire(world) == (routine.GATED, "") and len(world.asked) == 1
    asks.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_stop_from_before_the_run_was_claimed_is_not_its(world) -> None:
    # Paused at nine, a Stop of something else at five past, and resumed after that.
    _person_stops(world)
    stopped_at = world.agent.stopped_at
    await async_wait_until(
        lambda: platform_compat.awake_now() > stopped_at, describe=lambda: "the clock"
    )
    fired = asyncio.create_task(_fire(world, since=time.time() - 600))
    await _over(world, await _running(world), ("assistant", "Written."))
    assert (await finished(fired, "the run"))[0] == routine.DONE


@pytest.mark.asyncio
async def test_a_pause_while_the_panel_is_asked_ends_a_run_by_hand(world, monkeypatch) -> None:
    record = _stored(world, _job())

    async def asks(_state: Any) -> bool:
        record.enabled = False
        return True

    monkeypatch.setattr(panel_routes, "panel_takes_run", asks)
    assert (await _fire(world, manual=True))[0] == routine.SKIPPED and world.turns == []


@pytest.mark.asyncio
async def test_a_setting_that_changes_while_the_panel_is_asked_is_asked_about_again(
    world, monkeypatch
) -> None:
    record = _stored(world, _job())
    world.asked_with = []

    async def gate(job: Any) -> bool:
        world.asked_with.append((job.message, job.timeout_secs))
        return False

    world.gate = gate

    async def asks(_state: Any) -> bool:
        record.message, record.timeout_secs = "In Pages.", 7
        return True

    monkeypatch.setattr(panel_routes, "panel_takes_run", asks)
    fired = asyncio.create_task(_fire(world, _job()))
    await _over(world, await _running(world), ("assistant", "Written."))
    assert (await finished(fired, "the run"))[0] == routine.DONE
    assert world.asked_with[-1] == ("In Pages.", 7) and "In Pages." in world.turns[0][1]
    world.claim.begins.assert_awaited_once()  # and until then it only waited


@pytest.mark.asyncio
async def test_no_run_starts_while_the_store_cannot_be_read(world, looks: _Looks) -> None:
    record = _stored(world, _job())
    read = world.state.crons.list_jobs_async
    read.side_effect = OSError("held by another program")
    fired = asyncio.create_task(_fire(world))
    await async_wait_until(lambda: read.await_count > 1, describe=lambda: "asks again")
    assert not fired.done() and world.turns == []
    world.claim.begins.assert_not_awaited()

    def freed(*_a: Any, **_k: Any) -> None:
        record.enabled = False  # the pause that nobody could read

    read.side_effect = freed
    assert (await finished(fired, "the run"))[0] == routine.SKIPPED and world.turns == []


@pytest.mark.asyncio
async def test_an_earlier_chat_is_read_off_the_loop(world, monkeypatch) -> None:
    first = await _one_run(world, _job())
    read = AsyncMock()
    monkeypatch.setattr("kiro_crew.dashboard.state.load_window_off_loop", read)
    assert await _one_run(world, _job()) is first
    read.assert_awaited_once_with(first)


@pytest.mark.asyncio
async def test_a_chat_nobody_looked_into_does_not_step_in_for_a_closed_one(
    world, monkeypatch
) -> None:
    older = await _one_run(world, _job())
    older._trust = True  # so that the next run has another one
    newer = await _one_run(world, _job())
    older._trust = False

    async def asks(_state: Any) -> bool:
        del world.state._slots[newer.key]
        return True

    monkeypatch.setattr(panel_routes, "panel_takes_run", asks)
    assert await _one_run(world, _job()) not in (older, newer)


@pytest.mark.asyncio
async def test_a_cancel_that_takes_the_run_while_the_panel_is_asked_starts_nothing(
    world, monkeypatch
) -> None:
    async def asks(_state: Any) -> bool:
        world.claim.taken = True
        return True

    monkeypatch.setattr(panel_routes, "panel_takes_run", asks)
    assert (await _fire(world))[0] == routine.STOPPED and world.turns == []


@pytest.mark.asyncio
@pytest.mark.parametrize("at_work", [{"a helper"}, set()])
async def test_a_chat_with_a_helper_of_an_earlier_run_is_left_alone(
    world, monkeypatch, at_work: set[str]
) -> None:
    from kiro_crew.subagent_manager import spawn_tree

    first = await _one_run(world, _job())
    world.state.subagents = object()
    monkeypatch.setattr(spawn_tree, "tree_at_work", AsyncMock(return_value=at_work))
    world.turns.clear()
    fired = asyncio.create_task(_fire(world))
    assert (await _running(world) is first) is not bool(at_work)
    fired.cancel()
    await asyncio.gather(fired, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_title_the_person_gave_its_chat_stays(world) -> None:
    first = await _one_run(world, _job())
    first.title = "Morning notes"
    assert await _one_run(world, _job()) is first and first.title == "Morning notes"


@pytest.mark.asyncio
async def test_a_chat_with_an_open_card_of_other_work_is_left_alone(world) -> None:
    first = await _one_run(world, _job())
    card = asyncio.get_running_loop().create_future()
    first._deferred_approvals["r1"] = SimpleNamespace(future=card)
    assert await _one_run(world, _job()) is not first


@pytest.mark.asyncio
async def test_a_chat_that_is_left_alone_makes_no_room_for_another(world, monkeypatch) -> None:
    from kiro_crew.subagent_manager import spawn_tree

    await _one_run(world, _job())
    world.state.subagents = object()
    monkeypatch.setattr(spawn_tree, "tree_at_work", AsyncMock(return_value={"a helper"}))
    monkeypatch.setattr("kiro_crew.dashboard.state.MAX_LIVE_SLOTS", len(world.state._slots))
    how, said = await _fire(world)
    assert how == routine.SKIPPED and "too many chats" in said


@pytest.mark.asyncio
async def test_after_a_stop_while_the_panels_page_loads_it_is_not_asked_at_once(
    world, monkeypatch, looks: _Looks
) -> None:
    monkeypatch.setattr(routine, "PANEL_SECS", 60.0)  # flake-ok: the test ends the run
    asked: list[int] = []

    async def asks(_state: Any) -> bool:
        asked.append(1)
        _person_stops(world)
        return False

    monkeypatch.setattr(panel_routes, "panel_takes_run", asks)
    fired = asyncio.create_task(_fire(world))
    await async_wait_until(lambda: bool(asked), describe=lambda: "the panel is asked")
    await looks.more()
    assert asked == [1] and not fired.done()
    world.claim.begins.assert_not_awaited()
    fired.cancel()
    await asyncio.gather(fired, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("answers", [True, False])
async def test_computer_use_off_and_on_while_the_panel_is_asked_starts_nothing(
    world, monkeypatch, answers: bool
) -> None:
    async def asks(_state: Any) -> bool:
        desk.computer_use_turned_off()
        return answers

    monkeypatch.setattr(panel_routes, "panel_takes_run", asks)
    said = "Not run: Computer Use was turned off"
    assert await _fire(world) == (routine.SKIPPED, said) and world.turns == []


@pytest.mark.asyncio
async def test_it_has_begun_only_once_its_panel_is_there(world, monkeypatch) -> None:
    async def asks(_state: Any) -> bool:
        world.claim.begins.assert_not_awaited()
        return True

    monkeypatch.setattr(panel_routes, "panel_takes_run", asks)
    fired = asyncio.create_task(_fire(world))
    await _over(world, await _running(world), ("assistant", "Written."))
    assert (await finished(fired, "the run"))[0] == routine.DONE
    world.claim.begins.assert_awaited_once()


@pytest.mark.asyncio
async def test_the_answer_to_the_next_request_is_none_of_its(world) -> None:
    world.hold.set_listener(world.agent.run_changed)
    fired = asyncio.create_task(_fire(world))
    slot = await _running(world)
    await _over(world, slot, ("assistant", "Written."))
    slot.messages += [{"role": "user", "content": "/x"}, {"role": "assistant", "content": "Help."}]
    world.hold.start_run("dashboard:desk")  # and one more came and went
    world.hold.turn_ended("dashboard:desk")
    assert await finished(fired, "the run") == (routine.DONE, "Written.")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("what", "why"),
    [
        ("preview", "Ask Kiro Crew is off"),
        ("computer use", "Computer Use is off"),
        (
            "no panel",
            "Ask Kiro Crew did not open. It needs the Kiro Crew app, with Ask Kiro Crew on",
        ),
        ("chats", "too many chats are open. Close some for the next run"),
        ("unchecked", "Kiro Crew could not check that you asked for it"),
        ("missed", "the Mac was asleep, or Kiro Crew was not running, at that time"),
    ],
)
async def test_it_does_not_start_and_says_why(world, monkeypatch, what: str, why: str) -> None:
    job, since = _job(), None
    if what == "preview":
        world.agent.read_facts = lambda: desk.Facts(computer_use_on=True)
    elif what == "computer use":
        world.agent.read_facts = lambda: desk.Facts(preview=True)
    elif what == "no panel":
        world.here = False
    elif what == "chats":
        monkeypatch.setattr("kiro_crew.dashboard.state.MAX_LIVE_SLOTS", 1)
    elif what == "unchecked":
        monkeypatch.setattr("kiro_crew.cron_service.auto_vouch.auto_withheld", lambda: True)
    else:
        since = time.time() - routine.WAIT_SECS - 1
        job = _job(schedule=CronSchedule(kind="at", at_ts=since))
    assert await _fire(world, job, since=since) == (routine.SKIPPED, f"Not run: {why}")
    assert world.turns == []
    # A time that was missed waits on nothing.
    assert world.asked == ([] if what == "missed" else [job])


@pytest.mark.asyncio
async def test_a_full_house_has_room_for_the_chat_it_has(world, monkeypatch) -> None:
    first = await _one_run(world, _job())
    monkeypatch.setattr("kiro_crew.dashboard.state.MAX_LIVE_SLOTS", 1)
    assert await _one_run(world, _job()) is first


@pytest.mark.asyncio
async def test_a_gate_of_the_scheduler_that_holds_it_back_starts_nothing(world) -> None:
    world.holds_back = True
    assert await _fire(world) == (routine.GATED, "")
    assert world.turns == []


@pytest.mark.asyncio
async def test_a_name_with_a_credential_is_kept_redacted_and_never_told_the_agent(world) -> None:
    key = "xoxb-" + "123456789012-123456789012-" + "abcdefghijklmnopqrstuvwx"
    job = _job(name=f"Report {key}")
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
@pytest.mark.parametrize(
    ("meanwhile", "answers"),
    [("the last chat", True)]
    + [
        (edit, answers)
        for edit in ("paused", "from a terminal", "changed", "removed")
        for answers in (True, False)
    ],
)
async def test_what_comes_while_the_panel_is_asked_counts(
    world, monkeypatch, meanwhile: str, answers: bool
) -> None:
    record = _stored(world, _job())

    async def asked(_state: Any) -> bool:
        if meanwhile == "paused":
            record.enabled = False
        elif meanwhile == "from a terminal":  # the gateway learns of it as it reads the store
            world.state.crons.list_jobs_async.side_effect = lambda *_a, **_k: setattr(
                record, "enabled", False
            )
        elif meanwhile == "changed":
            record.works_in_apps = False
        elif meanwhile == "removed":  # from a terminal too
            world.state.crons.list_jobs_async.side_effect = lambda *_a, **_k: setattr(
                world.state.crons, "get_job", lambda _id: None
            )
        else:
            monkeypatch.setattr("kiro_crew.dashboard.state.MAX_LIVE_SLOTS", 1)
        return answers

    monkeypatch.setattr(panel_routes, "panel_takes_run", asked)
    changed = (routine.SKIPPED, "Not run: it was paused or changed right before")
    full = (routine.SKIPPED, "Not run: too many chats are open. Close some for the next run")
    assert await _fire(world) == (full if meanwhile == "the last chat" else changed)
    assert world.turns == []
    # A one-time routine is kept as it is now, and one that is gone gets no line in the history.
    assert world.claim.withdrawn == ("removed" if meanwhile == "removed" else "")
    assert world.claim.superseded is (meanwhile in ("paused", "from a terminal", "changed"))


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
    job = _job(schedule=CronSchedule(kind="at", at_ts=time.time() - routine.WAIT_SECS - 1))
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
    claim = _RunClaim("scheduled", 1.0)
    await _execute(gw, job, tmp_path, claim)
    fire.assert_awaited_once_with(gw.dashboard_state, job, gates=ANY, claim=claim)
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
