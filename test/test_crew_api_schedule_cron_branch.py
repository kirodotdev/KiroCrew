"""The gateway's cron callback hands a Crew API schedule to its own run path.

The callback is the real one ``_init_cron`` builds, through the harness of
``test_cron_host_sign_in_hold``: only the fire-time gate's pool and the generic turn
(session acquire, stream) are stand-ins. ``crew_api_schedule_runs.fire`` is replaced, so
these tests show which jobs reach it and which gates run first; what a run does is
``test_crew_api_schedules``'s.
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from cron_gateway_integration_helpers import _make_gw_for_llm, _make_llm_job
from routing_matrix import routing_matrix  # noqa: F401 -- each test runs under every routing row
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_schedules import (  # noqa: F401
    ASK,
    BOT,
    GRANT,
    _call,
    _create,
    _item,
    _settled,
    client,
    grants,
)
from test_cron_host_sign_in_hold import (  # noqa: F401
    _EXPIRED,
    _fire,
    _gateway_callback,
    _Identity,
    install_identity,
)

from kiro_crew.cron import CronService
from kiro_crew.cron_service.execution import run_parks_one_shot
from kiro_crew.dashboard import crew_api_schedule_runs as runs
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.crew_api_schedules import served
from kiro_crew.slack import gateway
from kiro_crew.testing.wait import async_wait_until, default_timeout, finished


async def _execute(gw, job, tmp_path) -> None:
    service = CronService(base_dir=tmp_path)
    async with _gateway_callback(gw) as (on_job, _stream, _command):
        service._on_job = on_job
        await service._execute(job)


async def _drain(schedule_runs) -> None:
    # A grant read that finds the grant ended starts the removal from its own task.
    while schedule_runs._tasks:
        await finished(asyncio.gather(*schedule_runs._tasks), "the grant read and its removal")


@pytest.mark.asyncio
async def test_a_schedule_of_the_crew_api_runs_as_its_own_turn() -> None:
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag("grt_0123456789abcdef")
    fire = AsyncMock(return_value="Done.")
    with patch.object(runs, "fire", fire):
        result, stream, _ = await _fire(gw, job)
    assert result == "Done."
    fire.assert_awaited_once_with(gw.dashboard_state, job, gw.cron_svc)
    # The generic cron turn did not run.
    gw.sessions.get_or_create.assert_not_awaited()
    stream.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_schedule_turn_tells_the_owner_and_a_skip_does_not() -> None:
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    gw._alert_cron_failure = AsyncMock(return_value=True)

    async def failed(_state, job, _svc):
        job.last_status, job.last_error = "error", "the engine failed"
        job.record_failure()

    with patch.object(runs, "fire", failed):
        result, _, _ = await _fire(gw, job)
    assert result is None
    gw._alert_cron_failure.assert_awaited_once_with(job, "the engine failed", uncounted=False)

    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    gw._alert_cron_failure = AsyncMock(return_value=True)
    with patch.object(runs, "fire", AsyncMock(return_value=runs.GRANT_PAUSED_SKIP)):
        await _fire(gw, job)
    gw._alert_cron_failure.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("cannot_clear", [True, False])
async def test_an_uncounted_refusal_tells_the_owner_only_with_refusal_cannot_clear_set(
    cannot_clear: bool,
) -> None:
    # A refusal before dispatch that counted no failure and was not busy (a 500 or 503,
    # or a one-shot's deleted conversation) sets ``refusal_cannot_clear`` and tells its
    # owner; a busy conversation clears on a retry and tells nothing. The callback counts
    # no failure.
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    gw._alert_cron_failure = AsyncMock(return_value=True)

    async def refused(_state, job, _svc):
        job.last_status, job.last_error = "error", "no such conversation"
        job.run_never_started, job.refusal_cannot_clear = True, cannot_clear

    with patch.object(runs, "fire", refused):
        result, _, _ = await _fire(gw, job)
    assert (result, job.consecutive_failures) == (None, 0)
    if cannot_clear:
        gw._alert_cron_failure.assert_awaited_once_with(job, "no such conversation", uncounted=True)
    else:
        gw._alert_cron_failure.assert_not_awaited()


@pytest.mark.asyncio
async def test_any_other_job_keeps_the_generic_turn() -> None:
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = "app:notely"
    fire = AsyncMock(return_value="Done.")
    with patch.object(runs, "fire", fire):
        await _fire(gw, job)
    fire.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_expired_host_sign_in_holds_a_schedule_too(
    install_identity, tmp_path  # noqa: F811
) -> None:
    install_identity(_Identity(_EXPIRED))
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    job.crew_api_response = "resp_old"
    job.crew_api_run_at = 1234.0
    job.crew_api_status = job.last_status = "ok"
    previous = served(job)["last_run"]
    assert previous == {"at": 1234, "status": "ok", "response": "resp_old"}
    fire = AsyncMock(return_value="Done.")
    with patch.object(runs, "fire", fire):
        await _execute(gw, job, tmp_path)
    fire.assert_not_awaited()
    assert served(job)["last_run"] == previous
    # A run that never started, not a skip: its history row reads why.
    assert job.run_never_started and not job.run_skipped


@pytest.mark.asyncio
async def test_a_fire_time_refusal_clears_the_previous_response(tmp_path) -> None:
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    job.crew_api_response = "resp_old"
    job.crew_api_run_at = 1234.0
    job.crew_api_status = job.last_status = "ok"
    previous = served(job)["last_run"]
    assert previous == {"at": 1234, "status": "ok", "response": "resp_old"}
    fire = AsyncMock(return_value="Done.")
    with (
        patch.object(runs, "fire", fire),
        patch(
            "kiro_crew.slack.gateway._await_cron_fire_time_gate",
            AsyncMock(return_value=("refused", False)),
        ),
    ):
        await _execute(gw, job, tmp_path)
    fire.assert_not_awaited()
    assert job.crew_api_response == ""
    assert job.crew_api_run_at > previous["at"]
    assert served(job)["last_run"] == {"at": int(job.crew_api_run_at), "status": "error"}


@pytest.mark.asyncio
async def test_a_fire_time_refusal_of_a_manual_run_names_no_response(tmp_path) -> None:
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    job.crew_api_response = "resp_old"
    schedule_runs = runs.ScheduleRuns(store=MagicMock(), conversations=MagicMock())
    setattr(gw.dashboard_state, runs.RUNS_ATTR, schedule_runs)
    promised = schedule_runs.expect(job.id)
    fire = AsyncMock(return_value="Done.")
    with (
        patch.object(runs, "fire", fire),
        patch(
            "kiro_crew.slack.gateway._await_cron_fire_time_gate",
            AsyncMock(return_value=("refused", False)),
        ),
    ):
        await _execute(gw, job, tmp_path)
    fire.assert_not_awaited()
    # No Response exists under the promised id yet, so last_run names none.
    assert served(job)["last_run"] == {"at": int(job.crew_api_run_at), "status": "error"}
    # Left for the route's settle, which keeps the failed Response under it.
    assert schedule_runs.promised == {job.id: promised}


@pytest.mark.asyncio
async def test_a_fire_time_refusal_writes_a_denied_audit_row(tmp_path) -> None:
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    service = CronService(base_dir=tmp_path)
    with (
        patch.object(runs, "fire", AsyncMock(return_value="Done.")),
        patch(
            "kiro_crew.slack.gateway._await_cron_fire_time_gate",
            AsyncMock(return_value=("refused", False)),
        ),
    ):
        async with _gateway_callback(gw) as (on_job, _stream, _command):
            # The harness stands in the gateway's SEL; this test reads what it got.
            audit = gateway.sel.return_value
            service._on_job = on_job
            await service._execute(job)
    denied = [
        c.kwargs
        for c in audit.log_tool_invocation.call_args_list
        if c.kwargs.get("tool_name") == "cron_message_dispatch"
    ]
    assert denied == [
        {
            "session_key": f"cron:{job.id}",
            "tool_name": "cron_message_dispatch",
            "tool_kind": "cron_message",
            "outcome": "denied",
        }
    ]


@pytest.mark.asyncio
async def test_a_paused_bot_preserves_the_last_completed_run(tmp_path) -> None:
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    job.crew_api_response = "resp_old"
    job.crew_api_run_at = 1234.0
    job.crew_api_status = job.last_status = "ok"
    previous = served(job)["last_run"]
    assert previous == {"at": 1234, "status": "ok", "response": "resp_old"}
    fire = AsyncMock(return_value="Done.")
    with (
        patch.object(runs, "fire", fire),
        patch(
            "kiro_crew.slack.gateway._skips_for_paused_bot",
            AsyncMock(return_value=True),
        ),
    ):
        await _execute(gw, job, tmp_path)
    fire.assert_not_awaited()
    assert job.run_skipped
    assert served(job)["last_run"] == previous


#: Every await and early return of the cron callback's Crew API branch, and how it ends.
_BRANCH_EXITS = [
    ("gate", "starved"),
    ("gate", "denied"),
    ("gate", "raised"),
    ("gate", "cancelled"),
    ("deny notice", "raised"),
    ("deny notice", "cancelled"),
    ("sign-in probe", "raised"),
    ("sign-in probe", "cancelled"),
    ("sign-in notice", "returned"),
    ("sign-in notice", "raised"),
    ("sign-in notice", "cancelled"),
    ("paused-Bot lookup", "returned"),
    ("paused-Bot lookup", "raised"),
    ("paused-Bot lookup", "cancelled"),
    ("hand-over", "returned"),
    ("hand-over", "raised"),
    ("hand-over", "cancelled"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("grant", ["ended", "paused", "refused", "working", "owner"])
@pytest.mark.parametrize("point, end", _BRANCH_EXITS, ids=[" ".join(row) for row in _BRANCH_EXITS])
async def test_every_exit_before_the_hand_over_removes_an_ended_grants_schedule(
    grants, point, end, grant  # noqa: F811
) -> None:
    # Without the removal the stopped schedule stays: a one-shot parks or retries.
    from kiro_crew import bot_pause

    gw, job = _make_gw_for_llm(), _make_llm_job(agent_id=BOT)
    job.created_by = runs.owner_tag(None if grant == "owner" else GRANT)
    if grant == "ended":
        del grants.rows[GRANT]  # the app gave up its own access
    elif grant == "paused":
        grants.rows[GRANT]["status"] = la.PAUSED
    elif grant == "refused":
        grants.rows[GRANT]["scopes"] = []
    judged = grants.grant = Mock(wraps=grants.grant)
    schedule_runs = runs.ScheduleRuns(store=MagicMock(), conversations=MagicMock())
    setattr(gw.dashboard_state, runs.RUNS_ATTR, schedule_runs)
    crons = gw.dashboard_state.crons = MagicMock()
    crons.is_running = MagicMock(return_value=False)
    crons.remove_job_async = AsyncMock(return_value=True)
    stop = {"raised": RuntimeError, "cancelled": asyncio.CancelledError}.get(end)

    def ending(value):
        return AsyncMock(return_value=value) if stop is None else AsyncMock(side_effect=stop)

    gate = "kiro_crew.slack.gateway._await_cron_fire_time_gate"
    probe = "kiro_crew.preflight.expired_host_credential"
    paused = "kiro_crew.slack.gateway._skips_for_paused_bot"
    denied = ("refused", False)
    # The await each row reaches, as it ends there or as the step before its notice.
    target, stand_in = {
        "gate": (gate, ending((None, True) if end == "starved" else denied)),
        "deny notice": (gate, AsyncMock(return_value=denied)),
        "sign-in probe": (probe, ending(None)),
        "sign-in notice": (probe, AsyncMock(return_value=_EXPIRED)),
        "paused-Bot lookup": (paused, ending(True)),
        "hand-over": (paused, AsyncMock(return_value=False)),
    }[point]
    notice = point.endswith("notice")
    gw._alert_cron_failure = ending(True) if notice else AsyncMock(return_value=True)
    fire = ending("Done.") if point == "hand-over" else AsyncMock(return_value="Done.")
    with patch.object(runs, "fire", fire), patch(target, stand_in):
        if stop is None:
            result, _, _ = await finished(_fire(gw, job), "the cron callback")
            returned = {"paused-Bot lookup": bot_pause.PAUSED_SKIP, "hand-over": "Done."}
            assert result == returned.get(point)
        else:
            with pytest.raises(stop):
                await finished(_fire(gw, job), "the cron callback")
        await _drain(schedule_runs)
    (gw._alert_cron_failure if notice else stand_in).assert_awaited_once()
    if point == "hand-over":
        # fire() judges the grant itself: the cron side reads and removes nothing.
        fire.assert_awaited_once_with(gw.dashboard_state, job, gw.cron_svc)
        judged.assert_not_called()
        crons.remove_job_async.assert_not_awaited()
        return
    fire.assert_not_awaited()
    if grant == "owner":
        judged.assert_not_called()
    else:
        judged.assert_called_once_with(GRANT)
    if grant == "ended":
        crons.remove_job_async.assert_awaited_once_with(
            job.id, actor=runs.OPERATION, source="crew_api"
        )
    else:
        crons.remove_job_async.assert_not_awaited()


#: Every await of fire() from the hand-over to its end where a deadline can cancel the
#: run, and what that leaves of an ended grant's one-shot: removed, or due (it never
#: started, so its next fire judges the grant again). The handler fire() ends in is
#: reached only from one of these. Not rows, as only a manual run's promised id writes
#: them: a paused grant's skip save (due) and a paused Bot's (removed, by the admission
#: wait's handler before it).
_FIRE_AWAITS = [
    ("unparsed save", "removed"),
    ("input read", "due"),
    ("grant read", "due"),
    ("denial audit", "removed"),
    ("denial save", "removed"),
    ("admission wait", "removed"),
    ("late refusal save", "removed"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("point, left", _FIRE_AWAITS, ids=[" ".join(row) for row in _FIRE_AWAITS])
async def test_a_deadline_in_any_await_after_the_hand_over_leaves_no_ended_grants_one_shot(
    client, monkeypatch, point, left  # noqa: F811
) -> None:
    # Without the removal a one-shot that started is parked, with no fire left to remove it.
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job_id = created["id"].removeprefix("sch_")
    job = client.state.crons.get_job(job_id)
    target = {
        "unparsed save": "_keep_refused",
        "input read": "_input_items",
        "grant read": "_judge",
        "denial audit": "_audit",
        "denial save": "_keep_refused",
        "admission wait": "_admitted",
        "late refusal save": "_keep_refused",
    }[point]
    real = getattr(runs, target)
    reached, entered, release = asyncio.Event(), threading.Event(), threading.Event()

    async def held(*args, **kwargs):
        # Only the first call waits; the handler fire() ends in makes the later ones.
        if not reached.is_set():
            reached.set()
            await asyncio.Event().wait()  # never set: only the run's cancel ends it
        return await real(*args, **kwargs)

    def held_in_thread(*args):
        if not entered.is_set():
            entered.set()
            release.wait(2 * default_timeout())
        return real(*args)

    monkeypatch.setattr(runs, target, held_in_thread if point == "input read" else held)
    if point == "late refusal save":
        checks = runs._last_checks

        def ended_first(*args):
            client.grants.rows.pop(GRANT, None)  # the app gives up its access while the run waits
            return checks(*args)

        monkeypatch.setattr(runs, "_last_checks", ended_first)
    elif point != "admission wait":
        client.grants.rows.pop(GRANT)  # the app gave up its own access
    if point == "unparsed save":
        job.message = "\ud800"  # changed elsewhere into text no turn takes
    task = asyncio.ensure_future(runs.fire(client.state, job, client.state.crons))
    try:
        if point == "input read":
            await async_wait_until(entered.is_set)
        else:
            await finished(reached.wait(), f"the run's {point}")
        if point == "admission wait":
            client.grants.rows.pop(GRANT)  # the app gives up its access while the run waits
    finally:
        task.cancel()  # the run's deadline
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await finished(task, "the cancelled run")
    if left == "removed":
        await async_wait_until(lambda: client.state.crons.get_job(job_id) is None)
        await _drain(runs.runs_of(client.state))  # the removal's own writes end in the test
    else:
        assert client.state.crons.get_job(job_id) is not None
        assert job.run_never_started
        assert not run_parks_one_shot(job)


@pytest.mark.asyncio
async def test_a_stop_returns_before_its_grant_read_and_the_schedule_still_goes(
    grants, monkeypatch  # noqa: F811
) -> None:
    # A run's deadline cancels what its stop awaits: the read must not be one of those.
    from kiro_crew import bot_pause

    gw, job = _make_gw_for_llm(), _make_llm_job(agent_id=BOT)
    job.created_by = runs.owner_tag(GRANT)
    del grants.rows[GRANT]  # the app gave up its own access
    entered, release = threading.Event(), threading.Event()
    judge = runs._judge_grant

    def held(*args):
        entered.set()
        # Held past finished()'s bound, so a stop that awaits the read fails there.
        release.wait(2 * default_timeout())
        return judge(*args)

    monkeypatch.setattr(runs, "_judge_grant", held)
    schedule_runs = runs.ScheduleRuns(store=MagicMock(), conversations=MagicMock())
    setattr(gw.dashboard_state, runs.RUNS_ATTR, schedule_runs)
    crons = gw.dashboard_state.crons = MagicMock()
    crons.is_running = MagicMock(return_value=False)
    crons.remove_job_async = AsyncMock(return_value=True)
    try:
        with (
            patch.object(runs, "fire", AsyncMock(return_value="Done.")),
            patch("kiro_crew.slack.gateway._skips_for_paused_bot", AsyncMock(return_value=True)),
        ):
            result, _, _ = await finished(_fire(gw, job), "the paused-Bot stop")
        assert result == bot_pause.PAUSED_SKIP
        await async_wait_until(entered.is_set)
        assert schedule_runs._tasks
        crons.remove_job_async.assert_not_awaited()
    finally:
        release.set()
    await _drain(schedule_runs)
    crons.remove_job_async.assert_awaited_once_with(job.id, actor=runs.OPERATION, source="crew_api")


@pytest.mark.asyncio
async def test_a_message_no_turn_takes_still_removes_an_ended_grants_schedule(
    client,  # noqa: F811
) -> None:
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    del client.grants.rows[GRANT]  # the app gave up its own access
    job = client.state.crons.get_job(job_id)
    job.message = "\ud800"  # changed elsewhere into text no turn takes
    assert await runs.fire(client.state, job, client.state.crons) is None
    assert client.turn.entered == []
    assert job.last_error == "input must be valid Unicode text"
    await async_wait_until(lambda: client.state.crons.get_job(job_id) is None)
    await _drain(runs.runs_of(client.state))


@pytest.mark.asyncio
async def test_a_grant_that_ends_before_dispatch_still_loses_its_schedule(
    client, monkeypatch  # noqa: F811
) -> None:
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    checks = runs._last_checks

    def ended_first(*args):
        client.grants.rows.pop(GRANT, None)  # the app gives up its access while the run waits
        return checks(*args)

    monkeypatch.setattr(runs, "_last_checks", ended_first)
    job = client.state.crons.get_job(job_id)
    assert await runs.fire(client.state, job, client.state.crons) is None
    assert client.turn.entered == []
    assert job.last_error.endswith("the app's access changed before the run")
    await async_wait_until(lambda: client.state.crons.get_job(job_id) is None)
    await _drain(runs.runs_of(client.state))


@pytest.mark.asyncio
async def test_a_bot_paused_in_the_admission_wait_still_removes_an_ended_grants_schedule(
    client, monkeypatch  # noqa: F811
) -> None:
    from kiro_crew import bot_pause, crew_pause
    from kiro_crew.shared_crew import admission_gate

    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")

    async def admit(coro, **_kwargs):
        # The app gives up its access and the owner pauses the Bot while the run waits.
        client.grants.rows.pop(GRANT, None)
        monkeypatch.setattr(crew_pause, "paused_roots", lambda: ["member-reviewer"])
        monkeypatch.setattr(bot_pause, "paused_bot_for_job", lambda _job, _cfg: BOT)
        return await coro

    gate = SimpleNamespace(
        **{name: getattr(admission_gate, name) for name in dir(admission_gate)},
    )
    gate.admit_and_run = admit
    monkeypatch.setattr(runs, "admission_gate", gate)
    job = client.state.crons.get_job(job_id)
    assert await runs.fire(client.state, job, client.state.crons) == bot_pause.PAUSED_SKIP
    assert client.turn.entered == []
    await async_wait_until(lambda: client.state.crons.get_job(job_id) is None)
    await _drain(runs.runs_of(client.state))


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["gate timeout", "deadline"])
async def test_a_run_stopped_in_the_admission_wait_still_removes_an_ended_grants_schedule(
    client, monkeypatch, stop  # noqa: F811
) -> None:
    from kiro_crew import executors
    from kiro_crew.shared_crew import admission_gate

    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")

    async def starved(*_args, **_kwargs):
        raise executors.CronQueueTimeout(300.0)

    async def admit(coro, **_kwargs):
        client.grants.rows.pop(GRANT, None)  # the app gives up its access while the run waits
        if stop == "gate timeout":
            # The fire-time gate the run repeats after the wait never gets a worker.
            monkeypatch.setattr(executors, "run_in_cron_gate_pool", starved)
            return await coro
        # The cron deadline cancels the run while it waits.
        coro.close()
        raise asyncio.CancelledError

    gate = SimpleNamespace(
        **{name: getattr(admission_gate, name) for name in dir(admission_gate)},
    )
    gate.admit_and_run = admit
    monkeypatch.setattr(runs, "admission_gate", gate)
    job = client.state.crons.get_job(job_id)
    if stop == "gate timeout":
        assert await runs.fire(client.state, job, client.state.crons) is None
        # Kept as a run that never started, so a one-shot is not consumed.
        assert job.run_never_started
        assert "fire-time gate" in job.last_error
    else:
        with pytest.raises(asyncio.CancelledError):
            await runs.fire(client.state, job, client.state.crons)
    assert client.turn.entered == []
    await async_wait_until(lambda: client.state.crons.get_job(job_id) is None)
    await _drain(runs.runs_of(client.state))


@pytest.mark.asyncio
async def test_a_starved_gate_preserves_the_last_completed_run(tmp_path) -> None:
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    job.crew_api_response = "resp_old"
    job.crew_api_run_at = 1234.0
    job.crew_api_status = job.last_status = "ok"
    previous = served(job)["last_run"]
    assert previous == {"at": 1234, "status": "ok", "response": "resp_old"}

    async def starved(job, **_kwargs):
        job.last_status = "error"
        job.run_never_started = True
        return None, True

    fire = AsyncMock(return_value="Done.")
    with (
        patch.object(runs, "fire", fire),
        patch("kiro_crew.slack.gateway._await_cron_fire_time_gate", starved),
    ):
        await _execute(gw, job, tmp_path)
    fire.assert_not_awaited()
    assert served(job)["last_run"] == previous
    # A run that never started, not a skip: its history row reads why.
    assert job.run_never_started and not job.run_skipped


@pytest.mark.asyncio
async def test_a_run_that_raises_keeps_a_failed_response_under_its_id(
    client, monkeypatch  # noqa: F811
) -> None:
    async def broken_judge(job):
        raise RuntimeError("boom")

    monkeypatch.setattr(runs, "_judge", broken_judge)
    _, created = await _create(client)
    response, started = await _call(client, "POST", _item(created["id"], run=True))
    assert response.status == 202, started
    schedule = await _settled(client, created["id"])
    assert schedule["last_run"]["response"] == started["response"]
    assert schedule["last_run"]["status"] == "error"
    response, kept = await _call(client, "GET", f"/v1/responses/{started['response']}")
    assert response.status == 200, kept
    assert (kept["status"], kept["error"]["message"]) == ("failed", runs.RUN_FAILED)
