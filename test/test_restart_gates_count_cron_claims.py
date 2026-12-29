"""Every gate that decides whether a restart may run now counts a claimed cron run in its wait.

A cron run that is claimed and waiting out its start jitter has not reached the
callback, so the quiescence census leaves it out, and the restart's cron stop
cancels it with nothing to rerun it. The overnight update and the desktop app's
older-gateway replacement already read ``restart_admission.cron_claims``; these
tests pin the other gates: the non-forced admission, ``POST /api/restart
{"force": false}`` and ``GET /api/restart``, the bind-refresh restart, both asks
of ``POST /api/restart/when-idle``, and ``kirocrew restart --when-idle`` against
a gateway that answers idle over them. The desktop fallback-page restart is
pinned in ``website/electron/test/fallback-restart.test.js``.

Stubs and fakes only: no gateway is started, stopped or restarted.
"""

from __future__ import annotations

import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import cli_restart_idle as idle_cli
from kiro_crew import cli_server, cli_server_stop, quiescence, restart_admission, work_holders
from kiro_crew.agent_sdk import background_settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import bind_refresh
from kiro_crew.dashboard.handlers import restart_gate, updates_apply
from kiro_crew.service import controller as service_controller
from kiro_crew.slack import gateway


@pytest.fixture(autouse=True)
def _no_shutdown():
    gateway.shutdown_event.clear()
    yield
    gateway.shutdown_event.clear()


def _cron(claimed: int, scripts: int = 0) -> SimpleNamespace:
    """A cron service with *claimed* runs the census cannot see and *scripts* running scripts."""
    ids = frozenset(f"job-{i}" for i in range(claimed + scripts))
    return SimpleNamespace(claimed_run_count=lambda: len(ids), claimed_job_ids=lambda: ids)


def _orch(claimed: int, sessions: object = None, scripts: int = 0) -> SimpleNamespace:
    return SimpleNamespace(
        sessions=sessions,
        cron_svc=_cron(claimed, scripts),
        # The census holds a running script cron itself (work_holders.script_holder).
        _running_script_ids={f"job-{i}" for i in range(claimed, claimed + scripts)},
        _cron_fires_in_flight=set(),
        _cron_runs_holding=set(),
        _update_pause_holder=None,
    )


@pytest.fixture
def idle_census(monkeypatch: pytest.MonkeyPatch) -> None:
    """The census reads nothing in flight: no turn, no background work, no typing."""
    monkeypatch.setattr(quiescence, "assess", lambda *_a, **_k: quiescence.Quiescence())


# -- the non-forced admission (POST /api/restart, the commit ask) ---------------------


@pytest.mark.asyncio
@pytest.mark.usefixtures("idle_census")
async def test_admission_refuses_a_restart_over_a_claimed_run_and_forced_still_admits():
    orch = _orch(claimed=1)

    refused = await restart_admission.admit_restart(orch)
    assert (refused.admitted, refused.reason) == (False, restart_admission.REASON_BUSY)
    assert refused.census is not None and refused.census.background == 1
    assert "background 1" in refused.detail()
    assert (await restart_admission.admit_restart(orch, force=True)).admitted is True
    assert (await restart_admission.admit_restart(_orch(claimed=0))).admitted is True


class _Sessions:
    def __init__(self) -> None:
        self.events: list[str] = []

    async def pause_turn_admission_for_update(self) -> bool:
        self.events.append("pause")
        return True

    def fence_update_restart(self) -> bool:
        self.events.append("fence")
        return True


@pytest.mark.asyncio
@pytest.mark.usefixtures("idle_census")
async def test_admission_with_a_session_manager_refuses_and_reopens_admission():
    sessions = _Sessions()
    orch = _orch(claimed=1, sessions=sessions)
    orch._drain_update_callback_work = AsyncMock(return_value=True)
    orch._UPDATE_DRAIN_TIMEOUT_SECS = 1.0
    orch._finish_auto_update_apply = AsyncMock()

    admission = await restart_admission.admit_restart(orch)

    assert admission.reason == restart_admission.REASON_BUSY
    assert sessions.events == ["pause"], "fenced over a claimed run"
    orch._finish_auto_update_apply.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.usefixtures("idle_census")
async def test_a_cron_count_that_cannot_be_read_refuses_rather_than_reads_idle():
    def _broken() -> int:
        raise RuntimeError("registry unreadable")

    orch = _orch(claimed=0)
    orch.cron_svc = SimpleNamespace(claimed_job_ids=_broken)

    assert (await restart_admission.admit_restart(orch)).reason == restart_admission.REASON_BUSY


# -- the dashboard routes and the bind refresh ----------------------------------------


def _state(
    claimed: int, census: quiescence.Quiescence | None = None, scripts: int = 0
) -> SimpleNamespace:
    """A dashboard state with the gateway's own cron seam wired and a stub census."""
    state = SimpleNamespace(_gateway_restart_in_progress=False)
    restart_admission.wire(state, _orch(claimed, scripts=scripts))
    state._quiescence_probe = MagicMock(return_value=census or quiescence.Quiescence())
    return state


def test_the_restart_census_counts_a_claimed_run_as_running_work():
    """``GET /api/restart`` and ``POST /api/restart {"force": false}`` read this."""
    busy = updates_apply._busy_census(_state(claimed=1))

    assert busy is not None and busy.busy == 1
    body = json.loads(updates_apply._work_in_flight_response(busy, status=409).body)
    assert (body["code"], body["busy"], body["background"]) == ("work_in_flight", 1, 1)
    assert updates_apply._busy_census(_state(claimed=0)) is None


def test_a_running_script_cron_is_counted_once_by_the_census_alone():
    """A running script cron is the census's own holder; its claim adds nothing."""
    state = _state(claimed=0, census=quiescence.Quiescence(background=1), scripts=1)

    busy = updates_apply._busy_census(state)

    assert busy is not None and (busy.busy, busy.background) == (1, 1)


def test_the_restart_refusal_names_the_claimed_job():
    """The person asked whether to restart anyway sees which scheduled job would be cut."""
    state = _state(claimed=1)
    orch_cron = _cron(1)
    orch_cron.get_job = lambda _id: SimpleNamespace(name="nightly-digest")
    orch_cron.running_since = lambda _id: None
    state._restart_cron_claims = lambda: restart_admission.gate_cron_claims(
        SimpleNamespace(cron_svc=orch_cron, _running_script_ids=set())
    )

    busy = updates_apply._busy_census(state)

    assert busy is not None
    body = json.loads(updates_apply._work_in_flight_response(busy, status=409).body)
    assert [h["name"] for h in body["holders"]] == ["nightly-digest"]


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> bt.BackgroundTaskStore:
    """A job store of its own: one running job of an idle chat and one of a cron run."""
    store = bt.BackgroundTaskStore()
    monkeypatch.setattr(bt, "STORE", store)
    for session_id, key in (("s-chat", "dashboard:chat-1"), ("s-cron", "cron:nightly")):
        store.upsert(session_id, bt.BACKEND_KAS, "job-1", status=bt.STATUS_RUNNING)
        store.bind(session_id, key, None)
    return store


@pytest.mark.asyncio
@pytest.mark.usefixtures("idle_census")
async def test_every_restart_gate_counts_a_chats_background_job(
    jobs: bt.BackgroundTaskStore, monkeypatch: pytest.MonkeyPatch
):
    """The chat's turn ended, so the census reads idle, but the restart ends the job. The
    cron run's job is not a second item: its run is what the gate counts."""
    monkeypatch.setattr(work_holders, "slot_names", lambda _state: {"dashboard:chat-1": "chat-1"})
    state = _state(claimed=0)

    busy = updates_apply._busy_census(state)
    assert busy is not None
    body = json.loads(updates_apply._work_in_flight_response(busy, status=409).body)
    assert [(h["kind"], h["name"], h["count"]) for h in body["holders"]] == [
        ("background_job", "chat-1", 1)
    ]
    refused = await restart_admission.admit_restart(_orch(claimed=0))
    assert refused.reason == restart_admission.REASON_BUSY
    assert (await restart_admission.admit_restart(_orch(claimed=0), force=True)).admitted is True
    assert bind_refresh._idle(state) is False

    jobs.upsert("s-chat", bt.BACKEND_KAS, "job-1", status=bt.STATUS_COMPLETED)
    assert updates_apply._busy_census(state) is None


@pytest.mark.usefixtures("jobs")
def test_claudes_commands_count_and_a_new_runs_first_job_does_not(
    monkeypatch: pytest.MonkeyPatch,
):
    """Claude's record says ``launched`` until the end; a run's key is bound after its job."""
    monkeypatch.setattr(background_settle, "run_key", {"s-new": "cron:new"}.get)
    bt.STORE.upsert("s-new", bt.BACKEND_KAS, "job-1", status=bt.STATUS_RUNNING)
    for job in ("a", "b"):
        bt.STORE.upsert("s-claude", bt.BACKEND_CLAUDE, job, status=bt.STATUS_LAUNCHED)
    bt.STORE.bind("s-claude", "dashboard:chat-2", None)
    monkeypatch.setattr(
        work_holders, "slot_names", lambda _s: {f"dashboard:chat-{n}": f"chat-{n}" for n in (1, 2)}
    )

    holders = restart_admission.background_jobs(_orch(claimed=0))

    assert sorted(h.name for h in holders) == ["chat-1", "chat-2", "chat-2"]
    entries, more = work_holders.payload(work_holders.summarize(holders))
    assert "chat-2 background job x2 (" in work_holders.describe(entries, more)


def test_the_cron_registry_names_every_claimed_job():
    from kiro_crew.cron import CronService

    svc = SimpleNamespace(_claims={"a": object(), "b": object()})

    assert CronService.claimed_job_ids(svc) == frozenset({"a", "b"})


def test_the_bind_refresh_does_not_read_idle_over_a_claimed_run():
    assert bind_refresh._idle(_state(claimed=1)) is False
    assert bind_refresh._idle(_state(claimed=0)) is True


def _ask_request(state: SimpleNamespace, body: object = None) -> MagicMock:
    req = MagicMock()
    req.remote = "127.0.0.1"
    req.transport = None
    req.headers = {}
    req.can_read_body = body is not None
    req.json = AsyncMock(return_value=body)
    req.get = {"internal_auth": True}.get
    req.app = {"state": state}
    return req


@pytest.mark.asyncio
async def test_the_plain_idle_ask_reads_a_claimed_run_as_background_work():
    answer = json.loads(
        (await restart_gate.api_restart_when_idle(_ask_request(_state(claimed=1)))).body
    )

    assert (answer["idle"], answer["turns"], answer["background"]) == (False, 0, 1)


@pytest.mark.asyncio
@pytest.mark.usefixtures("idle_census")
async def test_the_commit_ask_over_a_claimed_run_is_busy_and_takes_no_hold():
    state = _state(claimed=1)
    try:
        answer = json.loads(
            (await restart_gate.api_restart_when_idle(_ask_request(state, {"commit": True}))).body
        )

        assert (answer["idle"], answer["background"], answer["cron_claims"]) == (
            False,
            1,
            1,
        )
        assert answer["reason"] == restart_admission.REASON_BUSY
        assert getattr(state, "_restart_commit_hold", None) is None
    finally:
        restart_gate._cancel_commit_hold(state)


# -- kirocrew restart --when-idle against a gateway that answers idle over the claim ---


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The real ``_ask_gate`` with a recorded send; the commit answer counts one claim."""
    sent: list[dict] = []
    restarts: list[int | None] = []

    def _open(req, port, timeout, *, operation):
        body = json.loads(req.data)
        sent.append(body)
        if body.get("release"):
            return _Resp(json.dumps({"released": True}).encode())
        answer = {"idle": True, "turns": 0, "background": 0}
        if body.get("commit"):
            answer["cron_claims"] = 1
        return _Resp(json.dumps(answer).encode())

    monkeypatch.setattr(idle_cli, "read_local_secret", lambda *a, **k: "")
    monkeypatch.setattr(idle_cli, "_owner_verified_secret_urlopen", _open)
    monkeypatch.setattr(idle_cli, "_now", lambda: 0.0)
    monkeypatch.setattr(idle_cli, "_sleep", lambda _secs: None)
    monkeypatch.setattr(idle_cli, "_service_scopes_running", lambda: 0)
    monkeypatch.setattr(idle_cli, "_service_active", lambda: False)
    monkeypatch.setattr(service_controller, "service_alias_holder", lambda: None)
    monkeypatch.setattr(cli_server_stop, "desktop_app_supervisor", lambda *a, **k: None)
    monkeypatch.setattr(cli_server, "_restart", restarts.append)
    return SimpleNamespace(sent=sent, restarts=restarts)


def test_an_idle_commit_answer_with_a_claimed_run_reads_busy_and_gives_the_hold_back(
    gate,
):
    verdict = idle_cli._ask_gate(18888, commit=True)

    assert (verdict.state, verdict.turns, verdict.background) == ("busy", 0, 1)
    assert gate.sent == [{"commit": True}, {"release": True}]
    assert idle_cli._ask_gate(18888).state == "idle", "the plain answer carries no claim count"


def test_restart_when_idle_does_not_restart_over_a_claimed_run(gate):
    with pytest.raises(SystemExit) as exc:
        idle_cli._restart_when_idle(18888, max_wait_secs=0)

    assert exc.value.code == idle_cli.EXIT_BUSY
    assert gate.restarts == []
    assert gate.sent == [{}, {"commit": True}, {"release": True}]
