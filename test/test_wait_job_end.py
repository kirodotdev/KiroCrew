"""A background job's end wakes a parked ``wait`` (``_service_wait_ping``).

KAS holds a job's notice for the turn that runs and hands it over at that turn's next
model call. A sleeping ``wait`` is the absence of one, so the sleep ends as soon as such
a notice is unread. The frames are the shapes KAS 0.66.179 sends, read the way the
runtime's reader reads them (``kas_background_jobs.observe_frame``).
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web

from kiro_crew.acp import kas_background_jobs as kbj
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.agent_sdk import background_settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.handlers.sessions import _service_wait_ping, api_session_keepalive
from kiro_crew.dashboard.state import DashboardState, _ChatSlot

SID = "sess-1"


class _Session:
    """A session running as *sid*, and the pings its ``wait`` sends to the gateway."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, key: str = "", slot: _ChatSlot | None = None
    ) -> None:
        self.slot = slot
        self.key = key or effective_session_key(slot)
        self.state = MagicMock(spec=DashboardState)
        self.state._slots = {slot.key: slot} if slot is not None else {}
        self.state.get_slot.side_effect = self.state._slots.get
        self.state.subagents = None
        monkeypatch.setattr(bt, "provider_session", lambda p: (p.sid, bt.BACKEND_KAS))
        self.provider = SimpleNamespace(sid=SID)

    def ping(self, wait_id: str = "w1", **body: Any) -> dict[str, Any]:
        reply: dict[str, Any] = {"ok": True}
        sent = {"wait_id": wait_id, "seconds": 900, "remaining": 900, **body}
        _service_wait_ping(self.state, self.key, wait_id, sent, reply, self.provider)
        return reply

    def turn_over(self) -> None:
        """What the chat's own turn end resets of a ``wait``."""
        self.slot._wait_state = self.slot._end_wait_request = None
        self.slot._wait_contested = False
        self.slot._wait_queue_seen = frozenset()


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> _Session:
    chat = _Session(monkeypatch, slot=_ChatSlot("chat-1"))
    _feed(_info(kind="turn_start", userMessageTag="t1"))
    return chat


def _update(update: dict[str, Any], sid: str) -> JsonRpcMessage:
    return JsonRpcMessage(method="session/update", params={"sessionId": sid, "update": update})


def _info(sid: str = SID, **kiro: Any) -> JsonRpcMessage:
    return _update({"sessionUpdate": "session_info_update", "_meta": {"kiro": kiro}}, sid)


def _job(status: str, job: str = "job-a", sid: str = SID) -> JsonRpcMessage:
    params = {"sessionId": sid, "id": job, "kind": "shell", "status": status}
    return JsonRpcMessage(method=kbj.METHOD_JOB_UPDATE, params=params)


def _notice(job: str = "job-a", sid: str = SID, *, buffered: bool = True) -> JsonRpcMessage:
    note = {"kind": "system-notification", "notifyId": f"notify-job-{job}", "jobId": job}
    if buffered:
        note["bufferOnly"] = True
    row = {"sessionUpdate": "user_message_chunk", "_meta": {"kiro": {"notification": note}}}
    return _update(row, sid)


def _read(job: str = "job-a") -> JsonRpcMessage:
    """The turn's model call read the job's notice."""
    return _info(kind="steering_injected", messageId=f"notify-job-{job}")


def _feed(*frames: JsonRpcMessage, sid: str = SID) -> None:
    for frame in frames:
        kbj.observe_frame(sid, frame)


def _ends(job: str = "job-a", sid: str = SID) -> None:
    _feed(_job("completed", job, sid), _notice(job, sid), sid=sid)


def test_a_job_that_ends_mid_sleep_ends_the_wait(chat):
    _feed(_job("running"))
    assert "end_wait" not in chat.ping()

    _ends()
    reply = chat.ping()

    assert reply["end_wait"] == "w1"
    assert reply["end_wait_reason"] == "job_end"
    assert chat.slot._wait_state is None


def test_an_end_the_agent_has_not_read_when_the_wait_starts_ends_it(chat):
    """The job can end while the model is still writing the `wait` call."""
    _feed(_job("running"))
    _ends()

    assert chat.ping()["end_wait_reason"] == "job_end"


def test_a_job_the_agent_already_heard_about_does_not_end_a_wait(chat):
    _feed(_job("running"))
    _ends()
    _feed(_read())

    assert "end_wait" not in chat.ping()
    assert "end_wait" not in chat.ping()


def test_one_unread_end_ends_one_wait_and_the_next_jobs_end_the_next(chat):
    """A repeated `wait` must sleep, not return at once for the same notice."""
    _feed(_job("running"), _job("running", "job-b"))
    _ends()

    assert chat.ping("w1")["end_wait_reason"] == "job_end"
    assert "end_wait" not in chat.ping("w2")
    assert "end_wait" not in chat.ping("w2")

    _ends("job-b")
    assert chat.ping("w2")["end_wait_reason"] == "job_end"


def test_an_end_kas_sends_no_notice_for_does_not_end_a_wait(chat):
    """The agent stopped the job itself, or the call that ran it told it the end."""
    _feed(_job("running"))
    chat.ping()
    _feed(_job("cancelled"))

    assert "end_wait" not in chat.ping()


def test_a_check_in_on_a_job_that_still_runs_does_not_end_a_wait(chat):
    _feed(_job("running"))
    chat.ping()
    row = _notice()
    note = row.params["update"]["_meta"]["kiro"]["notification"]
    note["notifyId"] = f"{note['notifyId']}-check-in-1"
    del note["jobId"]
    _feed(row)

    assert "end_wait" not in chat.ping()


def test_the_job_whose_end_started_this_turn_does_not_end_its_wait(chat):
    _feed(_job("running"), _info(kind="turn_end", stopReason="end_turn"))
    _feed(_job("completed"), _notice(buffered=False), _info(kind="turn_start"))

    assert "end_wait" not in chat.ping()


def _lost_to_an_error(chat: _Session) -> None:
    """The job ended and the turn holding its notice failed; the user typed again."""
    _feed(_job("running"))
    _ends()
    _feed(_info(kind="turn_end", stopReason="error"))
    chat.turn_over()
    _feed(_info(kind="turn_start", userMessageTag="t2"))


def _model_writes() -> JsonRpcMessage:
    return _update({"sessionUpdate": "agent_message_chunk", "content": {"text": "ok"}}, SID)


def test_a_notice_an_errored_turn_dropped_ends_one_wait_in_all(chat):
    """The agent was never told, so the reply sends it to the job's output once."""
    _lost_to_an_error(chat)

    assert chat.ping("w1")["end_wait_reason"] == "job_end"
    assert "end_wait" not in chat.ping("w2")

    _feed(_model_writes(), _info(kind="turn_end", stopReason="end_turn"))
    chat.turn_over()
    _feed(_info(kind="turn_start", userMessageTag="t3"))
    assert "end_wait" not in chat.ping("w3")


def test_the_reply_that_named_a_dropped_end_told_the_agent(chat):
    """No later turn has to tell it again."""
    _lost_to_an_error(chat)
    chat.ping("w1")
    assert bt.STORE.notes_pending(SID)

    _feed(_model_writes())

    assert bt.STORE.end_heard(SID, "job-a")
    assert not bt.STORE.notes_pending(SID)


def test_a_dropped_end_is_owed_again_when_the_turn_that_named_it_fails_too(chat):
    _lost_to_an_error(chat)
    chat.ping("w1")

    _feed(_info(kind="turn_end", stopReason="error"))
    chat.turn_over()
    _feed(_info(kind="turn_start", userMessageTag="t3"))

    assert not bt.STORE.end_heard(SID, "job-a")
    assert chat.ping("w2")["end_wait_reason"] == "job_end"


@pytest.mark.parametrize("dropped", [False, True], ids=["owed", "dropped"])
def test_a_wait_whose_reply_was_lost_is_told_again_at_its_next_ping(chat, dropped):
    """The tool stops listening for a slow reply, so it asks again under the same id."""
    if dropped:
        _lost_to_an_error(chat)
    else:
        _feed(_job("running"))
        _ends()

    assert chat.ping("w1")["end_wait_reason"] == "job_end"
    # Another call of the same turn makes the model write meanwhile.
    _feed(_model_writes())
    assert chat.ping("w1")["end_wait_reason"] == "job_end"

    assert "end_wait" not in chat.ping("w2")


@pytest.mark.parametrize("key", ["slack:1700000000.000100", "cron:nightly"])
def test_a_session_no_tab_shows_is_woken_too(monkeypatch, key):
    session = _Session(monkeypatch, key)
    _feed(_info(kind="turn_start", userMessageTag="t1"), _job("running"))
    assert "end_wait" not in session.ping("w1")

    _ends()

    assert session.ping("w1")["end_wait_reason"] == "job_end"
    assert "end_wait" not in session.ping("w2")


async def _keepalive(session: _Session, wait_id: str) -> tuple[int, dict[str, Any]]:
    """The route a sub-agent's `wait` pings: its session is not in the gateway's registry."""
    session.state.sessions = MagicMock()
    session.state.sessions.get_provider.return_value = None
    request = MagicMock(spec=web.Request)
    request.headers = {"X-Session-Key": session.key}
    request.app = {"state": session.state}
    request.can_read_body = True
    request.json = AsyncMock(return_value={"wait_id": wait_id, "seconds": 900, "remaining": 900})
    response = await api_session_keepalive(request)
    return response.status, json.loads(response.text)


@pytest.mark.asyncio
async def test_a_sub_agents_wait_is_woken_by_its_own_job(monkeypatch):
    session = _Session(monkeypatch, "subagent:run-1")
    monkeypatch.setitem(background_settle._PROVIDERS, session.key, session.provider)
    _feed(_info(kind="turn_start", userMessageTag="t1"), _job("running"))
    assert await _keepalive(session, "w1") == (200, {"ok": True})

    _ends()

    status, reply = await _keepalive(session, "w1")
    assert status == 200 and reply["end_wait"] == "w1"
    assert reply["end_wait_reason"] == "job_end"


@pytest.mark.asyncio
async def test_a_session_nothing_runs_is_still_unknown_to_the_keepalive(monkeypatch):
    session = _Session(monkeypatch, "subagent:run-gone")

    assert (await _keepalive(session, "w1"))[0] == 404


def test_the_last_ping_of_a_wait_no_tab_shows_takes_no_end(monkeypatch):
    session = _Session(monkeypatch, "cron:nightly")
    _feed(_info(kind="turn_start", userMessageTag="t1"), _job("running"))
    _ends()

    assert "end_wait" not in session.ping("w1", wait_done=True)
    assert session.ping("w2")["end_wait_reason"] == "job_end"


def test_a_tab_on_a_thread_the_dashboard_never_ran_a_turn_of_is_woken_too(monkeypatch):
    """The thread's turns run in the Slack handler; its tab only shows them."""
    slot = _ChatSlot("slack_1700000000.000100")
    slot.linked_session_key = "slack:1700000000.000100"
    session = _Session(monkeypatch, slot=slot)
    _feed(_info(kind="turn_start", userMessageTag="t1"), _job("running"))
    session.ping()
    assert slot._wait_state is not None

    _ends()

    assert session.ping()["end_wait_reason"] == "job_end"


def test_a_job_of_another_chats_session_does_not_end_a_wait(chat):
    _ends(sid="sess-other")

    assert "end_wait" not in chat.ping()


def test_a_session_replaced_mid_sleep_leaves_the_wait_asleep(chat):
    _feed(_job("running"))
    chat.ping()
    chat.provider = SimpleNamespace(sid="sess-2")
    _ends()

    assert "end_wait" not in chat.ping()
    assert chat.slot._wait_state["wait_id"] == "w1"


def test_a_claude_shells_end_does_not_end_a_wait(chat):
    bt.STORE.upsert(SID, bt.BACKEND_CLAUDE, "shell-1", status=bt.STATUS_LAUNCHED)
    chat.ping()
    bt.STORE.upsert(SID, bt.BACKEND_CLAUDE, "shell-1", status=bt.STATUS_COMPLETED)

    assert "end_wait" not in chat.ping()


def test_a_queued_message_is_named_before_a_jobs_end(chat):
    """The notice reaches the agent whatever the reply says; the message does not."""
    chat.ping()
    _ends()
    chat.slot.queue_append("notice", kind="cron_notification")

    assert chat.ping("w1")["end_wait_reason"] == "queued"


def test_a_button_end_does_not_claim_a_jobs_end(chat):
    chat.ping()
    _ends()
    chat.slot._end_wait_request = "w1"
    reply = chat.ping()

    assert reply["end_wait"] == "w1"
    assert "end_wait_reason" not in reply


def test_a_contested_slot_is_not_ended_by_a_jobs_end(chat):
    chat.ping("w1")
    chat.ping("w2")
    assert chat.slot._wait_contested is True
    _ends()

    assert "end_wait" not in chat.ping("w1")
