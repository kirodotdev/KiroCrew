"""Origin routing for cron notify().

When a cron sends session="origin", api_send_message injects the message into the
originating dashboard chat if it can both resolve and reach that chat's slot;
otherwise it posts a dashboard notification.

Injection requires:
  1. caller_session="cron:<id>" present and the job has a session_key
     (_resolve_session_target maps these to a slot key).
  2. the slot key matches a live or rehydratable slot (api_send_message).
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.cron import CronJob
from kiro_crew.cron_script import ScriptContext
from kiro_crew.dashboard.handlers import api_send_message

JOB_ID = "job12345"


def _make_app(state) -> web.Application:
    app = web.Application()
    app.router.add_post("/api/send-message", api_send_message)
    app["state"] = state
    return app


def _state_with_job(*, slot, session_key="dashboard:chat-2-origin"):
    job = CronJob(id=JOB_ID, name="autosde-Z", message="", schedule=None, session_key=session_key)
    state = MagicMock()
    state.slack_client = None
    state.owner_id = ""
    state.crons.list_jobs.return_value = [job]
    state.get_slot.return_value = slot
    return state


def _live_running_slot():
    slot = MagicMock()
    slot.running = True
    slot._queue = []
    slot.queue_append.return_value = "q1"
    return slot


@pytest.fixture
def mock_sel():
    with patch("kiro_crew.sel.sel") as m:
        m.return_value = MagicMock()
        yield m.return_value


# ── resolution ──


@pytest.mark.asyncio
async def test_codecron_no_caller_session_falls_back_to_bell(mock_sel):
    """A request with no caller_session resolves no origin slot, so it posts a
    notification and never looks up a slot."""
    state = _state_with_job(slot=_live_running_slot())
    async with TestClient(TestServer(_make_app(state))) as c:
        resp = await c.post("/api/send-message", json={"text": "comments!", "session": "origin"})
        data = await resp.json()
    assert data["session"] is False
    state.notify.assert_called_once()
    state.get_slot.assert_not_called()


@pytest.mark.asyncio
async def test_caller_session_resolves_and_injects(mock_sel):
    """caller_session plus a live slot queues the message into that slot and
    sends no notification."""
    slot = _live_running_slot()
    state = _state_with_job(slot=slot)
    async with TestClient(TestServer(_make_app(state))) as c:
        resp = await c.post(
            "/api/send-message",
            json={"text": "comments!", "session": "origin", "caller_session": f"cron:{JOB_ID}"},
        )
        data = await resp.json()
    assert data["session"] is True
    slot.queue_append.assert_called_once()
    state.notify.assert_not_called()


# ── slot lookup ──


@pytest.mark.asyncio
async def test_resolved_key_with_no_live_slot_falls_back_to_bell(mock_sel):
    """When the resolved slot key has no live slot and cannot be rehydrated,
    it posts a notification."""
    state = _state_with_job(slot=None)
    with patch(
        "kiro_crew.dashboard.handlers.messaging.rehydrate_slot_from_history_async",
        return_value=None,
    ):
        async with TestClient(TestServer(_make_app(state))) as c:
            resp = await c.post(
                "/api/send-message",
                json={"text": "comments!", "session": "origin", "caller_session": f"cron:{JOB_ID}"},
            )
            data = await resp.json()
    assert data["session"] is False
    state.notify.assert_called_once()


# ── notify payload ──


def test_notify_sets_caller_session():
    """notify() sets caller_session to cron:<job.id> in the payload."""
    ctx = ScriptContext(job=CronJob(id=JOB_ID, name="x", message="", schedule=None))
    ctx._post = MagicMock(return_value={})
    ctx.notify("hello", session="origin")
    _path, payload = ctx._post.call_args.args
    assert payload["caller_session"] == f"cron:{JOB_ID}"
    assert payload["session"] == "origin"


def test_notify_caller_session_cannot_be_overridden():
    """A script-supplied caller_session cannot override the cron's own id."""
    ctx = ScriptContext(job=CronJob(id=JOB_ID, name="x", message="", schedule=None))
    ctx._post = MagicMock(return_value={})
    ctx.notify("hello", session="origin", caller_session="cron:evil")
    _path, payload = ctx._post.call_args.args
    assert payload["caller_session"] == f"cron:{JOB_ID}"


# ── the session-side entry point ──


@pytest.mark.asyncio
async def test_a_cron_send_message_is_delivered_as_cron_with_eviction(mock_sel):
    """The handler names its `cron` origin and leaves idle vs running to the
    session, asking a full live queue to drop its oldest entry."""
    from unittest.mock import AsyncMock

    from kiro_crew.dashboard import session_deliver

    slot = _live_running_slot()
    state = _state_with_job(slot=slot)
    deliver = AsyncMock(return_value=session_deliver.DELIVERED_QUEUED)
    with patch.object(session_deliver, "deliver", deliver):
        async with TestClient(TestServer(_make_app(state))) as c:
            resp = await c.post(
                "/api/send-message",
                json={"text": "comments!", "session": "origin", "caller_session": f"cron:{JOB_ID}"},
            )
            data = await resp.json()
    assert data["session"] is True
    origin = deliver.await_args.args[3]
    assert origin.kind == session_deliver.ORIGIN_CRON
    assert origin.label == "autosde-Z"
    assert deliver.await_args.args[1] is slot
    assert deliver.await_args.kwargs["evict_oldest"] is True


# ── steer ──


async def _post_origin(state, *, attested=f"cron:{JOB_ID}", **extra):
    """POST as job JOB_ID, the request attested as *attested* (``""``: not attested)."""
    with patch(
        "kiro_crew.dashboard.handlers.messaging.attributable_session_key",
        return_value=attested,
    ):
        async with TestClient(TestServer(_make_app(state))) as c:
            resp = await c.post(
                "/api/send-message",
                json={
                    "text": "urgent!",
                    "session": "origin",
                    "caller_session": f"cron:{JOB_ID}",
                    **extra,
                },
            )
            return resp.status, await resp.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", [True, False])
async def test_steer_rides_the_cron_origin_and_reports_a_steered_delivery(mock_sel, asked):
    """`steer` reaches the session as the cron origin's own flag; only a steered
    delivery says so in the answer."""
    from unittest.mock import AsyncMock

    from kiro_crew.dashboard import session_deliver

    state = _state_with_job(slot=_live_running_slot())
    outcome = session_deliver.DELIVERED_STEERED if asked else session_deliver.DELIVERED_QUEUED
    deliver = AsyncMock(return_value=outcome)
    with patch.object(session_deliver, "deliver", deliver):
        status, data = await _post_origin(state, steer=asked)
    assert status == 200
    assert data["session"] is True
    origin = deliver.await_args.args[3]
    assert origin.kind == session_deliver.ORIGIN_CRON
    assert origin.steer is asked
    assert data.get("steered", False) is asked
    # A steer's audit row names the attested cron, not the dashboard.
    row = mock_sel.log_tool_invocation.call_args.kwargs
    assert row["session_key"] == (f"cron:{JOB_ID}" if asked else "dashboard")


@pytest.mark.asyncio
async def test_a_send_without_steer_is_not_steered(mock_sel):
    from unittest.mock import AsyncMock

    from kiro_crew.dashboard import session_deliver

    state = _state_with_job(slot=_live_running_slot())
    deliver = AsyncMock(return_value=session_deliver.DELIVERED_QUEUED)
    with patch.object(session_deliver, "deliver", deliver):
        status, data = await _post_origin(state)
    assert status == 200
    assert deliver.await_args.args[3].steer is False
    assert "steered" not in data


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["true", 1, None])
async def test_a_non_boolean_steer_is_refused(mock_sel, value):
    state = _state_with_job(slot=_live_running_slot())
    status, data = await _post_origin(state, steer=value)
    assert status == 400
    assert data["code"] == "invalid_steer"
    state.get_slot.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("session", ["slack", ""])
async def test_steer_without_the_origin_session_is_refused(mock_sel, session):
    """A steer has one target, the job's own chat, so naming any other surface is
    refused rather than silently ignored."""
    state = _state_with_job(slot=_live_running_slot())
    status, data = await _post_origin(state, steer=True, session=session)
    assert status == 400
    assert data["code"] == "steer_needs_origin"
    state.get_slot.assert_not_called()
    state.notify.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["chat-1-abc", "cron:", None])
async def test_steer_from_a_caller_with_no_origin_chat_is_refused(mock_sel, caller):
    """Only a cron caller has an origin chat, so any other caller's steer would be
    dropped where it cannot see it; it is refused instead."""
    state = _state_with_job(slot=_live_running_slot())
    status, data = await _post_origin(state, steer=True, caller_session=caller)
    assert status == 400
    assert data["code"] == "steer_needs_origin"
    state.notify.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("attested", ["", "cron:otherjob1"])
async def test_a_steer_not_attested_as_the_sending_job_is_refused(mock_sel, attested):
    """The origin comes from the body's caller_session, so a steer also needs the
    request attested as that job: one job cannot steer another job's chat."""
    state = _state_with_job(slot=_live_running_slot())
    status, data = await _post_origin(state, steer=True, attested=attested)
    assert status == 403
    assert data["code"] == "steer_unattested"
    state.get_slot.assert_not_called()
    # The refusal is audited under the attested caller, never the job the body claims.
    row = mock_sel.log_tool_invocation.call_args.kwargs
    assert row["outcome"] == "denied"
    assert row["error"] == "steer_unattested"
    assert row["session_key"] == (attested or "api")


def test_a_steered_send_is_audited_as_steered_even_with_a_fallback_channel(mock_sel):
    """A steered send used no fallback destination, so its audit row says so."""
    from kiro_crew.dashboard.messaging_api.proactive_send import (
        _audit_send_message,
        _SendMessageOutcome,
    )

    _audit_send_message(
        _SendMessageOutcome(steered=True),
        sent_session=True,
        target_channel="C0123456789",
        target_user="",
        thread_ts=None,
        reply_broadcast=None,
        channel_target="",
        channel_type="",
    )
    row = mock_sel.log_tool_invocation.call_args.kwargs
    assert row["resources"] == "session=origin steered=1"
    assert row["downstream_service"] == "session"


def test_a_steered_send_audits_no_slack_thread_hints(mock_sel):
    """A steered send posted nothing to Slack, so its row names no thread or broadcast."""
    from kiro_crew.dashboard.messaging_api.proactive_send import (
        _audit_send_message,
        _SendMessageOutcome,
    )

    _audit_send_message(
        _SendMessageOutcome(steered=True),
        sent_session=True,
        target_channel="C0123456789",
        target_user="",
        thread_ts="1700000000.000100",
        reply_broadcast=True,
        channel_target="",
        channel_type="",
    )
    assert mock_sel.log_tool_invocation.call_args.kwargs["resources"] == "session=origin steered=1"


def test_notify_passes_steer_through():
    ctx = ScriptContext(job=CronJob(id=JOB_ID, name="x", message="", schedule=None))
    ctx._post = MagicMock(return_value={})
    ctx.notify("hello", session="origin", steer=True)
    _path, payload = ctx._post.call_args.args
    assert payload["steer"] is True


@pytest.mark.asyncio
async def test_a_steer_dropped_for_an_audience_change_is_refused_and_audited(mock_sel):
    """Delivered nowhere, so the cron is told so, no fallback runs and the row says dropped."""
    from unittest.mock import AsyncMock

    from kiro_crew.dashboard import session_deliver

    state = _state_with_job(slot=_live_running_slot())
    deliver = AsyncMock(return_value=session_deliver.DROPPED_AUDIENCE_CHANGED)
    with patch.object(session_deliver, "deliver", deliver):
        status, data = await _post_origin(state, steer=True)
    assert status == 409
    assert data["code"] == "steer_dropped_audience_changed"
    state.notify.assert_not_called()
    row = mock_sel.log_tool_invocation.call_args.kwargs
    assert row["outcome"] == "error"
    assert row["resources"] == "session=origin steer_dropped=audience_changed"
    # Filed under the attested cron and the session it was sent to.
    assert row["session_key"] == f"cron:{JOB_ID}"
    assert row["downstream_service"] == "session"
