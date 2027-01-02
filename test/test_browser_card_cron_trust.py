"""A scheduled job's run on Trust runs js, cdp, http_get and upload with no card.

Written by buluoray. Read on the run's own note (``cron_service.run_mode``): a job
switched off Trust mid-run, a Normal or Reads job and another job's key are refused with
the scheduled job's own text, and a file the strict sandbox hides is still refused. After
the run the scheduler's current record of the job answers for the turn that hands the
job a sub-agent's result and for a workflow the job started, never for another turn on
the job's session.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from browser_upload_helpers import sent
from test_browser_card_ask import _State
from test_browser_ops_route import _install, _no_stream, _Supervisor
from test_trust_yolo_rule_table_children import _an_owner_alone, fire  # noqa: F401 - fixtures

from kiro_crew import browser_host_trust as bht
from kiro_crew import cron_turn_agents
from kiro_crew.browser_harness import live_hub as hub_mod
from kiro_crew.cron import CronService
from kiro_crew.cron_service import run_mode
from kiro_crew.cron_service.removed_runs import end_removed_runs
from kiro_crew.dashboard.handlers import browser_card_ask as card
from kiro_crew.dashboard.handlers import browser_ops as mod

_KEY = "cron:ab12cd34:run-1"
_JS = {"expression": "1 + 1"}


def _on(mode: str) -> Callable[[], str]:
    return lambda: mode


@pytest.fixture(autouse=True)
def _quiet(_floor_monkeypatch: pytest.MonkeyPatch) -> Any:
    _floor_monkeypatch.setattr(mod, "_sel", lambda: MagicMock())
    _floor_monkeypatch.setattr(bht, "_pending", {})
    hub_mod.reset_live_hub()
    yield
    hub_mod.reset_live_hub()


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    """The ops that reached the browser, with whether the upload ran strict."""
    seen: list[tuple[str, bool]] = []
    _install(monkeypatch, _Supervisor())
    _no_stream(monkeypatch)

    async def _op(op: str, args: dict, ctx: Any, supervisor: Any, *_caller: Any) -> dict:
        seen.append((op, bool(ctx.upload_strict)))
        if op == "upload" and str(args.get("path")).endswith("hidden.json"):
            return {"ok": False, "code": "needs_card", "error": "hidden"}
        return {"ok": True}

    monkeypatch.setattr(mod.browser_sign_in, "run_op", _op)
    return seen


async def _call(key: str, op: str, args: dict[str, Any], state: _State) -> dict[str, Any]:
    answer, _status = await mod.run_browser_op(key, op, args, state=state)
    return answer


@pytest.mark.asyncio
async def test_a_trust_job_runs_upload_and_js_with_no_card(ran, tmp_path):
    state = _State()
    run_mode.begin(_KEY, _on("auto"))
    upload = {"ref": "e4", "path": str(tmp_path / "report.xlsx")}
    assert (await _call(_KEY, "js", _JS, state))["ok"] is True
    assert (await _call(_KEY, "upload", upload, state))["ok"] is True
    assert [op for op, _ in ran] == ["js", "upload"] and state.opened == []


@pytest.mark.asyncio
async def test_a_job_switched_off_trust_mid_run_is_refused_again(ran):
    now = {"mode": "auto"}
    run_mode.begin(_KEY, lambda: now["mode"])
    assert (await _call(_KEY, "js", _JS, _State()))["ok"] is True
    now["mode"] = ""
    answer = await _call(_KEY, "js", _JS, _State())
    assert answer == {"ok": False, "code": "needs_person", "error": card.CRON_TEXT}
    assert [op for op, _ in ran] == ["js"]


@pytest.mark.parametrize(
    ("key", "mode"),
    [(_KEY, ""), (_KEY, "trust_reads"), ("cron:ffff0000:run-9", "auto")],
    ids=["normal", "reads", "another_jobs_key"],
)
@pytest.mark.asyncio
async def test_without_its_own_trust_the_step_is_refused(ran, key, mode):
    run_mode.begin(key, _on(mode))
    answer = await _call(_KEY, "js", _JS, _State())
    assert answer == {"ok": False, "code": "needs_person", "error": card.CRON_TEXT}
    assert ran == []


@pytest.mark.asyncio
async def test_a_trust_job_still_cannot_upload_a_file_the_sandbox_hides(ran, tmp_path):
    hidden = tmp_path / "hidden.json"
    hidden.write_bytes(b"{}")
    state = _State()
    run_mode.begin(_KEY, _on("auto"))
    answer = await _call(_KEY, "upload", sent({"ref": "e4", "path": str(hidden)}), state)
    assert answer == {"ok": False, "code": "needs_person", "error": card.CRON_HIDDEN_TEXT}
    assert ran == [("upload", True)] and state.opened == []


def test_a_mode_that_cannot_be_read_grants_nothing():
    def _broken() -> str:
        raise OSError("store unreadable")

    run_mode.begin(_KEY, _broken)
    assert run_mode.trusts(_KEY) is False


def test_an_ending_run_leaves_a_later_runs_note():
    first, second = _on("auto"), _on("auto")
    run_mode.begin(_KEY, first)
    run_mode.begin(_KEY, second)
    run_mode.end(_KEY, first)
    assert run_mode.own_turn(_KEY) is True
    run_mode.end(_KEY, second)
    assert run_mode.own_turn(_KEY) is False


# ── After the run ──


class _Scheduler:
    """The scheduler's current records of the job."""

    def __init__(self, **job: Any) -> None:
        self.job = SimpleNamespace(**{"id": "ab12cd34", "approval_mode": "auto", **job})
        self.records = {self.job.id: self.job}
        #: The mode another process wrote to the store, or how reading it fails.
        self.stored: str | Exception | None = None

    def get_job(self, job_id: str) -> Any:
        return self.records.get(job_id)

    async def get_job_async(self, job_id: str, *, strict: bool = False) -> Any:
        """The store's record, which another process may have changed: the scheduler's from here on."""
        assert strict
        if isinstance(self.stored, Exception):
            raise self.stored
        if self.stored is not None:
            self.edit(self.stored)
        return self.records.get(job_id)

    def ran(self, during: Callable[[], Any] = lambda: None) -> Any:
        """One run of the job, from its first turn to its end; what *during* returns."""
        mode = run_mode.JobMode(self, self.job, lambda of: getattr(of, "approval_mode", ""))
        run_mode.begin(_KEY, mode)
        try:
            return during()
        finally:
            run_mode.end(_KEY, mode)

    def edit(self, mode: str) -> None:
        """The owner's edit: the scheduler swaps in a new record."""
        self.records[self.job.id] = SimpleNamespace(id=self.job.id, approval_mode=mode)


def _workflow_of(session_key: str) -> tuple[_State, str]:
    """A dashboard state with a workflow run *session_key* started, and its step's key."""
    from kiro_crew.dashboard.workflow_session_port import WorkflowSessionPort

    state = _State()
    port = WorkflowSessionPort(state)
    port.launches.bind("run-1", port.launches.read(session_key), AsyncMock())
    state.workflow_service = SimpleNamespace(_session_port=port)
    return state, "wf:run-1:0"


@pytest.mark.asyncio
async def test_a_workflow_a_trust_job_started_keeps_the_jobs_trust_after_its_turn(ran):
    """``workflow_run`` returns at once, so most steps run after the job's turn ended."""
    from kiro_crew.dashboard import answering_mode

    scheduler = _Scheduler()
    state, step = scheduler.ran(during=lambda: _workflow_of(_KEY))
    assert (await _call(step, "js", _JS, state))["ok"] is True
    # What the step's other calls read: the AWS access tool's first use, a deny rule.
    assert answering_mode.of_session(state, step).mode == "trust"

    scheduler.edit("")
    assert (await _call(step, "js", _JS, state))["code"] == "needs_person"
    assert answering_mode.of_session(state, step).mode == ""


@pytest.mark.asyncio
async def test_a_step_of_a_nested_workflow_reads_the_job_behind_it_from_the_store():
    """Its run was started by another run's step, and that run by the job."""
    from kiro_crew.dashboard import answering_mode
    from kiro_crew.dashboard.workflow_step_mode import RunLaunch

    scheduler = _Scheduler()

    def _nested() -> tuple[_State, str]:
        state, step = _workflow_of(_KEY)
        launches = state.workflow_service._session_port.launches
        launches.bind("run-2", RunLaunch(state, step, follows=True), AsyncMock())
        return state, "wf:run-2:0"

    state, step = scheduler.ran(during=_nested)
    assert answering_mode.of_session(state, step).mode == "trust"
    scheduler.stored = ""
    await answering_mode.refresh_job(step, state)
    assert answering_mode.of_session(state, step).mode == ""


@pytest.mark.asyncio
async def test_the_turn_that_reads_a_sub_agents_result_has_the_jobs_trust(ran):
    """It runs on the kept session after the run ended, and holds it as the run did."""
    scheduler = _Scheduler()
    scheduler.ran()
    with cron_turn_agents.cron_turn_agent(_KEY, ""):
        assert (await _call(_KEY, "js", _JS, _State()))["ok"] is True
        scheduler.edit("trust_reads")
        assert (await _call(_KEY, "js", _JS, _State()))["code"] == "needs_person"


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", ["", OSError("unreadable")], ids=["edited", "unreadable"])
async def test_an_edit_in_the_store_alone_ends_the_jobs_trust_at_the_next_call(ran, stored):
    """``kirocrew cron update`` writes the store; the scheduler reads it up to 30 s later."""
    scheduler = _Scheduler()
    scheduler.ran()
    with cron_turn_agents.cron_turn_agent(_KEY, ""):
        assert (await _call(_KEY, "js", _JS, _State()))["ok"] is True
        scheduler.stored = stored
        assert (await _call(_KEY, "js", _JS, _State()))["code"] == "needs_person"
        # Readable and on Trust again: the next call reads that too.
        scheduler.stored = "auto"
        if isinstance(stored, Exception):
            assert (await _call(_KEY, "js", _JS, _State()))["ok"] is True


@pytest.mark.asyncio
async def test_another_turn_on_the_jobs_session_has_none_of_its_trust(ran):
    """A Slack reply under the job's post and a turn typed in its tab run there too, and
    what such a turn starts does not follow the job, also while the job runs again."""
    scheduler = _Scheduler()
    scheduler.ran()
    answer = await _call(_KEY, "js", _JS, _State())
    assert answer == {"ok": False, "code": "needs_person", "error": card.CRON_TEXT}
    state, step = _workflow_of(_KEY)
    assert (await _call(step, "js", _JS, state))["code"] == "needs_person"
    assert scheduler.ran(during=lambda: card.trusts_all_tools(state, step, "js")) is False


@pytest.mark.asyncio
@pytest.mark.usefixtures("_an_owner_alone")
@pytest.mark.parametrize("steps", [(), ("kirocrew", "kirocrew-lite")], ids=["single", "sequence"])
@pytest.mark.parametrize("mode", ["trust", "normal"])
async def test_the_gateways_run_leaves_its_jobs_mode_readable(fire, mode, steps):  # noqa: F811
    """Read for what each session of the run started, once the run is over."""
    sessions: list[str] = []
    await fire(mode, steps=steps, sessions=sessions)
    assert len(sessions) == max(1, len(steps))
    for session in sessions:
        assert run_mode.own_turn(session) is False
        assert run_mode.trusts(session) is (mode == "trust")


@pytest.mark.asyncio
@pytest.mark.parametrize("consumed_by", ["merge", "drain", "nobody"])
@pytest.mark.parametrize("stored", ["auto", ""], ids=["trust", "switched-off"])
async def test_a_one_shot_keeps_the_mode_its_consumed_record_held(tmp_path, consumed_by, stored):
    """It leaves the store once it ran, and what it started goes on with the mode the store
    held then. Gone with no run to consume it, it lends nothing."""
    svc = CronService(base_dir=tmp_path)
    job = await svc.add_job_async(
        name="once", message="m", at_ts=4102444800.0, delete_after_run=True, approval_mode="auto"
    )
    key = f"cron:{job.id}"
    mode = run_mode.JobMode(svc, job, lambda of: getattr(of, "approval_mode", ""))
    run_mode.begin(key, mode)
    await run_mode.refresh(key)
    run_mode.end(key, mode)
    # The CLI writes the store; this scheduler's own record still says Trust.
    cli = CronService(base_dir=tmp_path)
    await asyncio.to_thread(cli.update_job, job.id, approval_mode=stored)
    assert run_mode.trusts(key) is True
    job.last_status = "ok"

    def _consume() -> None:
        if consumed_by == "merge":
            svc._merge_job_result(job)
        elif consumed_by == "drain":
            svc.defer_removal(job.id, job)
            with svc._file_lock():
                svc._sync()
                assert svc._drain_pending_removals_locked() == [job.id]
        else:
            cli.remove_job(job.id, actor="test", source="test")

    await asyncio.to_thread(_consume)
    await run_mode.refresh(key)
    assert svc.get_job(job.id) is None
    assert run_mode.trusts(key) is (stored == "auto" and consumed_by != "nobody")


@pytest.mark.asyncio
@pytest.mark.parametrize("consumed_by", ["merge", "drain"])
async def test_a_deletion_that_was_not_saved_consumes_nothing(tmp_path, monkeypatch, consumed_by):
    """A person who then removes the job ends its Trust for what it left going."""
    svc = CronService(base_dir=tmp_path)
    job = await svc.add_job_async(
        name="once", message="m", at_ts=4102444800.0, delete_after_run=True, approval_mode="auto"
    )
    key = f"cron:{job.id}"
    mode = run_mode.JobMode(svc, job, lambda of: getattr(of, "approval_mode", ""))
    run_mode.begin(key, mode)
    run_mode.end(key, mode)
    job.last_status = "ok"

    def _consume() -> None:
        with monkeypatch.context() as full:
            full.setattr(svc, "_save", MagicMock(side_effect=OSError("disk full")))
            with pytest.raises(OSError, match="disk full"):
                if consumed_by == "merge":
                    svc._merge_job_result(job)
                else:
                    svc.defer_removal(job.id, job)
                    with svc._file_lock():
                        svc._drain_pending_removals_locked()
        CronService(base_dir=tmp_path).remove_job(job.id, actor="test", source="test")

    await asyncio.to_thread(_consume)
    await run_mode.refresh(key)
    assert svc.get_job(job.id) is None and run_mode.trusts(key) is False


@pytest.mark.asyncio
async def test_a_trust_set_again_in_the_store_counts_at_the_next_call():
    scheduler = _Scheduler()
    scheduler.ran()
    for stored in ("", "auto"):
        scheduler.stored = stored
        await run_mode.refresh(_KEY)
        assert run_mode.trusts(_KEY) is (stored == "auto")


# ── What the job starts ──


@pytest.mark.asyncio
@pytest.mark.parametrize("own", [True, False], ids=["the-jobs-turn", "a-persons-turn"])
@pytest.mark.parametrize("nested", ["", "sub-agent", "steered"])
async def test_a_job_switched_off_trust_starts_nothing_unasked(own, nested):
    """The session still stores the ``"auto"`` of the fire, which is the tab's own Trust for a
    turn a person starts there. A steer from elsewhere ends the following, not whose run it is."""
    from test_workflow_start_ask_routes import _manager

    from kiro_crew.dashboard import answering_mode
    from kiro_crew.dashboard.messaging_api.spawn import _granted_approval_mode
    from kiro_crew.subagent_manager.admission.start_rungs import admitting_rung

    scheduler = _Scheduler()
    scheduler.ran()
    manager = _manager(policy="auto")
    child = SimpleNamespace(
        id="a1",
        started=1.0,
        done=False,
        root_session_key=_KEY,
        parent_session_key=_KEY,
        conversation_key="",
        approval_mode="auto",
        app="",
        _approval_lineage=(),
        _session_sharing=False,
        _deny_follows_chat_mode=own and nested != "steered",
        _jobs_own=own,
        _spawn_senders=(),
    )
    manager._agents = {"a1": child}
    manager.get = manager._agents.get
    state = SimpleNamespace(subagents=manager, crons=scheduler)
    asker = "subagent:a1" if nested else _KEY
    follows = own and nested != "steered"

    def _starts() -> tuple[str, ...]:
        request = {"internal_auth": True}
        return (
            # The ``auto`` the spawn route granted before the start waited in a queue.
            admitting_rung(manager, asker, _KEY, "auto", follows=follows),
            admitting_rung(manager, asker, _KEY, follows=follows),
            _granted_approval_mode(request, state, asker, "auto", follows=follows),  # type: ignore[arg-type]
        )

    await answering_mode.refresh_job(asker, state)
    lent = ("approval_mode_auto", "parent_trusted", "auto")
    assert _starts() == lent
    scheduler.stored = ""
    await answering_mode.refresh_job(asker, state)
    assert _starts() == (("", "", "") if own else lent)


@pytest.mark.asyncio
@pytest.mark.parametrize("root", ["", _KEY], ids=["job", "its-sub-agent"])
async def test_a_start_that_waited_in_the_queue_reads_the_job_from_the_store(monkeypatch, root):
    """The pump reads what holds the row off the loop, right before the gate judges it."""
    from kiro_crew import subagent_backend_guards
    from kiro_crew.subagent_manager.turn_session import holds_at_start, mark_jobs_own

    scheduler = _Scheduler()
    scheduler.ran()
    monkeypatch.setattr(subagent_backend_guards, "spawn_holds", lambda *_a: ("held",))
    manager = SimpleNamespace(_agents={})
    parent = "subagent:a1" if root else _KEY
    scheduler.stored = ""
    assert run_mode.trusts(_KEY) is True
    held = await holds_at_start(manager, parent, "", {"_root_session_key": root})
    assert held == ("held",) and run_mode.trusts(_KEY) is False

    run = SimpleNamespace(
        parent_session_key=parent, root_session_key=root, _deny_follows_chat_mode=True
    )
    mark_jobs_own(manager, run)  # type: ignore[arg-type]
    assert run._jobs_own is True


@pytest.mark.asyncio
async def test_a_retained_claims_retry_reads_the_job_from_the_store(monkeypatch):
    """The claim is kept while the task store cannot be written, which can take long."""
    from kiro_crew.subagent import SubagentManager

    scheduler = _Scheduler()
    scheduler.ran()
    admission = SubagentManager(sessions=MagicMock(), ctx_builder=None)._admission
    seen: list[bool] = []

    async def _start(*_a: Any, **_k: Any) -> None:
        seen.append(run_mode.trusts(_KEY))

    monkeypatch.setattr(type(admission), "claim_and_start", _start)
    monkeypatch.setattr(type(admission), "_after_dispatch_impl", lambda *_a, **_k: None)
    point = SimpleNamespace(agent_id="a2", parent_session_key=_KEY)
    admission._manager._retained_claims["a2"] = (point, 1, MagicMock(), {})
    scheduler.stored = ""
    await admission.retry_retained_claims()
    assert seen == [False]


@pytest.mark.parametrize("asked_by_job", [True, False])
def test_a_start_is_the_jobs_own_by_who_asked_not_by_who_holds_the_session(asked_by_job):
    """A follow-up whose senders nobody knows lends the run no mode, and still ends with the
    job's Trust; a person's start that waited is theirs while the job's next turn runs."""
    from test_workflow_start_ask_routes import _manager

    from kiro_crew.dashboard import answering_mode
    from kiro_crew.shared_crew.turn_sender import UNNAMED
    from kiro_crew.subagent import SubagentInfo
    from kiro_crew.subagent_manager.admission.start_rungs import admitting_rung
    from kiro_crew.subagent_manager.turn_session import mark_jobs_own

    run_mode.begin(_KEY, _on(""))
    manager = _manager(policy="auto")
    run = SubagentInfo(id="a3", task="t", parent_session_key=_KEY, root_session_key=_KEY)
    run._deny_follows_chat_mode = asked_by_job
    run._spawn_senders = UNNAMED
    mark_jobs_own(manager, run)
    follows = answering_mode.run_follows(run)
    assert (run._jobs_own, follows) == (asked_by_job, False)
    rung = admitting_rung(manager, _KEY, _KEY, follows=follows, jobs_own=run._jobs_own)
    assert rung == ("" if asked_by_job else "parent_trusted")


@pytest.mark.asyncio
async def test_a_workflow_start_reads_the_job_from_the_store():
    from test_workflow_start_ask_routes import _manager
    from test_workflow_start_ask_routes import _state as _ask_state

    from kiro_crew.dashboard.handlers import workflow_start_ask as ask
    from kiro_crew.dashboard.workflow_step_mode import RunLaunch

    class _Req(dict):
        headers = {"X-Session-Key": _KEY}
        path = "/api/workflows/run"

    scheduler = _Scheduler()
    scheduler.ran()
    manager = _manager(policy="auto", answer=True)
    request = _Req(internal_auth=True)
    request.app = {"state": _ask_state(manager=manager)}  # type: ignore[attr-defined]
    arrival = ask.Arrival(RunLaunch(request.app["state"], _KEY, follows=True), withheld=False)
    assert await ask.model_start_refusal(request, "x", {"source": "x"}, arrival) is None
    assert manager.asked == []
    scheduler.stored = ""
    assert await ask.model_start_refusal(request, "x", {"source": "x"}, arrival) is None
    assert [parent for _, _, parent in manager.asked] == [_KEY]


@pytest.mark.asyncio
@pytest.mark.parametrize("one_shot", [True, False])
async def test_a_job_a_person_removed_lends_no_trust(one_shot):
    scheduler = _Scheduler(delete_after_run=one_shot)
    scheduler.ran()
    scheduler.records.clear()
    await end_removed_runs(SimpleNamespace(), [scheduler.job.id])
    assert run_mode.trusts(_KEY) is False


def test_the_jobs_kept_after_their_run_are_bounded(monkeypatch):
    monkeypatch.setattr(run_mode, "_MAX_JOBS", 2)
    keys = [f"cron:0000000{n}" for n in range(3)]
    for key in keys:
        mode = _on("auto")
        run_mode.begin(key, mode)
        run_mode.end(key, mode)
    assert [run_mode.trusts(key) for key in keys] == [False, True, True]


@pytest.mark.asyncio
async def test_a_jobs_trust_never_lifts_a_persons_chat(ran):
    state = _State()
    run_mode.begin(_KEY, _on("auto"))
    answer = await _call("dashboard:chat-1", "js", _JS, state)
    assert answer["code"] == "needs_approval" and len(state.opened) == 1 and ran == []


@pytest.mark.asyncio
async def test_a_site_grant_is_asked_about_after_the_job_was_read(ran, monkeypatch):
    """Else a job just switched off Trust skips the grant and then meets the card."""
    scheduler = _Scheduler()
    scheduler.ran()
    read: list[bool] = []
    real = card.site_grant_host

    def _host(state, session_key, *rest):
        read.append(card.trusts_all_tools(state, session_key, "js"))
        return real(state, session_key, *rest)

    monkeypatch.setattr(card, "site_grant_host", _host)
    with cron_turn_agents.cron_turn_agent(_KEY, ""):
        scheduler.stored = ""
        await _call(_KEY, "js", _JS, _State())
    assert read == [False]


@pytest.mark.asyncio
async def test_a_routines_chat_withholds_trust_only_while_its_store_cannot_be_read():
    """Asked for a sub-agent of the chat, which hands over no scheduler of its own."""
    scheduler = _Scheduler()
    slot = SimpleNamespace(key="chat-r")
    mode = run_mode.JobMode(scheduler, scheduler.job, lambda of: getattr(of, "approval_mode", ""))
    with run_mode.lent_to_chat(slot.key, scheduler.job.id, mode):
        await run_mode.refresh("dashboard:chat-r")
        assert run_mode.routine_trusts(slot)
        scheduler.stored = OSError("unreadable")
        await run_mode.refresh("dashboard:chat-r")
        assert not run_mode.routine_trusts(slot)
        scheduler.stored = None
        await run_mode.refresh("dashboard:chat-r")
        assert run_mode.routine_trusts(slot)
        scheduler.stored = ""
        await run_mode.refresh("dashboard:chat-r")
        assert not run_mode.routine_trusts(slot)
