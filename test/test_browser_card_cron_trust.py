"""A scheduled job's run on Trust runs js, cdp, http_get and upload with no card.

Written by buluoray. Read on the run's own note (``cron_service.run_mode``): a job
switched off Trust mid-run, a Normal or Reads job and another job's key are refused with
the scheduled job's own text, and a file the strict sandbox hides is still refused. After
the run the scheduler's current record of the job answers for the turn that hands the
job a sub-agent's result and for a workflow the job started, never for another turn on
the job's session.
"""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_browser_card_ask import _State
from test_browser_ops_route import _install, _no_stream, _Supervisor
from test_trust_yolo_rule_table_children import _an_owner_alone, fire  # noqa: F401 - fixtures

from kiro_crew import browser_host_trust as bht
from kiro_crew.agent_sdk import background_settle
from kiro_crew.browser_harness import live_hub as hub_mod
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
    answer = await _call(_KEY, "upload", {"ref": "e4", "path": str(hidden)}, state)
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

    def get_job(self, job_id: str) -> Any:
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
async def test_the_turn_that_reads_a_sub_agents_result_has_the_jobs_trust(ran):
    """It runs on the kept session after the run ended, and holds it as the run did."""
    scheduler = _Scheduler()
    scheduler.ran()
    background_settle.admit(_KEY)
    try:
        assert (await _call(_KEY, "js", _JS, _State()))["ok"] is True
        scheduler.edit("trust_reads")
        assert (await _call(_KEY, "js", _JS, _State()))["code"] == "needs_person"
    finally:
        background_settle.release(_KEY)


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


def test_a_one_shot_keeps_the_mode_its_record_held_when_it_ran():
    """It leaves the scheduler once it ran, and what it started goes on."""
    scheduler = _Scheduler(delete_after_run=True)
    scheduler.ran()
    scheduler.records.clear()
    assert run_mode.trusts(_KEY) is True

    switched_off = _Scheduler(delete_after_run=True, approval_mode="")
    switched_off.ran()
    switched_off.records.clear()
    assert run_mode.trusts(_KEY) is False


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
