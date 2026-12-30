"""An app's hook job: a cron job that calls the app's own ``backend.hooks.on_schedule``.

Only an app makes one, for itself, from its ``app.json`` or ``ctx.cron``; every other
create path refuses it. A run calls the hook with the schedule event for the job's
``timeout_secs`` (1-600, default 60) and cancels it past that; the cancelled hook is
a residual of its app, as every cancelled hook is. A run outside the gateway fails,
saying it runs there. Other app events keep their 30 seconds and are never cancelled.
"""

from __future__ import annotations

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from test_app_cron_manifest_resync import _run_scenario, home  # noqa: F401
from test_cron_merge_result_busy_store import _ADMITTED

import kiro_crew.apps.lifecycle as lifecycle_mod
import kiro_crew.cron as cron_mod
from kiro_crew import mcp_cron
from kiro_crew.apps import hooks_integration
from kiro_crew.apps.bridges import _register_crons, register_app_crons_with_service
from kiro_crew.apps.cron_sdk import CronSDK
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.cron import CronService
from kiro_crew.cron_service import fields as fields_mod
from kiro_crew.cron_service import model as model_mod
from kiro_crew.cron_service import schedule as schedule_mod
from kiro_crew.cron_service.fields import HOOK_JOB_APP_ONLY, build_job
from kiro_crew.cron_service.model import APP_SCHEDULE_HOOK
from kiro_crew.cron_service.service.run_execution import (
    HOOK_JOB_GATEWAY_ONLY,
    JOB_KIND_HOOK,
    job_kind,
    schedule_event,
)
from kiro_crew.cron_service.store import _CRONS_FILE
from kiro_crew.dashboard.handlers import cron as cron_handlers
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout

APP = "resync-app"  # the app the shared ``home`` fixture installs
HOOK_PATH = "backend.watch:on_schedule"
EVENT_KEYS = {"event", "job_id", "job_name", "scheduled_at", "fired_at", "run_id", "trigger"}


def _hook_cron(**extra: Any) -> dict[str, Any]:
    return {"name": "watch-check", "every": 43200, "hook": "on_schedule", **extra}


def _hook_manifest(cron: dict[str, Any], *, declare: bool = True) -> AppManifest:
    """The raw ``app.json`` an author writes, so every key the entry names is read."""
    raw: dict[str, Any] = {
        "name": APP,
        "version": "1.0.0",
        "displayName": "Resync App",
        "description": "x",
        "author": "t",
        "permissions": {"cron": True},
        "crons": [cron],
    }
    if declare:
        raw["backend"] = {"hooks": {"on_schedule": HOOK_PATH}}
    return AppManifest.from_dict(raw)


def _cron_errors(manifest: AppManifest) -> list[str]:
    return [e for e in manifest.validate() if e.startswith("cron entry") or "hook" in e]


def _job(svc: CronService):
    (job,) = [j for j in svc.list_jobs(include_disabled=True) if j.name == f"{APP}/watch-check"]
    return job


# ── The manifest entry ──


def test_a_hook_entry_with_its_hook_declared_validates() -> None:
    manifest = _hook_manifest(
        _hook_cron(enabled=False, timeout_secs=300, strict_schedule=True)  # flake-ok: manifest data
    )
    assert _cron_errors(manifest) == []
    (entry,) = manifest.crons
    assert (entry.hook, entry.to_dict()["hook"]) == ("on_schedule", "on_schedule")


def test_a_hook_entry_needs_backend_hooks_on_schedule() -> None:
    errors = _cron_errors(_hook_manifest(_hook_cron(), declare=False))
    assert errors == [
        "cron entry 'watch-check': hook 'on_schedule' needs backend.hooks.on_schedule declared"
    ]


def test_only_the_on_schedule_hook_is_a_hook_entry() -> None:
    errors = _cron_errors(_hook_manifest(_hook_cron(hook="on_startup")))
    assert errors == ["cron entry 'watch-check': hook must be \"on_schedule\""]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("agent", "app-agent"),
        ("agent_sequence", ["a", "b"]),
        ("command", "echo hi"),
        ("script", "job.py:run"),
        ("message", "do it"),
        ("env", {"A": "1"}),
        ("persistent_session", True),
        ("approval_mode", "auto"),
        ("timeout", 30),
    ],
)
def test_a_hook_entry_refuses_each_field_a_hook_cannot_carry(key: str, value: Any) -> None:
    errors = _cron_errors(_hook_manifest(_hook_cron(**{key: value})))
    assert f"cron entry 'watch-check': a hook job cannot set {key!r}" in " ".join(errors), errors


@pytest.mark.parametrize(("timeout_secs", "ok"), [(0, True), (1, True), (600, True), (601, False)])
def test_a_hook_entry_timeout_is_1_to_600(timeout_secs: int, ok: bool) -> None:
    errors = _cron_errors(_hook_manifest(_hook_cron(timeout_secs=timeout_secs)))
    assert (errors == []) is ok, errors


# ── The store's create and update gates ──


def _build(**kw: Any):
    fields = {"name": "watch", "message": "", "every_secs": 3600, "created_by": f"app:{APP}"}
    fields.update(kw)
    return build_job(hook=fields.pop("hook", APP_SCHEDULE_HOOK), **fields)


def test_a_hook_job_defaults_to_60_seconds_and_is_kind_hook() -> None:
    job = _build()
    assert (job.hook, job.timeout_secs, job_kind(job)) == ("on_schedule", 60, JOB_KIND_HOOK)


@pytest.mark.parametrize("created_by", ["", "U123", "app:"])
def test_only_an_app_makes_a_hook_job(created_by: str) -> None:
    with pytest.raises(ValueError, match="made by that app"):
        _build(created_by=created_by)


@pytest.mark.parametrize(
    "kw",
    [
        {"hook": "on_startup"},
        {"message": "x"},
        {"agent_id": "a"},
        {"agent_sequence": ["a", "b"]},
        {"command": "echo hi"},
        {"env": {"A": "1"}},
        {"persistent_session": False},
        {"approval_mode": "auto"},
        {"timeout": 30},
        {"timeout_secs": 601},
        {"every_secs": None, "at_ts": 2_000_000_000.0, "delete_after_run": True},
    ],
)
def test_the_store_refuses_a_hook_job_it_cannot_run(kw: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        _build(**kw)


@pytest.mark.parametrize(
    "kw",
    [
        {"message": "new"},
        {"agent_id": "a"},
        {"approval_mode": "auto"},
        {"timeout": 30},
        {"timeout_secs": 601},
        {"persistent_session": False},
        {"hook": ""},
        {"env": {"A": "1"}},
        {"command": "echo hi"},
        {"script": "job.py:run"},
        {"agent_sequence": ["a", "b"]},
    ],
)
def test_an_update_cannot_give_a_hook_job_what_it_cannot_carry(kw: dict[str, Any]) -> None:
    job = _build()
    with pytest.raises(ValueError):
        fields_mod.apply_job_update(job, dict(kw), None)
    assert (job.message, job.timeout_secs, job.hook) == ("", 60, "on_schedule")


def test_an_agent_job_cannot_be_changed_into_a_hook_job() -> None:
    job = build_job("plain", "hi", every_secs=3600)
    with pytest.raises(ValueError, match="cannot change"):
        fields_mod.apply_job_update(job, {"hook": APP_SCHEDULE_HOOK, "name": "changed"}, None)
    assert (job.name, job.hook) == ("plain", "")


def test_import_pauses_a_hook_job_and_reports_its_name(tmp_path) -> None:
    from kiro_crew.portability_vetting import _sanitize_imported_crons

    svc = CronService(base_dir=tmp_path)
    job = svc.add_job("watch", "", every_secs=3600, created_by=f"app:{APP}", hook="on_schedule")
    assert _sanitize_imported_crons(tmp_path / _CRONS_FILE) == ([], [job.name], [])
    stored = CronService(base_dir=tmp_path).get_job(job.id)
    assert (stored.enabled, stored.user_paused, stored.user_pause_requested) == (False, True, True)


def test_an_update_moves_a_hook_jobs_schedule_and_timeout() -> None:
    job = _build()
    fields_mod.apply_job_update(
        job, {"cron_expr": "0 19 * * *", "timezone": "America/New_York", "timeout_secs": 180}, None
    )
    assert (job.schedule.kind, job.timezone, job.timeout_secs) == ("cron", "America/New_York", 180)


def test_the_hook_survives_a_store_round_trip(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job("watch", "", every_secs=3600, created_by=f"app:{APP}", hook="on_schedule")
    assert CronService(base_dir=tmp_path).get_job(job.id).hook == "on_schedule"
    other = svc.add_job("plain", "hello", every_secs=3600)
    raw = json.loads((tmp_path / _CRONS_FILE).read_text(encoding="utf-8"))
    assert "hook" not in next(j for j in raw["jobs"] if j["id"] == other.id)


# ── Every create path but the app's refuses one ──


@pytest.mark.usefixtures("named_cron_caller")
def test_the_cron_add_tool_refuses_a_hook_job(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.delenv("KIROCREW_CHANNEL_ID", raising=False)
    answer = mcp_cron._call_tool_locally(
        "cron_add", {"name": "job", "message": "", "every": 3600, "hook": "on_schedule"}
    )
    # The tool's schema names no such field, so the call is refused before it runs.
    assert answer.startswith("Error: hook: unknown field for tool 'cron_add'"), answer
    assert CronService(base_dir=tmp_path).list_jobs(include_disabled=True) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("app_claim", ["", APP])
async def test_post_api_crons_refuses_a_hook_job(tmp_path, monkeypatch, app_claim: str) -> None:
    svc = CronService(base_dir=tmp_path)
    app = web.Application()
    app["state"] = SimpleNamespace(crons=svc, push_refresh=MagicMock())
    request = make_mocked_request("POST", "/api/crons", app=app)
    request["app"] = app_claim
    body = {"name": "job", "message": "", "every": 3600, "hook": "on_schedule"}
    monkeypatch.setattr(cron_handlers, "read_bounded_json", AsyncMock(return_value=(body, None)))
    from kiro_crew.dashboard.handlers import _shared

    monkeypatch.setattr(_shared, "require_owner_dashboard_request", AsyncMock(return_value=None))
    response = await cron_handlers.api_crons_create(request)
    assert response.status == 400
    assert json.loads(response.text) == {"error": HOOK_JOB_APP_ONLY, "code": "hook_job_app_only"}
    assert svc.list_jobs(include_disabled=True) == []


def test_the_cli_has_no_way_to_ask_for_a_hook_job() -> None:
    from kiro_crew.cli_commands_cron import CRON_ADD_SCHEMA

    assert "hook" not in {spec.name for spec in CRON_ADD_SCHEMA.fields}


@pytest.mark.asyncio
async def test_ctx_cron_makes_a_hook_job_for_its_own_app(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    sdk = CronSDK(APP, svc)
    job = await sdk.add_job_if_absent_async(
        "evening",
        "",
        cron_expr="0 19 * * *",
        hook="on_schedule",
        timeout_secs=180,  # flake-ok: stored SDK input, not a wait
        enabled=False,
        strict_schedule=True,
    )
    assert (job.created_by, job.hook, job.timeout_secs, job.enabled) == (
        f"app:{APP}",
        "on_schedule",
        180,
        False,
    )
    assert await sdk.set_enabled_async(job.id, True)
    (listed,) = await sdk.list_jobs_async(include_disabled=True)
    assert listed.enabled is True
    with pytest.raises(ValueError, match="cannot set 'agent'"):
        await sdk.add_job_async("bad", "", every_secs=3600, hook="on_schedule", agent="a")


# ── The hook's own run: timeout and cancel ──


HOOKED = {
    "name": APP,
    "enabled": True,
    "manifest": {"backend": {"hooks": {"on_schedule": HOOK_PATH}}},
}


@pytest.fixture
def dispatch(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """A real dispatcher; the hook callable and its context stood in."""
    d = SimpleNamespace(calls=[], enabled=True, denied="", hook=None)
    dispatcher = lifecycle_mod.LifecycleDispatcher()

    async def prepare(_info: Any, *, phase: str) -> Any:
        return SimpleNamespace(job=None)

    monkeypatch.setattr(dispatcher, "_prepare_context", prepare)
    monkeypatch.setattr(lifecycle_mod, "loaded_callable", lambda app, path: d.hook)
    monkeypatch.setattr(hooks_integration, "_lifecycle_dispatcher", dispatcher)
    monkeypatch.setattr(hooks_integration, "_loaded_hook_signatures", {APP: ("v",)})
    monkeypatch.setattr(hooks_integration, "hook_enable_denied", lambda _app: d.denied)
    monkeypatch.setattr(
        hooks_integration, "get_app", lambda name: {**HOOKED, "name": name, "enabled": d.enabled}
    )
    d.dispatcher = dispatcher
    yield d
    lifecycle_mod._DETACHED_HOOK_TASKS.pop(APP, None)
    lifecycle_mod._DETACHED_HOOK_RESIDUALS.discard(APP)


def _hook_job(timeout_secs: int = 60) -> SimpleNamespace:
    return SimpleNamespace(id="j-0", hook="on_schedule", timeout_secs=timeout_secs)


def _owned() -> set:
    return set(lifecycle_mod._DETACHED_HOOK_TASKS.get(APP, ()))


@pytest.mark.asyncio
async def test_a_hook_that_returns_succeeds_with_the_event(dispatch) -> None:
    async def on_schedule(ctx: Any, event: dict) -> None:
        dispatch.calls.append(event)

    dispatch.hook = on_schedule
    assert await hooks_integration.run_schedule_hook(APP, _hook_job(), {"event": "schedule"}) == ""
    assert dispatch.calls == [{"event": "schedule"}]


@pytest.mark.asyncio
async def test_a_hook_that_raises_fails_the_run(dispatch) -> None:
    async def on_schedule(ctx: Any, event: dict) -> None:
        raise RuntimeError("boom")

    dispatch.hook = on_schedule
    error = await hooks_integration.run_schedule_hook(APP, _hook_job(), {})
    assert error == hooks_integration.SCHEDULE_HOOK_FAILED
    assert APP not in lifecycle_mod._DETACHED_HOOK_RESIDUALS


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["disabled", "untrusted"])
async def test_a_disabled_or_untrusted_app_fails_the_run_and_its_hook_is_not_called(
    dispatch, state: str
) -> None:
    async def on_schedule(ctx: Any, event: dict) -> None:
        dispatch.calls.append(event)

    dispatch.hook = on_schedule
    if state == "disabled":
        dispatch.enabled = False
    else:
        dispatch.denied = "trust withdrawn"
    error = await hooks_integration.run_schedule_hook(APP, _hook_job(), {})
    assert error == hooks_integration.SCHEDULE_HOOK_FAILED
    assert dispatch.calls == []


@pytest.mark.asyncio
async def test_dispatch_cancels_a_hook_past_its_timeout(dispatch) -> None:
    stopped = asyncio.Event()

    async def hook(ctx, event):
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    dispatch.hook = hook
    assert not await hooks_integration.dispatch_app_event(APP, "on_schedule", {}, timeout=0)
    await await_until(stopped, what="hook cancellation")
    assert dispatch.dispatcher.startup_hooks_running(APP)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_waiter", [False, True])
async def test_a_hook_that_swallows_cancellation_is_still_a_residual(
    dispatch, cancel_waiter
) -> None:
    started = asyncio.Event()

    async def hook(ctx, event):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return

    dispatch.hook = hook
    task = await dispatch.dispatcher.start_event(HOOKED, "on_schedule", {}, run_key="job")
    await await_until(started, what="hook entry")
    if cancel_waiter:
        entered = asyncio.Event()

        async def wait():
            entered.set()
            return await dispatch.dispatcher.finish_event(
                APP, "on_schedule", HOOK_PATH, task, timeout=default_timeout()
            )

        waiter = asyncio.create_task(wait())
        await await_until(entered, what="hook waiter entry")
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
    else:
        assert not await dispatch.dispatcher.finish_event(
            APP, "on_schedule", HOOK_PATH, task, timeout=0
        )
    assert APP in lifecycle_mod._DETACHED_HOOK_RESIDUALS
    await await_until(task, what="hook swallowing cancellation")
    assert not task.cancelled()
    await async_wait_until(lambda: (APP, "job") not in lifecycle_mod._EVENT_RUNS)


@pytest.mark.asyncio
async def test_hook_deadline_rearms_for_the_awake_time_left(dispatch, monkeypatch) -> None:
    release = asyncio.Event()
    task = asyncio.create_task(release.wait())
    clock = iter([100, 102, 103])
    monkeypatch.setattr(lifecycle_mod.platform_compat, "awake_now", lambda: next(clock))
    waits = []
    real_wait = asyncio.wait

    async def after_sleep(tasks, *, timeout):
        waits.append(timeout)
        if len(waits) == 1:
            return set(), tasks
        release.set()
        return await real_wait(tasks)

    with patch.object(lifecycle_mod.asyncio, "wait", after_sleep):
        assert await dispatch.dispatcher.finish_event(
            APP, "on_schedule", HOOK_PATH, task, timeout=10  # flake-ok: simulated timer
        )
    assert waits == [10, 8]
    assert APP not in lifecycle_mod._DETACHED_HOOK_RESIDUALS


@pytest.mark.asyncio
async def test_other_app_events_keep_30_seconds_and_are_not_cancelled(
    dispatch, monkeypatch
) -> None:
    assert lifecycle_mod._HOOK_TIMEOUT_SEC == 30.0
    monkeypatch.setattr(lifecycle_mod, "_HOOK_TIMEOUT_SEC", 0)
    release = asyncio.Event()

    async def on_schedule(ctx: Any, event: dict) -> None:
        await release.wait()

    dispatch.hook = on_schedule
    assert await hooks_integration.dispatch_app_event(APP, "on_schedule", {}) is False
    (task,) = _owned()
    assert not task.done(), "an event without a timeout was cancelled"
    release.set()
    await async_wait_until(task.done, describe=lambda: "the released hook never ended")
    assert not task.cancelled()
    assert APP not in lifecycle_mod._DETACHED_HOOK_RESIDUALS


# ── The scheduler's run of a hook job ──


async def _service(tmp_path) -> CronService:
    """A started service whose timer fires only when the test ticks it."""
    svc = CronService(base_dir=tmp_path)
    await svc.start()
    svc._arm_timer = lambda: None  # type: ignore[method-assign]
    task, svc._timer_task = svc._timer_task, None
    if task is not None:
        task.cancel()
    return svc


async def _add(svc: CronService, **kw: Any):
    return await CronSDK(APP, svc).add_job_if_absent_async(
        "watch", "", every_secs=3600, hook="on_schedule", strict_schedule=True, **kw
    )


@pytest.mark.asyncio
async def test_a_run_outside_the_gateway_fails_saying_it_runs_there(tmp_path) -> None:
    svc = await _service(tmp_path)
    try:
        job = await _add(svc)
        await svc.run_job(job.id)
    finally:
        await svc.stop()
    stored = CronService(base_dir=tmp_path).get_job(job.id)
    assert (stored.last_status, stored.last_error) == ("error", HOOK_JOB_GATEWAY_ONLY)
    assert stored.consecutive_failures == 1


@pytest.mark.asyncio
async def test_a_manual_run_hands_the_hook_the_schedule_event(tmp_path) -> None:
    events: list[dict] = []
    svc = await _service(tmp_path)

    async def runner(job: Any, event: dict) -> None:
        events.append(event)

    svc.set_app_hook_runner(runner)
    try:
        job = await _add(svc)
        await svc.run_job(job.id)
    finally:
        await svc.stop()
    (event,) = events
    assert set(event) == EVENT_KEYS
    assert (event["event"], event["job_id"], event["job_name"], event["trigger"]) == (
        "schedule",
        job.id,
        "watch",
        "manual",
    )
    assert event["scheduled_at"].endswith("Z") and event["fired_at"].endswith("Z")
    assert event["run_id"]
    stored = CronService(base_dir=tmp_path).get_job(job.id)
    assert stored.last_status == "ok"
    assert not stored.last_result, "a hook job's run delivers nothing"


def test_a_scheduled_runs_event_says_schedule() -> None:
    job = _build()
    claim = SimpleNamespace(trigger="scheduled", claimed_at=1_700_000_000.0, marker_run="r1")
    event = schedule_event(job, claim)  # type: ignore[arg-type]
    assert (event["trigger"], event["scheduled_at"], event["run_id"]) == (
        "schedule",
        "2023-11-14T22:13:20Z",
        "r1",
    )


def test_a_hook_jobs_deadline_leaves_its_hook_the_timeout() -> None:
    from kiro_crew.cron_service.execution import HOOK_RUN_ALLOWANCE_SECS, _hook_run_allowance

    assert _hook_run_allowance(_build()) == HOOK_RUN_ALLOWANCE_SECS
    assert _hook_run_allowance(build_job("plain", "hi", every_secs=3600)) == 0


@pytest.mark.asyncio
async def test_a_paused_hook_job_does_not_fire_and_a_resume_fires_it(tmp_path, monkeypatch) -> None:
    clock = ManualClock(1_700_000_000.0)
    for module in (cron_mod, schedule_mod, fields_mod, model_mod):
        clock.install(monkeypatch, module)
    triggers: list[str] = []

    async def runner(job: Any, event: dict) -> None:
        triggers.append(event["trigger"])

    svc = await _service(tmp_path)
    svc.set_app_hook_runner(runner)

    async def tick() -> None:
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await svc._on_timer()
        tasks = [c.task for c in svc._claims.values() if c.task is not None]
        if tasks:
            await await_until(asyncio.gather(*tasks), what="the runs the tick started")

    try:
        job = await _add(svc, enabled=False)
        clock.advance(7200)
        await tick()
        assert triggers == []
        assert await CronSDK(APP, svc).set_enabled_async(job.id, True)
        clock.advance(7200)
        await tick()
    finally:
        await svc.stop()
    assert triggers == ["schedule"]


def test_an_owner_pause_survives_an_app_update(home) -> None:  # noqa: F811
    async def scenario(svc):
        _register_crons(APP, _hook_manifest(_hook_cron()))
        await register_app_crons_with_service(APP, svc)
        job = _job(svc)
        assert job.hook == "on_schedule" and job.enabled is True
        assert await svc.enable_job_async(job.id, False)
        _register_crons(
            APP,
            _hook_manifest(_hook_cron(every=21600, timeout_secs=300)),  # flake-ok: manifest data
        )
        await register_app_crons_with_service(APP, svc)
        return _job(svc)

    job = _run_scenario(home, scenario)
    assert (job.schedule.every_secs, job.timeout_secs) == (21600, 300)
    assert (job.enabled, job.user_paused) == (False, True)


def test_a_hook_entry_shipped_paused_registers_paused(home) -> None:  # noqa: F811
    async def scenario(svc):
        _register_crons(APP, _hook_manifest(_hook_cron(enabled=False)))
        await register_app_crons_with_service(APP, svc)
        return _job(svc)

    job = _run_scenario(home, scenario)
    assert (job.hook, job.enabled, job.timeout_secs, job.created_by) == (
        "on_schedule",
        False,
        60,
        f"app:{APP}",
    )


# ── A job's runs never overlap, and the fire-time gate ──


@pytest.mark.asyncio
async def test_a_jobs_next_run_waits_for_a_sync_hook_still_in_its_thread(dispatch) -> None:
    release = threading.Event()
    entered = threading.Event()
    calls = []

    def hook(ctx, event):
        calls.append(event)
        entered.set()
        release.wait()

    dispatch.hook = hook
    job = _hook_job()
    task = await dispatch.dispatcher.start_event(
        HOOKED, "on_schedule", {}, offload_sync=True, run_key=job.id
    )
    try:
        await async_wait_until(entered.is_set, describe=lambda: "worker did not start")
        assert not await dispatch.dispatcher.finish_event(
            APP, "on_schedule", HOOK_PATH, task, timeout=0
        )
        await async_wait_until(task.done)
        assert APP in lifecycle_mod._DETACHED_HOOK_RESIDUALS
        assert (
            await hooks_integration.run_schedule_hook(APP, job, {})
            == hooks_integration.SCHEDULE_HOOK_STILL_RUNNING
        )
        assert calls == [{}]
    finally:
        release.set()
    await async_wait_until(lambda: (APP, job.id) not in lifecycle_mod._EVENT_RUNS)


@pytest.mark.asyncio
async def test_cancelling_a_queued_worker_releases_the_run_key(dispatch, monkeypatch) -> None:
    release = threading.Event()
    submitted = asyncio.Event()
    loop = asyncio.get_running_loop()
    real_submit = loop.run_in_executor
    dispatch.hook = MagicMock()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(release.wait)

        def submit(_executor, fn):
            future = real_submit(pool, fn)
            submitted.set()
            return future

        try:
            with monkeypatch.context() as m:
                m.setattr(loop, "run_in_executor", submit)
                task = await dispatch.dispatcher.start_event(
                    HOOKED, "on_schedule", {}, offload_sync=True, run_key="queued"
                )
                await await_until(submitted, what="queued hook submission")
            assert not await dispatch.dispatcher.finish_event(
                APP, "on_schedule", HOOK_PATH, task, timeout=0
            )
            await async_wait_until(lambda: (APP, "queued") not in lifecycle_mod._EVENT_RUNS)
        finally:
            release.set()
    dispatch.hook.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(("gate", "called"), [("Error: cron is off", False), ("", True)])
async def test_the_gateways_hook_runner_passes_the_fire_time_gate(gate: str, called: bool) -> None:
    from slack_gateway_cron_exec_coverage_helpers import (
        _cron_cb,
        _cron_service_double,
        _make_orchestrator,
    )

    orch = _make_orchestrator()
    orch._alert_cron_failure = AsyncMock()
    service = _cron_service_double()
    job = _build()
    hook = AsyncMock(return_value="")
    audit = MagicMock()
    async with _cron_cb(orch, svc=service, gate_reason=gate, sel_obj=audit):
        (runner,) = service.set_app_hook_runner.call_args.args
        with patch.object(hooks_integration, "run_schedule_hook", hook):
            await runner(job, {"event": "schedule"})
    assert hook.await_count == (1 if called else 0)
    assert (job.last_status == "error") is not called
    assert job.fire_time_denied is not called
    if not called:
        audit.log_tool_invocation.assert_called_with(
            session_key=f"cron:{job.id}",
            tool_name="cron_hook_dispatch",
            tool_kind="cron_hook",
            outcome="denied",
        )


def test_leaving_the_hook_registers_an_enabled_agent_job(home, caplog) -> None:  # noqa: F811
    async def scenario(svc):
        _register_crons(APP, _hook_manifest(_hook_cron()))
        await register_app_crons_with_service(APP, svc)
        old_id = _job(svc).id
        agent_entry = {
            "name": "watch-check",
            "every": 21600,  # flake-ok: manifest data
            "timeout_secs": 900,  # flake-ok: manifest data
            "message": "digest the inbox",
            "agent": "app-agent",
        }
        _register_crons(APP, _hook_manifest(agent_entry, declare=False))
        assert await register_app_crons_with_service(APP, svc) == [f"{APP}/watch-check"]
        new_id = _job(svc).id
        assert await register_app_crons_with_service(APP, svc) == []
        assert _job(svc).id == new_id
        return old_id, _job(svc)

    old_id, job = _run_scenario(home, scenario)
    assert job.id != old_id
    assert (job.hook, job.message, job.agent_id) == ("", "digest the inbox", "app-agent")
    assert (job.schedule.every_secs, job.timeout_secs) == (21600, 900)
    assert job.enabled is True
    assert "failed to register cron" not in caplog.text


@pytest.mark.parametrize("unstamped", [False, True], ids=["stamped", "legacy"])
def test_reload_to_a_hook_preserves_the_owner_pause(home, unstamped) -> None:  # noqa: F811
    from kiro_crew.apps.bridges import retire_app_crons_for_reload

    async def scenario(svc):
        entry = {"name": "watch-check", "every": 43200, "agent": "app-agent", "message": "digest"}
        _register_crons(APP, _hook_manifest(entry))
        await register_app_crons_with_service(APP, svc)
        job_id = _job(svc).id
        assert await svc.enable_job_async(job_id, False)
        if unstamped:
            assert await svc.update_job_async(job_id, app_manifest_digest="")

        _register_crons(APP, _hook_manifest(_hook_cron()))
        assert await retire_app_crons_for_reload(APP, svc) == 0
        await register_app_crons_with_service(APP, svc)
        return job_id, _job(svc)

    job_id, job = _run_scenario(home, scenario)
    assert job.id != job_id
    assert job.hook == "on_schedule"
    assert job.enabled is False
    assert job.user_paused is True


def test_a_refused_kind_change_keeps_the_paused_hook_job(home) -> None:  # noqa: F811
    from kiro_crew.cron_service.identity import APP_JOB_NEEDS_AGENT

    async def scenario(svc):
        _register_crons(APP, _hook_manifest(_hook_cron()))
        await register_app_crons_with_service(APP, svc)
        job_id = _job(svc).id
        assert await svc.enable_job_async(job_id, False)
        no_agent = {"name": "watch-check", "every": 21600, "message": "digest the inbox"}
        _register_crons(APP, _hook_manifest(no_agent, declare=False))
        refused: list[str] = []
        assert await register_app_crons_with_service(APP, svc, refused) == []
        return job_id, _job(svc), refused

    job_id, job, refused = _run_scenario(home, scenario)
    assert (job.id, job.hook) == (job_id, "on_schedule")
    assert (job.enabled, job.user_paused) == (False, True)
    assert refused == [f"cron '{APP}/watch-check' was not updated: {APP_JOB_NEEDS_AGENT}"]
