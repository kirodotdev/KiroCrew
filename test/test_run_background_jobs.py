"""A cron run's and a sub-agent's background jobs: listed, and stopped one at a time.

``background_settle.stop_running(only=...)`` stops the one job a person names, and the
routes in ``dashboard/handlers/run_background_jobs.py`` list a live run's jobs and stop
one behind the gates of the run's own stop.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew.agent_sdk import background_settle as settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard.handlers import run_background_jobs as routes
from kiro_crew.testing.synthetic_credentials import github_classic

SID = "sid-run-jobs"
KEY = "cron:nightly"


class _Provider:
    def __init__(self) -> None:
        self.cancels: list[dict[str, Any]] = []


@pytest.fixture
def provider(monkeypatch):
    p = _Provider()

    async def _job_call(prov, method, params, timeout):
        assert prov is p and method == bt.METHOD_JOB_CANCEL
        p.cancels.append(params)
        return {"results": [{"jobId": params["jobId"], "wasRunning": True, "confirmed": True}]}

    monkeypatch.setattr(bt, "provider_jobs_on", lambda prov: prov is p)
    monkeypatch.setattr(
        bt, "provider_session", lambda prov: (SID, bt.BACKEND_KAS) if prov is p else ("", "")
    )
    monkeypatch.setattr(bt, "provider_job_call", _job_call)
    bt.STORE.upsert(SID, bt.BACKEND_KAS, "a", status=bt.STATUS_RUNNING, description="build")
    bt.STORE.upsert(SID, bt.BACKEND_KAS, "b", status=bt.STATUS_RUNNING, description="test")
    bt.STORE.upsert(SID, bt.BACKEND_KAS, "c", status=bt.STATUS_COMPLETED, description="lint")
    # Newest first is by start time: pinned, so a coarse clock cannot tie them.
    for n, job_id in enumerate("abc"):
        bt.STORE.get(SID, job_id).started_mono = float(n)
    return p


@pytest.fixture
def held(provider):
    """*provider*'s run holds ``KEY`` and its session, as ``track`` registers it."""
    settle.admit(KEY)
    settle.track(KEY, provider)
    # The fixture's jobs are this run's own (it started them after taking the session).
    with settle._LOCK:
        settle._EARLIER[KEY] = frozenset()
    yield provider
    settle._unwatch(provider)
    with settle._LOCK:
        settle._ADMITTED.pop(KEY, None)
        settle._PROVIDERS.pop(KEY, None)
        settle._EARLIER.pop(KEY, None)


# ── background_settle ──


@pytest.mark.asyncio
async def test_stop_running_with_only_stops_that_one_job(provider):
    confirmed, unconfirmed = await settle.stop_running(provider, "", reason=None, only="b")
    assert (confirmed, unconfirmed) == (["test"], [])
    assert provider.cancels == [{"jobId": "b"}]
    # The other job runs on, and nothing is recorded as Kiro Crew's own stop.
    assert bt.STORE.get(SID, "a").status == bt.STATUS_RUNNING
    assert bt.STORE.get(SID, "b").stop_reason is None


@pytest.mark.asyncio
async def test_stop_running_with_only_an_ended_job_asks_nothing(provider):
    assert await settle.stop_running(provider, "", reason=None, only="c") == ([], [])
    assert provider.cancels == []


def test_run_jobs_lists_the_held_runs_jobs_and_nothing_for_another_key(held):
    found, jobs = settle.run_jobs(KEY)
    assert found is held and [t.id for t in jobs] == ["c", "b", "a"]  # newest first
    assert settle.run_jobs("cron:other") == (None, [])


def test_a_kept_sessions_earlier_run_s_ended_jobs_are_not_the_new_runs(provider):
    """A run that takes a session an earlier run left (a continued sub-agent, a kept cron
    session) lists only what is its own: an earlier ended job is not, a running one is."""
    settle.admit(KEY)
    settle.track(KEY, provider)
    try:
        bt.STORE.upsert(SID, bt.BACKEND_KAS, "d", status=bt.STATUS_COMPLETED, description="new")
        _found, jobs = settle.run_jobs(KEY)
        assert sorted(t.id for t in jobs) == ["a", "b", "d"]
    finally:
        settle.release(KEY)


# ── the routes ──


def _request(state: Any, match: dict[str, str], method: str = "GET", app: Any = None) -> Any:
    req = make_mocked_request(method, "/x", app={"state": state}, match_info=match)
    if app is not None:
        req["app"] = app
    return req


def _json(resp: Any) -> dict:
    return json.loads(resp.body)


def _cron_state() -> Any:
    return SimpleNamespace(crons=SimpleNamespace(job_session_keys=lambda job_id: [KEY]))


@pytest.fixture
def cron_open(monkeypatch):
    """The cron pair's gates admit the caller (each is tested on its own below)."""

    async def _none(*_a: Any, **_kw: Any) -> None:
        return None

    monkeypatch.setattr(routes, "_refuse_foreign_app_job", _none)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared_route_guards.private_owner_surface_refusal", _none
    )


def test_a_cron_runs_jobs_are_listed_with_stop_only_where_one_runs(held, cron_open):
    body = _json(
        asyncio.run(routes.api_cron_background_jobs(_request(_cron_state(), {"job_id": "nightly"})))
    )
    assert body["enabled"] is True
    assert [(j["id"], j["status"], j["can_cancel"]) for j in body["jobs"]] == [
        ("c", "completed", False),
        ("b", "running", True),
        ("a", "running", True),
    ]
    # The chat panel's wire form, less the slot and the output read.
    assert all(j["slot"] == "" and j["can_read_output"] is False for j in body["jobs"])


def test_a_jobs_description_and_notice_reach_the_dashboard_redacted(held, cron_open):
    secret = github_classic()
    bt.STORE.upsert(
        SID,
        bt.BACKEND_KAS,
        "a",
        status=bt.STATUS_RUNNING,
        description=f"curl -H 'Authorization: token {secret}' https://x.example",
    )
    task = bt.STORE.get(SID, "a")
    task.notice = f"engine said {secret}"
    body = _json(
        asyncio.run(routes.api_cron_background_jobs(_request(_cron_state(), {"job_id": "nightly"})))
    )
    shown = next(j for j in body["jobs"] if j["id"] == "a")
    assert secret not in shown["description"] and shown["description"].startswith("curl")
    assert secret not in (shown["notice"] or "")


def test_a_crew_api_schedules_run_lists_and_stops_its_sessions_jobs(provider, cron_open):
    """A Crew API schedule runs as a dashboard turn on its own session: no tracked run
    holds its key, so the tab reads the live session the key names."""
    resp_key = "dashboard:resp-0f3a"
    state = SimpleNamespace(
        crons=SimpleNamespace(job_session_keys=lambda job_id: [resp_key]),
        sessions=SimpleNamespace(get_provider=lambda key: provider if key == resp_key else None),
    )
    body = _json(asyncio.run(routes.api_cron_background_jobs(_request(state, {"job_id": "n"}))))
    assert sorted(j["id"] for j in body["jobs"]) == ["a", "b", "c"]
    match = {"job_id": "n", "task_id": "a"}
    resp = asyncio.run(routes.api_cron_background_job_stop(_request(state, match, "POST")))
    assert resp.status == 202 and provider.cancels == [{"jobId": "a"}]


def test_an_untracked_cron_key_does_not_read_its_kept_session(provider, cron_open):
    """An ordinary cron key not yet tracked (registered, not yet started) or a kept
    session's next run lists nothing from the session: its earlier jobs are not its own."""
    state = SimpleNamespace(
        crons=SimpleNamespace(job_session_keys=lambda job_id: [KEY]),
        sessions=SimpleNamespace(get_provider=lambda key: provider),
    )
    body = _json(asyncio.run(routes.api_cron_background_jobs(_request(state, {"job_id": "n"}))))
    assert body["jobs"] == []


@pytest.mark.parametrize(
    "error, status",
    [
        (bt.JobCallError("refused", refused=True), 502),
        (bt.JobCallError("late", timed_out=True), 202),
        # A lost answer (the runtime died) may still have stopped it: pending, not refused.
        (bt.JobCallError("runtime died"), 202),
    ],
)
def test_a_stop_the_engine_refuses_is_an_error_and_one_it_misses_is_pending(
    held, cron_open, monkeypatch, error, status
):
    async def _fail(prov, method, params, timeout):
        raise error

    monkeypatch.setattr(bt, "provider_job_call", _fail)
    match = {"job_id": "nightly", "task_id": "a"}
    resp = asyncio.run(routes.api_cron_background_job_stop(_request(_cron_state(), match, "POST")))
    assert resp.status == status
    if status == 202:
        assert _json(resp) == {"task_id": "a", "confirmed": False}
    else:
        assert _json(resp)["code"] == "stop_refused"


def test_a_cron_jobs_stop_stops_that_job_only(held, cron_open):
    match = {"job_id": "nightly", "task_id": "a"}
    resp = asyncio.run(routes.api_cron_background_job_stop(_request(_cron_state(), match, "POST")))
    assert resp.status == 202 and _json(resp) == {"task_id": "a", "confirmed": True}
    assert held.cancels == [{"jobId": "a"}]


@pytest.mark.parametrize(("task_id", "status"), [("c", 409), ("zz", 404)])
def test_a_cron_stop_of_an_ended_or_unknown_job_asks_nothing(held, cron_open, task_id, status):
    match = {"job_id": "nightly", "task_id": task_id}
    resp = asyncio.run(routes.api_cron_background_job_stop(_request(_cron_state(), match, "POST")))
    assert resp.status == status and held.cancels == []


def test_a_dashboard_caller_who_may_not_cancel_the_run_cannot_stop_its_job(
    held, cron_open, monkeypatch
):
    """The owner check ``POST /api/crons/{id}/cancel`` runs in its body runs here too."""
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda _r: False,
    )
    match = {"job_id": "nightly", "task_id": "a"}
    req = _request(_cron_state(), match, "POST", app="")
    resp = asyncio.run(routes.api_cron_background_job_stop(req))
    assert resp.status in (401, 403) and held.cancels == []


def test_an_app_cannot_stop_a_job_of_another_apps_cron_run(held, cron_open, monkeypatch):
    async def _foreign(*_a: Any, **_kw: Any) -> web.Response:
        return web.json_response({"error": "not yours"}, status=403)

    monkeypatch.setattr(routes, "_refuse_foreign_app_job", _foreign)
    match = {"job_id": "nightly", "task_id": "a"}
    req = _request(_cron_state(), match, "POST", app="other-app")
    resp = asyncio.run(routes.api_cron_background_job_stop(req))
    assert resp.status == 403 and held.cancels == []


def _spawn_state(key: str) -> Any:
    info = SimpleNamespace(id="ab12", conversation_key=key)
    return SimpleNamespace(subagents=SimpleNamespace(get=lambda _id: info))


@pytest.fixture
def spawn_held(provider):
    key = "subagent:ab12"
    settle.admit(key)
    settle.track(key, provider)
    # The fixture's jobs are this run's own (it started them after taking the session).
    with settle._LOCK:
        settle._EARLIER[key] = frozenset()
    yield provider, key
    settle._unwatch(provider)
    with settle._LOCK:
        settle._ADMITTED.pop(key, None)
        settle._PROVIDERS.pop(key, None)
        settle._EARLIER.pop(key, None)


def _spawn_scope(monkeypatch, refusal: web.Response | None) -> None:
    async def _scope(_request: Any, **_kw: Any) -> web.Response | None:
        return refusal

    # The routes read it through the messaging facade, the one patch surface.
    monkeypatch.setattr("kiro_crew.dashboard.handlers.messaging._spawn_scope_refusal", _scope)


def test_a_sub_agents_jobs_are_listed_and_one_is_stopped(spawn_held, monkeypatch):
    provider, key = spawn_held
    _spawn_scope(monkeypatch, None)
    state = _spawn_state(key)
    body = _json(
        asyncio.run(routes.api_spawn_background_jobs(_request(state, {"agent_id": "ab12"})))
    )
    assert [j["id"] for j in body["jobs"]] == ["c", "b", "a"]
    match = {"agent_id": "ab12", "task_id": "b"}
    resp = asyncio.run(routes.api_spawn_background_job_stop(_request(state, match, "POST")))
    assert resp.status == 202 and provider.cancels == [{"jobId": "b"}]


def test_a_caller_who_may_not_stop_the_sub_agent_cannot_see_or_stop_its_jobs(
    spawn_held, monkeypatch
):
    provider, key = spawn_held
    _spawn_scope(monkeypatch, web.json_response({"code": "task_scope_denied"}, status=404))
    state = _spawn_state(key)
    listed = asyncio.run(routes.api_spawn_background_jobs(_request(state, {"agent_id": "ab12"})))
    match = {"agent_id": "ab12", "task_id": "b"}
    stopped = asyncio.run(routes.api_spawn_background_job_stop(_request(state, match, "POST")))
    assert listed.status == 404 and stopped.status == 404 and provider.cancels == []


def test_a_finished_sub_agent_runs_id_reaches_no_later_runs_jobs(spawn_held, monkeypatch):
    """A ``spawn_continue`` run holds the same conversation key under its own id."""
    provider, key = spawn_held
    _spawn_scope(monkeypatch, None)
    info = SimpleNamespace(id="ab12", conversation_key=key, done=True)
    state = SimpleNamespace(subagents=SimpleNamespace(get=lambda _id: info))
    body = _json(
        asyncio.run(routes.api_spawn_background_jobs(_request(state, {"agent_id": "ab12"})))
    )
    assert body["jobs"] == []
    match = {"agent_id": "ab12", "task_id": "b"}
    resp = asyncio.run(routes.api_spawn_background_job_stop(_request(state, match, "POST")))
    assert resp.status == 404 and provider.cancels == []


@pytest.mark.asyncio
async def test_a_sub_agent_on_its_parents_shared_runtime_lists_its_jobs():
    """A shared-runtime sub-agent runs on a bare ``AcpSessionProvider``, not an
    ``AcpProvider`` (``subagent_manager.run_start``); its run still holds its jobs."""
    from kiro_crew.acp.session_handle_agent_turns import KasJobsFrameQueue
    from kiro_crew.acp.session_provider import AcpSessionProvider

    sid, key = "sid-shared-sub", "subagent:shared1"
    provider = AcpSessionProvider.__new__(AcpSessionProvider)
    watched: list[Any] = []
    provider._handle = SimpleNamespace(
        session_id=sid, _queue=KasJobsFrameQueue(), watch_agent_turns=watched.append
    )
    provider._runtime = SimpleNamespace(acp_backend="kas")
    bt.STORE.upsert(sid, bt.BACKEND_KAS, "j1", status=bt.STATUS_RUNNING, description="sleep")
    settle.admit(key)
    try:
        assert settle.track(key, provider) is True
        assert [t.id for t in settle.run_jobs(key)[1]] == ["j1"]
        # The run reads the turn a job's end starts: its wake watch is on the session.
        assert len(watched) == 1 and callable(watched[0])
    finally:
        # Forgotten first, so the run's end has no running job to stop.
        bt.STORE.forget(sid)
        settle.release(key)


def test_the_cron_tab_reaches_no_finished_runs_kept_alive_session() -> None:
    """A finished stateless run's key stays registered for a straggler; the tab of the run
    that runs now lists and stops only its own jobs."""
    from kiro_crew.cron import CronService

    svc = CronService()
    svc._claim_run("j1", "scheduled")
    svc.register_active_session_key("j1", "cron:j1:r1")
    svc.finish_session_key("j1", "cron:j1:r1")
    svc.register_active_session_key("j1", "cron:j1:r2")
    assert svc.job_session_keys("j1") == ["cron:j1:r2"]


@pytest.mark.parametrize("dead, refused", [(False, True), (True, False)])
def test_only_the_engines_own_error_answer_counts_as_refused(dead, refused):
    from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeDead, AcpRuntimeError

    error = AcpRuntimeDead("gone") if dead else AcpRuntimeError("no such job")
    error.rpc_error = {"code": -32000, "message": "no such job"}

    class _Prov:
        async def kas_job_call(self, method, params, timeout):
            raise error

    with pytest.raises(bt.JobCallError) as caught:
        asyncio.run(bt.provider_job_call(_Prov(), bt.METHOD_JOB_CANCEL, {"jobId": "a"}, 1.0))
    assert caught.value.refused is refused and caught.value.timed_out is False


# ── a job's end the run's agent already heard, or was never told ──


@pytest.fixture
def quick_grace(monkeypatch):
    """No wait for a turn that does not come: the grace is over at the first look."""
    monkeypatch.setattr(settle, "WAKE_GRACE_SECS", 0.0)


def _notice(job: str, *, read: bool) -> None:
    """KAS sent *job*'s end into a running turn, which *read* it or ended before that."""
    bt.STORE.note_prompt_start(SID)
    bt.STORE.note_wake_notification(SID, job, f"n-{job}", buffered=True)
    if read:
        bt.STORE.note_notice_read(SID, f"n-{job}")
    bt.STORE.note_turn_end(SID, failed=not read)


@pytest.mark.asyncio
async def test_a_run_waits_for_no_turn_for_an_end_its_agent_heard(held):
    for job in ("a", "b"):
        bt.STORE.upsert(SID, bt.BACKEND_KAS, job, status=bt.STATUS_COMPLETED)
    for job in "abc":
        _notice(job, read=True)
    # The run's time is up now: it ends as idle, not on a deadline it sat out for a turn.
    assert await settle.next_wake(KEY, held, settle.awake()) == settle.IDLE
    assert settle.lost_note(KEY, held) == ""


@pytest.mark.asyncio
async def test_a_run_names_the_job_whose_end_its_agent_was_never_told(held, quick_grace):
    for job in ("a", "b"):
        bt.STORE.upsert(SID, bt.BACKEND_KAS, job, status=bt.STATUS_COMPLETED)
    for job in "ac":
        _notice(job, read=True)
    _notice("b", read=False)
    assert await settle.next_wake(KEY, held, settle.awake() + 5) == settle.IDLE
    note = settle.lost_note(KEY, held)
    assert '"test"' in note and '"build"' not in note and "told" in note


@pytest.mark.asyncio
async def test_an_end_with_no_notice_at_all_is_not_called_lost(held, quick_grace):
    for job in ("a", "b"):
        bt.STORE.upsert(SID, bt.BACKEND_KAS, job, status=bt.STATUS_COMPLETED)
    assert await settle.next_wake(KEY, held, settle.awake() + 5) == settle.IDLE
    assert settle.lost_note(KEY, held) == ""


@pytest.mark.parametrize("stopped_for", [None, bt.STOP_TRUST_EXPIRED, bt.STOP_JOB_CAP])
def test_a_failed_prompts_lost_end_is_named_though_the_run_waited_for_nothing(held, stopped_for):
    """A prompt that ends in an error reads no wake (``gateway_runtime.cron_turn``).

    A job Kiro Crew stopped while the run went on is named too: no other line says so.
    """
    if stopped_for:
        bt.STORE.mark_crew_stop(SID, "c", stopped_for, "stopped")
    _notice("c", read=False)
    note = settle.lost_note(KEY, held)
    assert '"lint"' in note and "never told" in note


@pytest.mark.asyncio
async def test_a_wake_that_started_and_failed_names_the_job_it_was_for(held):
    for job in ("a", "b"):
        bt.STORE.upsert(SID, bt.BACKEND_KAS, job, status=bt.STATUS_COMPLETED)
        _notice(job, read=True)
    # An idle session's notice opens a turn of its own.
    bt.STORE.note_wake_notification(SID, "c", "n-c")
    bt.STORE.note_wake_start(SID)
    held.agent_turn_pending = lambda: True

    async def _fails() -> str:
        bt.STORE.note_turn_end(SID, failed=True)
        raise RuntimeError("model error")

    texts, line = await settle.read_wakes(KEY, held, settle.awake() + 5, _fails, max_wakes=5)
    assert texts == [] and "model error" in line
    assert line.count('"lint"') == 1 and "never told" in line


@pytest.mark.asyncio
async def test_a_job_stopped_at_the_deadline_is_named_by_the_stop_line_alone(held, monkeypatch):
    async def _unused() -> str:
        raise AssertionError("no turn of a job is pending")

    async def _cancel(prov, method, params, timeout):
        # KAS ends the job and sends its notice before it answers.
        bt.STORE.upsert(SID, bt.BACKEND_KAS, params["jobId"], status=bt.STATUS_CANCELLED)
        bt.STORE.note_wake_notification(SID, params["jobId"], f"n-{params['jobId']}")
        return {"results": [{"jobId": params["jobId"], "confirmed": True}]}

    monkeypatch.setattr(bt, "provider_job_call", _cancel)
    _texts, line = await settle.read_wakes(KEY, held, settle.awake(), _unused, max_wakes=5)
    assert bt.STORE.unread_ends(SID)
    assert line.count('"build"') == line.count('"test"') == 1
    assert "never told" not in line


def test_an_earlier_runs_lost_end_is_not_the_next_runs(held):
    """A kept session's notices outlive the run whose prompt failed."""
    _notice("c", read=False)
    with settle._LOCK:
        settle._EARLIER[KEY] = frozenset({"c"})
    assert settle.lost_note(KEY, held) == ""
