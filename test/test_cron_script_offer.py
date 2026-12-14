"""A scheduled agent job whose runs repeat is offered a script job once, in one bell note.

Driven through the gateway's own cron wiring (``_init_cron``), armed the way the
dashboard boot arms it (``cron_script_offer_note.arm``), and the real cron service,
history store and run path: each run's result lands its history row, and the
service folds the job's last runs after it. The note goes through the real payload
validation; only the dashboard is a stand-in.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cron_gateway_integration_helpers import _make_gw

from kiro_crew import bot_pause
from kiro_crew.cron import CronJob, CronSchedule, CronService
from kiro_crew.cron_history import CronHistoryStore
from kiro_crew.cron_service.repeat_runs import MIN_RUNS
from kiro_crew.cron_service.script_offer import offer_after_run, offer_eligible
from kiro_crew.execution_context import bind_session_execution, execution_for_store
from kiro_crew.notifications import cron_script_offer_note
from kiro_crew.notifications.bus import NotificationPayload
from kiro_crew.slack.gateway import _job_owning_app
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

OWNER = "dashboard:chat-7-1765000000"


async def _gateway(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    gw = _make_gw()
    monkeypatch.setattr("kiro_crew.slack.gateway.data_home", lambda: tmp_path)
    with patch("kiro_crew.slack.gateway.sel"):
        await gw._init_cron(arm=False)
    assert isinstance(gw.cron_svc, CronService)
    gw.dashboard_state.last_notification_persist = None
    # What the dashboard boot does once its state exists (``_init_dashboard``).
    cron_script_offer_note.arm(gw.cron_svc, gw.dashboard_state, gw, _job_owning_app)
    return gw


def _answers(*texts: str) -> Any:
    """A job callback that gives each run the next answer, as an agent turn would."""
    queue = list(texts)

    async def on_job(job: CronJob) -> None:
        job.set_run_result(queue.pop(0))

    return on_job


def _offers(gw: Any) -> list[NotificationPayload]:
    pushed = [c.args[0] for c in gw.dashboard_state.notification_bus.push.call_args_list]
    return [p for p in pushed if p.meta.get("script_offer")]


async def _run(svc: CronService, job_id: str, times: int) -> None:
    for _ in range(times):
        assert await svc.run_job(job_id)


async def _agent_job(svc: CronService, **overrides: Any) -> CronJob:
    fields: dict[str, Any] = {"every_secs": 3600, "session_key": OWNER}
    fields.update(overrides)
    return await svc.add_job_async("Inbox check", "Check my inbox for new mail", **fields)


@pytest.mark.asyncio
async def test_repeating_runs_get_one_offer_that_names_the_runs(tmp_path, monkeypatch) -> None:
    gw = await _gateway(tmp_path, monkeypatch)
    svc = gw.cron_svc
    svc._on_job = _answers(*[f"No new mail at 09:0{n}." for n in range(MIN_RUNS + 3)])
    job = await _agent_job(svc)

    await _run(svc, job.id, MIN_RUNS - 1)
    assert _offers(gw) == []

    await _run(svc, job.id, 1)
    (offer,) = _offers(gw)
    offer.validate()
    assert offer.publisher_session == job.session_key
    assert (offer.kind, offer.channel, offer.group_key, offer.key) == (
        "cron",
        "system.cron",
        f"cron-script-offer:{job.id}",
        f"cron-script-offer:{job.id}",
    )
    assert offer.title == 'Make "Inbox check" a script job?'
    assert offer.body.startswith(f"Its last {MIN_RUNS} successful runs gave the same answer.")
    assert "no credits" in offer.body and "only when something changes" in offer.body
    assert offer.meta == {
        "job_id": job.id,
        "script_offer": {
            "slot": OWNER.removeprefix("dashboard:"),
            "history_key": OWNER,
            "bot": "",
            "job_name": "Inbox check",
            "repeated": MIN_RUNS,
            "runs": MIN_RUNS,
            "same_answer": True,
        },
    }
    # The offer never edits the job.
    stored = svc.get_job(job.id)
    assert stored is not None
    assert (stored.message, stored.script, stored.enabled) == (
        "Check my inbox for new mail",
        "",
        True,
    )

    # More repeating runs, then the job edited after the offer: still one offer.
    await _run(svc, job.id, 2)
    await asyncio.to_thread(svc.update_job, job.id, message="Check both inboxes")
    await _run(svc, job.id, 1)
    assert len(_offers(gw)) == 1


@pytest.mark.asyncio
async def test_a_restart_does_not_offer_again(tmp_path, monkeypatch) -> None:
    gw = await _gateway(tmp_path, monkeypatch)
    svc = gw.cron_svc
    svc._on_job = _answers(*["No new mail."] * MIN_RUNS)
    job = await _agent_job(svc)
    await _run(svc, job.id, MIN_RUNS)
    assert len(_offers(gw)) == 1
    await svc.stop()

    restarted = await _gateway(tmp_path, monkeypatch)
    restarted.cron_svc._on_job = _answers(*["No new mail."] * 2)
    await _run(restarted.cron_svc, job.id, 2)
    assert _offers(restarted) == []


@pytest.mark.asyncio
async def test_runs_that_each_found_nothing_in_their_own_words_are_not_called_the_same(
    tmp_path, monkeypatch
) -> None:
    gw = await _gateway(tmp_path, monkeypatch)
    svc = gw.cron_svc
    svc._on_job = _answers(
        "Nothing new.", "No changes today", "All clear", "Inbox is up to date", "Nothing to report"
    )
    job = await _agent_job(svc)
    await _run(svc, job.id, 5)
    (offer,) = _offers(gw)
    assert offer.body.startswith(
        "5 of its last 5 successful runs look like they found nothing to do."
    )
    assert offer.meta["script_offer"]["same_answer"] is False


@pytest.mark.asyncio
async def test_answers_that_differ_get_no_offer(tmp_path, monkeypatch) -> None:
    gw = await _gateway(tmp_path, monkeypatch)
    svc = gw.cron_svc
    svc._on_job = _answers(
        "2 new mails from Ana", "No new mail.", "1 new mail", "Meeting moved", "Invoice due"
    )
    job = await _agent_job(svc)
    await _run(svc, job.id, 5)
    assert _offers(gw) == []


@pytest.mark.asyncio
async def test_failed_runs_are_left_out_and_never_trigger_the_offer(tmp_path, monkeypatch) -> None:
    gw = await _gateway(tmp_path, monkeypatch)
    svc = gw.cron_svc
    answers = iter(["No new mail."] * (MIN_RUNS - 1) + ["boom", "No new mail."])

    async def on_job(job: CronJob) -> None:
        answer = next(answers)
        if answer == "boom":
            raise RuntimeError("the turn died")
        job.set_run_result(answer)

    svc._on_job = on_job
    job = await _agent_job(svc)
    await _run(svc, job.id, MIN_RUNS)
    # The failed run is the 5th row: only 4 successful runs, and no check after it.
    assert _offers(gw) == []
    await _run(svc, job.id, 1)
    (offer,) = _offers(gw)
    assert offer.meta["script_offer"]["runs"] == MIN_RUNS
    # The failed run sits among the counted ones, so the note counts successful runs.
    assert offer.body.startswith(f"Its last {MIN_RUNS} successful runs gave the same answer.")


@pytest.mark.asyncio
async def test_a_job_paused_while_it_ran_gets_no_offer(tmp_path, monkeypatch) -> None:
    gw = await _gateway(tmp_path, monkeypatch)
    svc = gw.cron_svc
    job = await _agent_job(svc)
    count = 0

    async def on_job(run: CronJob) -> None:
        nonlocal count
        count += 1
        if count == MIN_RUNS:
            await asyncio.to_thread(svc.enable_job, run.id, False)
        run.set_run_result("No new mail.")

    svc._on_job = on_job
    await _run(svc, job.id, MIN_RUNS)
    assert _offers(gw) == []


def _paused_bot_skips_then(*answers: str | None) -> Any:
    """A job callback whose first runs skip as cron_fire skips a paused Bot's job
    (``answers`` of None), then answers as an agent turn would."""
    queue = list(answers)

    async def on_job(job: CronJob) -> None:
        answer = queue.pop(0)
        if answer is None:
            job.fire_time_denied = True
            job.run_skipped = True
            job.set_run_result(bot_pause.PAUSED_SKIP)
        else:
            job.set_run_result(answer)

    return on_job


@pytest.mark.asyncio
async def test_a_paused_bots_skipped_runs_get_no_offer(tmp_path, monkeypatch) -> None:
    gw = await _gateway(tmp_path, monkeypatch)
    svc = gw.cron_svc
    skips = MIN_RUNS + 2
    svc._on_job = _paused_bot_skips_then(*[None] * skips)
    job = await _agent_job(svc, session_key="dashboard:member-scout", persistent_session=False)
    check = AsyncMock(wraps=offer_after_run)
    with patch("kiro_crew.cron_service.script_offer.offer_after_run", check):
        await _run(svc, job.id, skips)
    check.assert_not_awaited()
    # Each skip lands a success row with the skip's summary: the path a fold would read.
    rows, _total = await svc._history.get_job_history(job.id, limit=50)
    assert [(r["status"], r["summary"]) for r in rows] == [
        ("success", bot_pause.PAUSED_SKIP)
    ] * skips
    assert _offers(gw) == []
    assert not await asyncio.to_thread(svc._history.script_offer_claimed_sync, job.id)


@pytest.mark.asyncio
async def test_only_real_runs_after_skipped_ones_count_toward_the_offer(
    tmp_path, monkeypatch
) -> None:
    gw = await _gateway(tmp_path, monkeypatch)
    svc = gw.cron_svc
    skips = MIN_RUNS + 2
    svc._on_job = _paused_bot_skips_then(*[None] * skips, *["No new mail."] * MIN_RUNS)
    job = await _agent_job(svc, session_key="dashboard:member-scout", persistent_session=False)
    await _run(svc, job.id, skips + MIN_RUNS - 1)
    assert _offers(gw) == []
    assert not await asyncio.to_thread(svc._history.script_offer_claimed_sync, job.id)

    await _run(svc, job.id, 1)
    (offer,) = _offers(gw)
    assert offer.meta["script_offer"]["runs"] == MIN_RUNS
    assert offer.meta["script_offer"]["repeated"] == MIN_RUNS
    assert offer.meta["script_offer"]["same_answer"] is True


@pytest.mark.asyncio
async def test_a_gateway_with_no_dashboard_spends_no_offer(tmp_path, monkeypatch) -> None:
    """The cron service starts before the dashboard state, and only the dashboard
    boot arms the offer: a headless gateway, or one whose dashboard did not
    start, records nothing."""
    gw = _make_gw()
    gw.dashboard_state = None
    monkeypatch.setattr("kiro_crew.slack.gateway.data_home", lambda: tmp_path)
    with patch("kiro_crew.slack.gateway.sel"):
        await gw._init_cron(arm=False)
    svc = gw.cron_svc
    svc._on_job = _answers(*["No new mail."] * MIN_RUNS)
    job = await _agent_job(svc)
    await _run(svc, job.id, MIN_RUNS)
    assert svc._script_offer_alert is None
    assert not await asyncio.to_thread(svc._history.script_offer_claimed_sync, job.id)


def _job(**overrides: Any) -> CronJob:
    fields: dict[str, Any] = {
        "id": "j1",
        "name": "Inbox check",
        "message": "Check my inbox",
        "schedule": CronSchedule(kind="every", every_secs=3600),
        "session_key": OWNER,
    }
    fields.update(overrides)
    return CronJob(**fields)


@pytest.mark.parametrize(
    "overrides",
    [
        {"script": "~/.kiro/crew/crons/inbox.py:run"},
        {"command": "ls"},
        {"notify_only": True},
        {"silent": True},
        {"schedule": CronSchedule(kind="at", at_ts=1_900_000_000.0)},
        {"delete_after_run": True},
        {"enabled": False},
        {"auto_paused": True},
        {"session_key": ""},
        {"session_key": "dashboard:"},
        {"session_key": "slack:C123:1700000000.000100"},
    ],
    ids=[
        "script",
        "command",
        "notify-only",
        "silent",
        "one-shot",
        "delete-after-run",
        "paused",
        "auto-paused",
        "no-owning-chat",
        "empty-dashboard-key",
        "slack-owned",
    ],
)
def test_only_a_recurring_running_agent_job_a_dashboard_chat_owns_is_offered(overrides) -> None:
    assert offer_eligible(_job())
    assert not offer_eligible(_job(**overrides))


@pytest.mark.asyncio
async def test_a_job_with_an_app_creator_tag_spends_no_offer(tmp_path, monkeypatch) -> None:
    gw = await _gateway(tmp_path, monkeypatch)
    svc = gw.cron_svc
    svc._on_job = _answers(*["No new mail."] * MIN_RUNS)
    job = await _agent_job(svc, created_by="app:mail")

    await _run(svc, job.id, MIN_RUNS)

    assert _offers(gw) == []
    assert await asyncio.to_thread(svc._history.script_offer_claimed_sync, job.id)


@pytest.mark.asyncio
async def test_a_job_owned_by_its_dashboard_apps_chat_spends_no_offer(
    tmp_path, monkeypatch
) -> None:
    gw = await _gateway(tmp_path, monkeypatch)
    gw.dashboard_state._slots = {
        OWNER.removeprefix("dashboard:"): SimpleNamespace(_app="mail", linked_session_key="")
    }
    svc = gw.cron_svc
    svc._on_job = _answers(*["No new mail."] * MIN_RUNS)
    job = await _agent_job(svc)
    assert not job.created_by.startswith("app:")
    assert job.execution_context is not None
    assert job.execution_context["app"] == ""

    await _run(svc, job.id, MIN_RUNS)

    assert _offers(gw) == []
    assert await asyncio.to_thread(svc._history.script_offer_claimed_sync, job.id)


@pytest.mark.asyncio
async def test_a_job_owned_by_its_stored_execution_app_spends_no_offer(
    tmp_path, monkeypatch
) -> None:
    gw = await _gateway(tmp_path, monkeypatch)
    svc = gw.cron_svc
    svc._on_job = _answers(*["No new mail."] * MIN_RUNS)
    bind_session_execution(OWNER, execution_for_store("", app="mail", template_id="kirocrew"))
    job = await _agent_job(svc)
    gw.dashboard_state._slots = {}
    assert not job.created_by.startswith("app:")
    assert job.execution_context is not None
    assert job.execution_context["app"] == "mail"
    assert job.released_app_origin == ""

    await _run(svc, job.id, MIN_RUNS)

    assert _offers(gw) == []
    assert await asyncio.to_thread(svc._history.script_offer_claimed_sync, job.id)


@pytest.mark.asyncio
async def test_a_job_with_a_released_app_origin_spends_no_offer(tmp_path, monkeypatch) -> None:
    gw = await _gateway(tmp_path, monkeypatch)
    gw.dashboard_state._slots = {}
    svc = gw.cron_svc
    svc._on_job = _answers(*["No new mail."] * MIN_RUNS)
    job = await _agent_job(svc)
    job.released_app_origin = "mail"

    await _run(svc, job.id, MIN_RUNS)

    assert _offers(gw) == []
    assert await asyncio.to_thread(svc._history.script_offer_claimed_sync, job.id)


@pytest.mark.asyncio
async def test_a_failed_note_write_releases_the_offer_for_one_retry(tmp_path, monkeypatch) -> None:
    gw = await _gateway(tmp_path, monkeypatch)
    svc = gw.cron_svc
    svc._on_job = _answers(*["No new mail."] * (MIN_RUNS + 2))
    job = await _agent_job(svc)
    results = iter((False, True))

    def push(payload):
        persisted = asyncio.get_running_loop().create_future()
        persisted.set_result(next(results))
        gw.dashboard_state.last_notification_persist = persisted
        return payload

    gw.dashboard_state.notification_bus.push.side_effect = push

    await _run(svc, job.id, MIN_RUNS)
    assert gw.dashboard_state.notification_bus.push.call_count == 1
    assert not await asyncio.to_thread(svc._history.script_offer_claimed_sync, job.id)

    await _run(svc, job.id, 1)
    assert gw.dashboard_state.notification_bus.push.call_count == 2
    assert await asyncio.to_thread(svc._history.script_offer_claimed_sync, job.id)

    await _run(svc, job.id, 1)
    assert gw.dashboard_state.notification_bus.push.call_count == 2


@pytest.mark.asyncio
async def test_an_alert_failure_releases_the_offer_without_failing_the_run(
    tmp_path, monkeypatch, caplog
) -> None:
    gw = await _gateway(tmp_path, monkeypatch)
    svc = gw.cron_svc
    svc._on_job = _answers(*["No new mail."] * MIN_RUNS)
    svc._script_offer_alert = AsyncMock(side_effect=RuntimeError("bell failed"))
    job = await _agent_job(svc)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.cron"):
        await _run(svc, job.id, MIN_RUNS)

    svc._script_offer_alert.assert_awaited_once()
    assert not await asyncio.to_thread(svc._history.script_offer_claimed_sync, job.id)
    assert "the script job offer failed" in caplog.text


@pytest.mark.asyncio
async def test_an_ineligible_job_is_neither_read_nor_recorded(tmp_path) -> None:
    history = CronHistoryStore(base_dir=tmp_path)
    alert = AsyncMock()
    with patch.object(history, "get_job_history", AsyncMock()) as read:
        await offer_after_run(history, _job(script="~/.kiro/crew/crons/inbox.py:run"), alert)
        await offer_after_run(history, None, alert)
        await offer_after_run(history, _job(), None)
    read.assert_not_awaited()
    alert.assert_not_awaited()
    assert not history.script_offer_claimed_sync("j1")


def test_the_claim_is_made_once_even_when_runs_race(tmp_path) -> None:
    history = CronHistoryStore(base_dir=tmp_path)
    start = threading.Barrier(8, timeout=FALLBACK_TIMEOUT_SECS)
    won: list[bool] = []

    def claim() -> None:
        start.wait()
        won.append(history.claim_script_offer_sync("j1", {"runs": 5}))

    threads = [threading.Thread(target=claim) for _ in range(8)]
    started: list[threading.Thread] = []
    try:
        for thread in threads:
            thread.start()
            started.append(thread)
    except BaseException:
        start.abort()
        raise
    finally:
        for thread in started:
            thread.join(timeout=FALLBACK_TIMEOUT_SECS)
        alive = [thread.name for thread in started if thread.is_alive()]
        assert not alive, f"claim threads did not exit: {alive}"
    assert sorted(won) == [False] * 7 + [True]
    assert history.script_offer_claimed_sync("j1")
    # A new store over the same folder, as after a restart, still sees it.
    assert CronHistoryStore(base_dir=tmp_path).script_offer_claimed_sync("j1")


def test_removing_the_job_history_removes_its_offer_record(tmp_path) -> None:
    history = CronHistoryStore(base_dir=tmp_path)
    assert history.claim_script_offer_sync("j1", {"runs": 5})
    history.delete_job_history_sync("j1")
    assert not history.script_offer_claimed_sync("j1")


def test_releasing_an_offer_claim_is_idempotent_and_disabled_store_is_a_noop(tmp_path) -> None:
    history = CronHistoryStore(base_dir=tmp_path)
    assert history.claim_script_offer_sync("j1", {"runs": 5})
    history.release_script_offer_sync("j1")
    assert not history.script_offer_claimed_sync("j1")
    history.release_script_offer_sync("missing")

    assert history.claim_script_offer_sync("j2", {"runs": 5})
    with patch.object(history, "_enabled", False):
        history.release_script_offer_sync("j2")
    assert history.script_offer_claimed_sync("j2")


def test_a_job_id_cannot_point_the_record_outside_the_history_folder(tmp_path) -> None:
    history = CronHistoryStore(base_dir=tmp_path)
    with pytest.raises(ValueError):
        history.claim_script_offer_sync("../escape", {})


@pytest.mark.asyncio
async def test_a_bots_job_names_the_bot(tmp_path) -> None:
    state = MagicMock()
    state.last_notification_persist = None
    job = _job(session_key="dashboard:member-scout")
    with patch(
        "kiro_crew.members.member_identity_for_session",
        return_value={"slug": "scout", "name": "Scout"},
    ):
        assert await cron_script_offer_note.offer(
            state,
            MagicMock(),
            lambda _gateway, _job, _execution: "",
            job,
            repeated=11,
            runs=12,
            same_answer=False,
        )
    (payload,) = [c.args[0] for c in state.notification_bus.push.call_args_list]
    payload.validate()
    assert payload.publisher_session == job.session_key
    assert payload.body.startswith(
        "11 of its last 12 successful runs look like they found nothing to do."
    )
    assert "it wakes Scout only when something changes" in payload.body
    assert "Convert opens Scout's chat" in payload.body
    assert payload.meta["script_offer"]["bot"] == "Scout"
    assert payload.meta["script_offer"]["slot"] == "member-scout"
