"""A waiting note leaves the Smart notification list once what it waited for has happened.

A turn that starts in the chat that had stopped, a loop that runs again, a scheduled job
that changed and a rule the person allowed each take their note off where they happen. For
what the bell is not told (a job resumed from the CLI), the inbox route compares each
such note with what it names (``inbox_settle.settle_ended_waits``) and reads it when the
wait is over. Whatever it cannot tell stays listed.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from real_dashboard_state import settle_notification_writes
from turn_harness import TurnScript, run_turn
from webhooks_api_helpers import _req

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import inbox_settle
from kiro_crew.task_models import TaskStatus
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_CHAT = "chat-1-1700000000"
_REPLY = (
    AcpEvent(kind=EVENT_TEXT_CHUNK, text="Hi"),
    AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
)


@pytest.fixture(autouse=True)
def _settle_writes():
    yield
    settle_notification_writes()


@pytest.fixture
def state(tmp_path, monkeypatch):
    cfg = KiroCrewConfig()
    cfg.dashboard.smart_notification = True
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)
    for owner in ("config.loader", "dashboard.state", "notifications.settings"):
        monkeypatch.setattr(f"kiro_crew.{owner}.config_dir", lambda: tmp_path)
    st = _make_state(tmp_path)
    st.broadcast_ws = MagicMock()
    st.push_slots_update = MagicMock()
    st.crons = None
    st.task_runner = None
    return st


def _waits(state, kind: str = "agent", **over: Any) -> dict[str, Any]:
    state.notify(kind, "t", "b", waits_on_person=True, **over)
    note = state._notification_log[-1]
    assert note["inbox"] == "waiting"
    return note


async def _settled() -> None:
    """Wait for the reads an event started."""
    await asyncio.wait_for(asyncio.gather(*inbox_settle._pending), FALLBACK_TIMEOUT_SECS)


async def _listed(state) -> list[Any]:
    """The stamps of the notes a list read returns."""
    await inbox_settle.settle_ended_waits(state)
    return [note["ts"] for note in state._notification_log if not note.get("acked")]


async def _is_over(state, note: dict[str, Any], *, over: bool) -> None:
    assert await _listed(state) == ([] if over else [note["ts"]])
    assert bool(note.get("acked")) is over


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, over",
    [("paused", False), ("pausing", False), ("running", True), ("failed", True), (None, True)],
)
async def test_a_paused_runs_note_goes_with_the_pause(state, status, over):
    runs = {} if status is None else {"r1": SimpleNamespace(status=status, tasks=[])}
    state.task_runner = SimpleNamespace(_runs=runs)
    note = _waits(state, "taskrunner", meta={"task_id": "r1", "run_paused": True})
    await _is_over(state, note, over=over)


@pytest.mark.asyncio
@pytest.mark.parametrize("status, over", [(TaskStatus.PENDING, False), (TaskStatus.PASSED, True)])
async def test_a_paused_steps_note_goes_once_that_step_ran(state, status, over):
    """The run is paused again, on another step."""
    steps = [SimpleNamespace(index=2, status=status), SimpleNamespace(index=3, status="x")]
    state.task_runner = SimpleNamespace(_runs={"r1": SimpleNamespace(status="paused", tasks=steps)})
    meta = {"task_id": "r1", "run_paused": True, "task_index": 2}
    await _is_over(state, _waits(state, "taskrunner", meta=meta), over=over)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "runner", [None, SimpleNamespace(_runs={}, _snapshot_recovery_incomplete=True)]
)
async def test_a_runs_note_stays_while_no_runner_can_say(state, runner):
    state.task_runner = runner
    note = _waits(state, "taskrunner", meta={"task_id": "r1", "run_paused": True})
    await _is_over(state, note, over=False)


def _crons(job: Any, *, unreadable: bool = False, running: bool = False) -> Any:
    return SimpleNamespace(
        get_job=lambda _id: job, _load_failed=unreadable, is_running=lambda _id: running
    )


def _job(**fields: Any) -> Any:
    return SimpleNamespace(
        **{"id": "j1", "auto_paused": False, "last_status": None, "last_run_ts": None, **fields}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "waits, job, over",
    [
        ("resume", _job(auto_paused=True), False),
        ("resume", _job(), True),
        ("run", _job(last_status="error", last_run_ts=9e9), False),
        ("run", _job(last_status="ok", last_run_ts=1.0), False),
        ("run", _job(), False),
        ("run", _job(last_status="ok", last_run_ts=9e9), True),
        ("run", None, True),
        # A run that only reports is read by the person, whatever the job does next.
        ("", _job(last_status="ok", last_run_ts=9e9), False),
    ],
    ids=["paused", "resumed", "failed-again", "ok-before", "never-ran", "ok-since", "gone", "none"],
)
async def test_a_jobs_note_goes_once_the_job_went_on(state, waits, job, over):
    state.crons = _crons(job)
    meta = {"job_id": "j1", **({"job_waits": waits} if waits else {})}
    await _is_over(state, _waits(state, "cron", meta=meta), over=over)


@pytest.mark.asyncio
@pytest.mark.parametrize("unreadable", [True, False])
async def test_a_job_missing_from_a_store_that_could_not_be_read_is_not_gone(state, unreadable):
    state.crons = _crons(None, unreadable=unreadable)
    note = _waits(state, "cron", meta={"job_id": "j1", "job_waits": "run"})
    await _is_over(state, note, over=not unreadable)


@pytest.mark.asyncio
@pytest.mark.parametrize("gone", [True, False])
async def test_a_rules_refusal_waits_until_its_job_is_gone(state, gone):
    """A run whose one command was refused can still end well."""
    state.crons = _crons(None if gone else _job(last_status="ok", last_run_ts=9e9))
    note = _waits(state, "cron", meta={"deny_job": "j1"})
    await _is_over(state, note, over=gone)


@pytest.mark.asyncio
async def test_a_job_that_runs_now_says_nothing_yet(state):
    """The listed job does not carry what the run in flight has just found."""
    state.crons = _crons(_job(last_status="ok", last_run_ts=9e9), running=True)
    note = _waits(state, "cron", meta={"job_id": "j1", "job_waits": "run"})
    await _is_over(state, note, over=False)


@pytest.mark.asyncio
async def test_a_job_that_asks_again_is_listed_once(state):
    """Three runs that needed the same sign-in are one thing to do."""
    state.crons = _crons(_job(last_status="error", last_run_ts=9e9))
    meta = {"job_id": "j1", "job_waits": "run"}
    for _ in range(2):
        _waits(state, "cron", meta=meta)
    other = _waits(state, "cron", meta={"job_id": "j2", "job_waits": "run"})
    app = _waits(state, channel="system.agent", meta=meta)
    last = _waits(state, "cron", meta=meta)
    assert await _listed(state) == [other["ts"], app["ts"], last["ts"]]


@pytest.mark.asyncio
async def test_a_request_read_in_its_newest_copy_is_read_in_the_older_ones(state):
    state.crons = _crons(_job(last_status="error", last_run_ts=9e9))
    older, newest = (
        _waits(state, "cron", meta={"job_id": "j1", "job_waits": "run"}) for _ in range(2)
    )
    newest["acked"] = True
    assert await _listed(state) == []
    assert older["acked"] is True


@pytest.mark.asyncio
async def test_a_failed_run_finished_by_continue_takes_its_note(state):
    from kiro_crew.dashboard import cron_run_ending

    recorded = AsyncMock(side_effect=[False, True])
    state.crons = SimpleNamespace(record_continued_run_async=recorded)
    note = _waits(state, "cron", meta={"job_id": "j1", "job_waits": "run"})
    paused = _waits(state, "cron", meta={"job_id": "j1", "job_waits": "resume"})
    for finished in (False, True):
        await cron_run_ending._record_continued_run(state, "j1", "done", 1.0)
        await _settled()
        assert bool(note.get("acked")) is finished
    assert not paused.get("acked")


@pytest.mark.asyncio
async def test_a_run_that_succeeded_takes_the_note_before_the_next_one_fails(state):
    state.crons = _crons(_job(last_status="ok", last_run_ts=9e9))
    note = _waits(state, "cron", meta={"job_id": "j1", "job_waits": "run"})
    report = _waits(state, "cron", meta={"job_id": "j1"})
    state.push_refresh("chats")
    await _settled()
    assert not note.get("acked")
    state.push_refresh("crons")
    await _settled()
    state.crons = _crons(_job(last_status="error", last_run_ts=9e9))
    assert note["acked"] is True and not report.get("acked")


@pytest.mark.asyncio
async def test_a_stopped_chats_note_goes_when_a_turn_starts_there(state):
    copy = {"id": "chat_stopped_error"}
    note = _waits(state, channel="system.turn", meta={"slot": _CHAT}, i18n=copy)
    other = _waits(state, channel="system.turn", meta={"slot": "chat-2"}, i18n=copy)
    # Rows alone do not start one: a note added to the chat, the ended turn's file changes.
    assert await _listed(state) == [note["ts"], other["ts"]]
    inbox_settle.settle_stopped_chat(state, _CHAT)
    await _settled()
    assert note["acked"] is True and not other.get("acked")


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", [False, True])
async def test_a_turn_that_starts_settles_its_chat(monkeypatch, refused):
    """One whose session could not be had starts nothing, so the chat still waits."""
    settled: list[str] = []
    monkeypatch.setattr(
        inbox_settle, "settle_stopped_chat", lambda _state, slot_key: settled.append(slot_key)
    )
    error = RuntimeError("no session") if refused else None
    await run_turn(TurnScript(events=_REPLY, allocation_error=error))
    assert settled == ([] if refused else ["chat-1"])


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [_CHAT, "slack:111.222"])
async def test_a_loops_note_goes_when_that_loop_runs_again(state, key):
    note = _waits(state, channel="system.monitor", meta={"loop_waits": key})
    ready = _waits(state, channel="system.monitor", meta={"slot": key})
    inbox_settle.settle_loop(state, "chat-2")
    await _settled()
    assert not note.get("acked")
    inbox_settle.settle_loop(state, key)
    await _settled()
    assert note["acked"] is True and not ready.get("acked")


@pytest.mark.asyncio
async def test_a_held_watchs_note_goes_without_the_held_loops_note(state):
    from kiro_crew.dashboard import mcp_watch_turns

    loop_note = _waits(state, channel="system.monitor", meta={"loop_waits": _CHAT})
    told = mcp_watch_turns.held_notice(SimpleNamespace(dashboard_state=state))
    told(_CHAT, {"id": "evs_1"}, True)
    watch_note = state._notification_log[-1]
    assert watch_note["watch_waits"] == _CHAT and watch_note["inbox"] == "waiting"
    inbox_settle.settle_loop(state, _CHAT)  # The held loop runs again.
    await _settled()
    assert loop_note["acked"] is True and not watch_note.get("acked"), "the watch is still held"
    told(_CHAT, None, False)
    await _settled()
    assert watch_note["acked"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "step, read",
    [
        ("resumed", True),
        ("deleted", True),
        ("renamed", False),
        ("resume not saved", False),
        ("another note under its key", False),
    ],
)
async def test_a_paused_event_watchs_note_goes_with_the_pause(
    state, tmp_path, monkeypatch, step, read
):
    from kiro_crew import webhooks
    from kiro_crew.dashboard.handlers import event_watches, hooks
    from kiro_crew.event_watch import service
    from kiro_crew.notifications.bus import NotificationPayload

    monkeypatch.setattr(webhooks, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(hooks, "_sel", lambda: MagicMock())
    monkeypatch.setattr(service.WatchService, "start", lambda self, delay=0.0: None)
    watches = service.service(state)
    rows = [
        watches.store.create(
            label=label,
            source="file",
            params={"path": str(tmp_path / label)},
            target={"kind": "chat", "id": _CHAT},
            instruction="",
            interval=60,
        )
        for label in ("other", "mine")
    ]
    for row in rows:
        assert watches.store.pause_failed(row, "auth")
        watches._ring(row, "sign in again")
        assert await asyncio.wait_for(state.last_notification_persist, FALLBACK_TIMEOUT_SECS)
    mine = rows[1]["id"]
    if step == "resume not saved":
        # Turned off by the owner too, so resuming it also drops what it has seen.
        watches.store.update(mine, enabled=False, paused_reason=service.PAUSED_BY_OWNER)
        full = MagicMock(side_effect=webhooks.WebhookStoreUnreadable("disk full"))
        monkeypatch.setattr(watches.store, "update", full)
    elif step == "another note under its key":
        state.notification_bus.push(
            NotificationPayload(
                source="system",
                channel="system.agent",
                title="Read this",
                body="",
                priority="critical",
                key=f"event-watch:{mine}",
                # What an app's push may carry: the bus keeps the gateway's record off it.
                meta={"paused_watch": mine, inbox_settle.PAUSED_WATCH_FIELD: {"id": mine}},
            )
        )
        assert await asyncio.wait_for(state.last_notification_persist, FALLBACK_TIMEOUT_SECS)
    handler, method, body = event_watches.api_watch_update, "PATCH", {"enabled": True}
    if step == "renamed":
        body = {"label": "new"}
    elif step == "deleted":
        handler, method, body = event_watches.api_watch_delete, "DELETE", None
    request = _req(method, "/api/watches/x", body, match_info={"watch_id": mine})
    request.app["state"] = state
    response = await handler(request)
    assert response.status == (503 if step == "resume not saved" else 200)
    await _settled()
    assert [note.get("acked", False) for note in state._notification_log] == [False, read]


@pytest.mark.asyncio
async def test_an_allowed_rule_takes_its_own_refusal_off(state):
    from kiro_crew.dashboard import cron_deny_allow

    job = SimpleNamespace(id="j1", name="nightly")
    rules = {"rule-a": ("terraform destroy", True), "rule-b": ("rm -rf /", True)}
    # Off the loop, where a keyed note is stored before the call returns.
    offers = {"rule-a": True, "rule-b": True}
    await asyncio.to_thread(cron_deny_allow.notify_refused, state, job, rules, offers)
    refused, other = state._notification_log
    cron_deny_allow.settle_refusal(state, "j1", "rule-a")
    await _settled()
    assert refused["acked"] is True and not other.get("acked")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "held, alive, over", [(True, True, False), (True, False, True), (False, True, True)]
)
async def test_a_workflow_steps_question_goes_when_no_agent_can_hear_the_answer(
    state, monkeypatch, held, alive, over
):
    """After a restart the step asks again, under a key of its own."""
    from kiro_crew.kas_workflows import router

    agent = SimpleNamespace(is_alive=lambda: alive)
    asks = {"k1": SimpleNamespace(runtime=lambda: agent)} if held else {}
    monkeypatch.setattr(
        router, "_ROUTER", SimpleNamespace(_pending=asks, _sweeping={}, _questions={})
    )
    note = _waits(state)
    note["kas_ask"] = "k1"
    await _is_over(state, note, over=over)


@pytest.mark.asyncio
async def test_nothing_is_settled_with_the_setting_off(state, monkeypatch):
    state.crons = _crons(_job(last_status="ok", last_run_ts=9e9))
    notes = [
        _waits(state, "cron", meta={"job_id": "j1", "job_waits": "run"}),
        _waits(state, meta={"loop_waits": _CHAT}),
        _waits(state, channel="system.turn", meta={"slot": _CHAT}, i18n={"id": "chat_stopped_x"}),
    ]
    monkeypatch.setattr("kiro_crew.notifications.inbox.enabled", lambda: False)
    inbox_settle.settle_jobs(state)
    inbox_settle.settle_loop(state, _CHAT)
    inbox_settle.settle_stopped_chat(state, _CHAT)
    await _settled()
    assert not any(note.get("acked") for note in notes)
    # On again, none of them comes back as something to do, though the job has failed since.
    state.crons = _crons(_job(last_status="error", last_run_ts=9e9))
    monkeypatch.setattr("kiro_crew.notifications.inbox.enabled", lambda: True)
    assert await _listed(state) == []


@pytest.mark.asyncio
async def test_a_mark_that_could_not_be_saved_leaves_the_note_with_its_answers(state, monkeypatch):
    note = _waits(state, "taskrunner", meta={"task_id": "r1", "run_paused": True})
    state.task_runner = SimpleNamespace(_runs={})
    full = MagicMock(side_effect=OSError("disk full"))
    monkeypatch.setattr(state, "acknowledge_visible_notifications", full)
    assert await _listed(state) == [note["ts"]]
    full.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("days, over", [(1, False), (8, True)])
async def test_a_bots_choice_goes_when_its_chat_stops_offering_it(state, days, over):
    replied = datetime.now(timezone.utc) - timedelta(days=days)
    note = _waits(state, channel="system.member", meta={"slot": _CHAT})
    note.update(offers_choices=True, reply_ts=replied.isoformat())
    await _is_over(state, note, over=over)


@pytest.mark.asyncio
async def test_a_note_the_person_marked_unread_stays(state):
    state.task_runner = SimpleNamespace(_runs={})
    note = _waits(state, "taskrunner", meta={"task_id": "r1", "run_paused": True})
    await _is_over(state, note, over=True)
    assert await state.unack_notification(note["ts"])
    assert await _listed(state) == [note["ts"]]
    # What ends a wait at its event leaves it too.
    inbox_settle.settle_jobs(state)
    # Read again, it is judged as before.
    assert await state.ack_notification(note["ts"])
    assert await _listed(state) == []


@pytest.mark.asyncio
async def test_a_later_turn_leaves_a_stopped_chats_note_marked_unread(state):
    copy = {"id": "chat_stopped_error"}
    note = _waits(state, channel="system.turn", meta={"slot": _CHAT}, i18n=copy)
    assert await state.unack_notification(note["ts"])
    inbox_settle.settle_stopped_chat(state, _CHAT)
    await _settled()
    assert not note.get("acked")


@pytest.mark.asyncio
async def test_a_subject_that_cannot_be_read_leaves_its_note(state):
    state.crons = SimpleNamespace(get_job=MagicMock(side_effect=RuntimeError("closed")))
    note = _waits(state, "cron", meta={"job_id": "j1", "job_waits": "run"})
    await _is_over(state, note, over=False)


@pytest.mark.asyncio
async def test_the_route_leaves_it_out_and_reads_it(state, monkeypatch):
    from kiro_crew.dashboard.handlers import notification_inbox

    @contextlib.asynccontextmanager
    async def _serve():
        app = web.Application()
        app["state"] = state
        app.router.add_get(notification_inbox.PATH, notification_inbox.api_notification_inbox)
        async with TestClient(TestServer(app)) as client:
            yield client

    monkeypatch.setattr(notification_inbox, "_refusal", lambda _request: None)
    runs = {"r2": SimpleNamespace(status="paused", tasks=[])}
    state.task_runner = SimpleNamespace(_runs=runs)
    over = _waits(state, "taskrunner", meta={"task_id": "r1", "run_paused": True})
    waits = _waits(state, "taskrunner", meta={"task_id": "r2", "run_paused": True})
    async with _serve() as client:
        body = await (await client.get(notification_inbox.PATH)).json()
    assert [item["note_ts"] for item in body["items"]] == [waits["ts"]]
    assert body["count"] == 1
    assert over["acked"] is True and not waits.get("acked")
