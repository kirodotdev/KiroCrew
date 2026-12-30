"""A `wait` ends early when a background job of its own session ends.

KAS holds a job's end notice for a session that is mid-turn, and the turn reads it at
its next model call. A `wait` is a long gap between two model calls, so without this the
agent sleeps past the result it waits for. The frames below follow KAS 0.66: the held
row is the live wake fixture's row plus ``bufferOnly`` (``buffer`` in the engine), and
the read is a ``steering_injected`` frame shaped like ``steering-live.jsonl``'s.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.agent_sdk import background_settle as settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard.handlers.sessions import _service_wait_ping, api_session_keepalive
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.mcp_tools.control import _WaitStep

SID = "kas-job-session-1"
JOB = "tooluse_job1"
NOTICE = f"notify-job-{JOB}"
SLOT = "test"


def _frame(update: dict) -> JsonRpcMessage:
    return JsonRpcMessage.from_dict(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {"sessionId": SID, "update": update},
        }
    )


def _notice_row(*, buffered: bool = True, job: str = JOB) -> JsonRpcMessage:
    note = {
        "kind": "system-notification",
        "status": "success",
        "notifyId": f"notify-job-{job}",
        "jobId": job,
        "jobEnd": {"status": "completed", "durationMs": 15038},
    }
    if buffered:
        note["bufferOnly"] = True
    return _frame(
        {
            "sessionUpdate": "user_message_chunk",
            "content": {"type": "text", "text": "[JOB NOTIFICATION] ..."},
            "_meta": {"kiro": {"notification": note, "source": "steer"}},
        }
    )


def _read(notice_id: str = NOTICE) -> JsonRpcMessage:
    return _frame(
        {
            "sessionUpdate": "session_info_update",
            "_meta": {
                "kiro": {"kind": "steering_injected", "messageId": notice_id, "content": "..."}
            },
        }
    )


def _turn_end() -> JsonRpcMessage:
    return _frame(
        {
            "sessionUpdate": "session_info_update",
            "_meta": {"kiro": {"kind": "turn_end", "stopReason": "end_turn"}},
        }
    )


@pytest.fixture
def session(monkeypatch):
    """A provider whose ACP session is :data:`SID`."""
    provider = SimpleNamespace(last_steer_monotonic=0.0, touch_activity=MagicMock())
    monkeypatch.setattr(
        bt, "provider_session", lambda p: (SID, "kas") if p is provider else ("", "")
    )
    return provider


# ── the record ──


def test_a_held_notice_ends_one_wait_until_the_turn_reads_it():
    from kiro_crew.agent_sdk import held_job_notices as held

    held.note_held(SID, NOTICE)
    assert held.take_for_wait(SID, "w1") is True
    assert held.take_for_wait(SID, "w2") is False
    held.note_held(SID, "notify-job-two")
    assert held.take_for_wait(SID, "w2") is True
    held.note_read(SID, NOTICE)
    held.note_read(SID, "notify-job-two")
    assert held._HELD == {}


def test_the_wait_a_notice_ended_is_told_again():
    """The reply that ended it may not have reached it: its next ping asks again."""
    from kiro_crew.agent_sdk import held_job_notices as held

    held.note_held(SID, NOTICE)
    assert held.take_for_wait(SID, "w1") is True
    assert held.take_for_wait(SID, "w1") is True
    assert held.take_for_wait(SID, "w2") is False
    assert held.take_for_wait(SID, "") is False


def test_a_turn_end_ends_no_wait_for_what_the_turn_did_not_read():
    from kiro_crew.agent_sdk import held_job_notices as held

    held.note_held(SID, NOTICE)
    held.note_turn_end(SID, "end_turn")
    assert held.take_for_wait(SID, "w1") is False


def test_the_record_is_bounded(monkeypatch):
    from kiro_crew.agent_sdk import held_job_notices as held

    monkeypatch.setattr(held, "NOTICES_MAX", 2)
    monkeypatch.setattr(held, "SESSIONS_MAX", 2)
    for n in range(3):
        held.note_held(f"s{n}", "n")
    assert list(held._HELD) == ["s1", "s2"]
    for n in range(3):
        held.note_held("s2", f"n{n}")
    # A new one past the limit takes the place of none the turn has not read yet.
    assert list(held._HELD["s2"]) == ["n", "n0"]


def test_the_record_keeps_what_the_job_store_keeps():
    from kiro_crew.agent_sdk import held_job_notices as held

    assert held.SESSIONS_MAX == bt.MAX_SESSIONS
    assert held.NOTICES_MAX == bt.MAX_TASKS_PER_SESSION


def test_a_dropped_notice_is_counted_and_said(monkeypatch, caplog):
    """The sleep a dropped notice would have ended runs to its end: the log says so,
    the first time and each time a cause's total doubles."""
    from kiro_crew.agent_sdk import held_job_notices as held

    monkeypatch.setattr(held, "NOTICES_MAX", 1)
    monkeypatch.setattr(held, "SESSIONS_MAX", 1)
    caplog.set_level("WARNING", logger=held.__name__)
    for n in range(6):
        held.note_held(f"s{n}", "n")
    held.note_held("s5", "n2")
    held.note_held("s5", "x" * 300)
    held.note_held("s 5", "n3")

    said = [r.getMessage() for r in caplog.records if r.name == held.__name__]
    assert [m.split(" so far")[0].split("(cause: ")[1] for m in said] == [
        "session), 1",
        "session), 2",
        "session), 4",
        "notice), 1",
        "id), 1",
        "id), 2",
    ]
    assert "a wait one of them would have ended runs to its own end" in said[0]
    assert said[0].endswith("and one a failed turn lost is not told")
    assert held._DROPPED == {"session": 5, "notice": 1, "text": 0, "id": 2}
    assert list(held._HELD) == ["s5"]
    assert list(held._HELD["s5"]) == ["n"]


# ── from the frames ──


def test_the_frames_hold_a_busy_sessions_notice_until_its_read():
    from kiro_crew.agent_sdk import held_job_notices as held

    assert jobs.observe_frame(SID, _notice_row()) is True
    assert list(held._HELD[SID]) == [NOTICE]
    jobs.observe_frame(SID, _read())
    assert SID not in held._HELD


@pytest.mark.parametrize("notice_id", ["n" * 300, 7, None])
def test_a_notice_whose_id_is_not_kept_is_counted(caplog, notice_id):
    """Too long, not a string, or missing: the record keeps no such id, and says so."""
    from kiro_crew.agent_sdk import held_job_notices as held

    caplog.set_level("WARNING", logger=held.__name__)
    row = _notice_row()
    note = row.params["update"]["_meta"]["kiro"]["notification"]
    if notice_id is None:
        del note["notifyId"]
    else:
        note["notifyId"] = notice_id
    assert jobs.observe_frame(SID, row) is True
    assert SID not in held._HELD
    assert held._DROPPED["id"] == 1
    assert [r.levelname for r in caplog.records if r.name == held.__name__] == ["WARNING"]


def test_a_notice_kas_starts_a_turn_for_is_not_held():
    """An idle session's notice opens a wake turn: no turn is running to hold it for."""
    from kiro_crew.agent_sdk import held_job_notices as held

    assert jobs.observe_frame(SID, _notice_row(buffered=False)) is True
    assert SID not in held._HELD


def test_a_user_steer_read_mid_turn_leaves_a_held_notice():
    from kiro_crew.agent_sdk import held_job_notices as held

    jobs.observe_frame(SID, _notice_row())
    jobs.observe_frame(SID, _read("steer-2"))
    assert list(held._HELD[SID]) == [NOTICE]


def test_the_turn_end_frame_ends_the_wait_hold_of_the_sessions_notices():
    """What the turn did not read waits for KAS to clear it (test_kas_lost_job_notices)."""
    from kiro_crew.agent_sdk import held_job_notices as held

    jobs.observe_frame(SID, _notice_row())
    jobs.observe_frame(SID, _turn_end())
    assert held.take_for_wait(SID, "w1") is False


@pytest.mark.parametrize("opened_by", [{"userMessageTag": "prompt_2"}, {}])
def test_a_new_turn_drops_a_notice_an_earlier_turn_left(opened_by):
    """KAS exited before the turn's end frame and the session came back under its id:
    the next turn, a person's prompt or a wake, sleeps on no notice of the old one."""
    from kiro_crew.agent_sdk import held_job_notices as held

    jobs.observe_frame(SID, _notice_row())
    start = {"sessionUpdate": "session_info_update"}
    start["_meta"] = {"kiro": {"kind": "turn_start", **opened_by}}
    jobs.observe_frame(SID, _frame(start))
    assert held.take_for_wait(SID, "w1") is False
    # A notice held once the new turn runs is that turn's own.
    jobs.observe_frame(SID, _notice_row(job="tooluse_job2"))
    assert held.take_for_wait(SID, "w1") is True


# ── the keepalive route ──


def _state(slot: _ChatSlot | None) -> DashboardState:
    state = MagicMock(spec=DashboardState)
    state._slots = {slot.key: slot} if slot is not None else {}
    state.get_slot = MagicMock(side_effect=lambda name: state._slots.get(name))
    state.push_slots_update = MagicMock()
    state.sessions = MagicMock()
    state.subagents = None
    return state


def _ping(state, body: dict, provider, *, tab: str = SLOT, key: str = "known") -> dict:
    reply: dict = {"ok": True}
    with patch("kiro_crew.dashboard.chat_utils.dashboard_slot_key", return_value=tab):
        _service_wait_ping(state, key, body["wait_id"], body, reply, provider)
    return reply


def test_a_job_end_during_a_chats_wait_ends_it_once(session):
    slot = _ChatSlot(SLOT)
    state = _state(slot)
    first = _ping(state, {"wait_id": "w1", "seconds": 600, "remaining": 600}, session)
    assert "end_wait" not in first

    jobs.observe_frame(SID, _notice_row())
    reply = _ping(state, {"wait_id": "w1", "seconds": 600, "remaining": 595}, session)
    assert reply["end_wait"] == "w1"
    assert reply["end_wait_reason"] == "job_end"
    assert slot._wait_state is None

    # The model waits again before its next model call read the notice: it sleeps.
    again = _ping(state, {"wait_id": "w2", "seconds": 600, "remaining": 600}, session)
    assert "end_wait" not in again
    assert slot._wait_state["wait_id"] == "w2"


def test_a_notice_held_before_the_wait_ends_it_at_once(session):
    jobs.observe_frame(SID, _notice_row())
    reply = _ping(_state(_ChatSlot(SLOT)), {"wait_id": "w1", "remaining": 600}, session)
    assert reply["end_wait_reason"] == "job_end"


def test_the_button_still_reads_as_the_users(session):
    slot = _ChatSlot(SLOT)
    state = _state(slot)
    _ping(state, {"wait_id": "w1", "remaining": 600}, session)
    slot._end_wait_request = "w1"
    jobs.observe_frame(SID, _notice_row())
    reply = _ping(state, {"wait_id": "w1", "remaining": 595}, session)
    assert reply["end_wait"] == "w1"
    assert "end_wait_reason" not in reply
    # The notice is left for the next sleep.
    later = _ping(state, {"wait_id": "w2", "remaining": 600}, session)
    assert later["end_wait_reason"] == "job_end"


def test_a_tabless_session_ends_on_its_job_alone(session):
    state = _state(None)
    quiet = _ping(state, {"wait_id": "w1", "remaining": 600}, session, tab="")
    assert quiet == {"ok": True}
    jobs.observe_frame(SID, _notice_row())
    done = _ping(state, {"wait_id": "w1", "wait_done": True}, session, tab="")
    assert done == {"ok": True}
    reply = _ping(state, {"wait_id": "w1", "remaining": 590}, session, tab="")
    assert reply == {"ok": True, "end_wait": "w1", "end_wait_reason": "job_end"}
    # Its reply was lost, so the same sleep pings again: it is told again.
    lost = _ping(state, {"wait_id": "w1", "remaining": 585}, session, tab="")
    assert lost == reply
    later = _ping(state, {"wait_id": "w2", "remaining": 600}, session, tab="")
    assert later == {"ok": True}
    state.push_slots_update.assert_not_called()


# ── a job that still runs ──


@pytest.fixture
def running(monkeypatch):
    """How many jobs of :data:`SID` run, as the job store counts them."""
    count = SimpleNamespace(n=1)
    monkeypatch.setattr(bt, "provider_running_jobs", lambda _provider: count.n)
    return count


def _turn_start(**meta) -> JsonRpcMessage:
    update = {"sessionUpdate": "session_info_update"}
    update["_meta"] = {"kiro": {"kind": "turn_start", **meta}}
    return _frame(update)


@pytest.mark.parametrize("tab", [SLOT, ""])
def test_a_turns_first_wait_beside_a_running_job_ends_at_once(session, running, tab):
    """The job's end reaches the agent by itself, so a sleep for it only holds the turn."""
    slot = _ChatSlot(SLOT) if tab else None
    state = _state(slot)
    reply = _ping(state, {"wait_id": "w1", "remaining": 600}, session, tab=tab)
    assert reply == {"ok": True, "end_wait": "w1", "end_wait_reason": "job_running"}
    # Its reply was lost, so the same sleep pings again: it is told again.
    assert _ping(state, {"wait_id": "w1", "remaining": 595}, session, tab=tab) == reply
    # Called again, for something no job watches: it sleeps.
    again = _ping(state, {"wait_id": "w2", "remaining": 600}, session, tab=tab)
    assert again == {"ok": True}
    if slot is not None:
        assert slot._wait_state["wait_id"] == "w2"


@pytest.mark.parametrize("frame", [_turn_end(), _turn_start(userMessageTag="prompt_2")])
def test_each_turn_is_told_of_a_running_job_once(session, running, frame):
    state = _state(None)
    _ping(state, {"wait_id": "w1", "remaining": 600}, session, tab="")
    jobs.observe_frame(SID, frame)
    reply = _ping(state, {"wait_id": "w2", "remaining": 600}, session, tab="")
    assert reply["end_wait_reason"] == "job_running"


def test_a_job_started_beside_the_wait_ends_it_at_its_next_ping(session, running):
    """One step can hold both calls, so the wait may ping before the job runs."""
    running.n = 0
    slot = _ChatSlot(SLOT)
    state = _state(slot)
    assert _ping(state, {"wait_id": "w1", "remaining": 600}, session) == {"ok": True}
    running.n = 1
    reply = _ping(state, {"wait_id": "w1", "remaining": 595}, session)
    assert reply["end_wait_reason"] == "job_running"
    assert slot._wait_state is None


def test_a_job_that_ended_is_named_before_one_that_runs(session, running):
    jobs.observe_frame(SID, _notice_row())
    state = _state(None)
    reply = _ping(state, {"wait_id": "w1", "remaining": 600}, session, tab="")
    assert reply["end_wait_reason"] == "job_end"
    # The turn was not told of the running one yet.
    later = _ping(state, {"wait_id": "w2", "remaining": 600}, session, tab="")
    assert later["end_wait_reason"] == "job_running"


@pytest.mark.parametrize("cap", ["WAKE_CAP", "GATEWAY_WAKE_CAP"])
@pytest.mark.parametrize("tab, key", [(SLOT, "known"), ("", "slack:1700000000.000100")])
def test_a_wait_goes_on_to_the_jobs_end_while_the_wake_cap_would_stop_its_turn(
    session, running, monkeypatch, cap, tab, key
):
    """The turn the job's end starts would be stopped, so this turn reads the result."""
    from kiro_crew.dashboard import background_tasks as dash_bt

    monkeypatch.setattr(dash_bt, cap, 1)
    monkeypatch.setattr(dash_bt, "_notice", lambda *_a, **_k: None)
    state = _state(_ChatSlot(SLOT) if tab else None)
    if tab:
        assert dash_bt.wake_allowed(state, SLOT) is True
    else:
        dash_bt.count_thread_wake(state, key)

    first = {"wait_id": "w1", "remaining": 600}
    assert _ping(state, first, session, tab=tab, key=key) == {"ok": True}
    jobs.observe_frame(SID, _notice_row())
    reply = _ping(state, {"wait_id": "w1", "remaining": 595}, session, tab=tab, key=key)
    assert reply["end_wait_reason"] == "job_end"
    # Asking counted no wake, and the turn was not told of a running job: under the cap
    # again, its next wait is.
    monkeypatch.setattr(dash_bt, cap, 2)
    later = _ping(state, {"wait_id": "w2", "remaining": 600}, session, tab=tab, key=key)
    assert later["end_wait_reason"] == "job_running"


def test_a_runs_wait_reads_no_chats_cap(session, running, monkeypatch):
    """A cron run or a sub-agent reads its jobs' turns itself, with no hourly cap."""
    from kiro_crew.dashboard import background_tasks as dash_bt

    monkeypatch.setattr(dash_bt, "GATEWAY_WAKE_CAP", 0)
    reply = _ping(_state(None), {"wait_id": "w1"}, session, tab="", key="subagent:a1")
    assert reply["end_wait_reason"] == "job_running"


def test_the_record_of_told_turns_is_bounded(monkeypatch):
    from kiro_crew.agent_sdk import held_job_notices as held

    monkeypatch.setattr(held, "SESSIONS_MAX", 2)
    for n in range(3):
        assert held.take_running_note(f"s{n}", "w") is True
    assert list(held._TOLD) == ["s1", "s2"]
    assert held.take_running_note("", "w") is False
    assert held.take_running_note("s1", "") is False


def test_another_sessions_job_does_not_end_the_wait(session):
    jobs.observe_frame("another-session", _notice_row())
    reply = _ping(_state(None), {"wait_id": "w1", "remaining": 600}, session, tab="")
    assert reply == {"ok": True}


def _app(state) -> web.Application:
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/session-keepalive", api_session_keepalive)
    return app


async def _post(state, key: str, body: dict):
    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post(
            "/api/session-keepalive", json=body, headers={"X-Session-Key": key}
        )
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_a_runs_wait_ends_on_its_job_and_nothing_is_touched(session, monkeypatch):
    """A cron run or a sub-agent holds its session outside the pool."""
    state = _state(None)
    state.sessions.get_provider = MagicMock(return_value=None)
    monkeypatch.setattr(
        settle, "run_jobs", lambda key: (session, []) if key == "subagent:a1" else (None, [])
    )
    jobs.observe_frame(SID, _notice_row())
    with patch("kiro_crew.dashboard.chat_utils.dashboard_slot_key", return_value=""):
        status, reply = await _post(state, "subagent:a1", {"wait_id": "w1", "remaining": 600})
        missing = await _post(state, "subagent:other", {"wait_id": "w1", "remaining": 600})

    assert status == 200
    assert reply == {"ok": True, "end_wait": "w1", "end_wait_reason": "job_end"}
    session.touch_activity.assert_not_called()
    assert missing[0] == 404


@pytest.mark.asyncio
async def test_a_runs_wait_ends_at_once_while_its_job_runs(session, running, monkeypatch):
    state = _state(None)
    state.sessions.get_provider = MagicMock(return_value=None)
    monkeypatch.setattr(
        settle, "run_jobs", lambda key: (session, []) if key == "subagent:a1" else (None, [])
    )
    with patch("kiro_crew.dashboard.chat_utils.dashboard_slot_key", return_value=""):
        _, reply = await _post(state, "subagent:a1", {"wait_id": "w1", "remaining": 600})
        # Told once in a turn: a later sleep is for something no job watches.
        _, later = await _post(state, "subagent:a1", {"wait_id": "w2", "remaining": 600})

    assert reply == {"ok": True, "end_wait": "w1", "end_wait_reason": "job_running"}
    assert later == {"ok": True}
    session.touch_activity.assert_not_called()


@pytest.mark.asyncio
async def test_a_cron_runs_wait_leaves_its_jobs_tab_alone(session, monkeypatch):
    """A cron run's key folds to its job's tab: the tab's queue and countdown stay the
    tab's, and the run's sleep ends on its own job alone."""
    slot = _ChatSlot(SLOT)
    state = _state(slot)
    state.sessions.get_provider = MagicMock(return_value=None)
    run = "cron:job1:run1"
    monkeypatch.setattr(settle, "run_jobs", lambda key: (session, []) if key == run else (None, []))
    queued = frozenset({"tab-message"})
    with (
        patch("kiro_crew.dashboard.chat_utils.dashboard_slot_key", return_value=SLOT),
        patch("kiro_crew.dashboard.chat_runner.turn_end_starts", return_value=queued),
    ):
        status, quiet = await _post(state, run, {"wait_id": "w1", "remaining": 600})
        jobs.observe_frame(SID, _notice_row())
        _, reply = await _post(state, run, {"wait_id": "w1", "remaining": 590})

    assert status == 200
    assert quiet == {"ok": True}
    assert reply == {"ok": True, "end_wait": "w1", "end_wait_reason": "job_end"}
    assert slot._wait_state is None
    assert slot._wait_queue_seen == frozenset()
    state.push_slots_update.assert_not_called()


# ── the tool ──


# As the tool's description says: a message of the user ends a wait, not a schedule.
_AGAIN = (
    "For a time the user set, call `schedule`, and `wait` again only if it is missing or "
    "refuses. Otherwise call `wait` again only for something no job of yours watches and no "
    "command can check. "
)


def test_the_tool_says_the_jobs_result_comes_next():
    step = _WaitStep(seconds=300, reason_safe="CI run", identified=True)
    with patch.object(_WaitStep, "_retire_card"):
        text = step._finish(ended_early=True, ended_by="", end_reason="job_end")
    assert text.startswith("Wait ended early after ")
    assert text.endswith(
        ": a background job of this session ended, and you read its result next. "
        f"{_AGAIN}Was waiting for: CI run"
    )


def test_the_tool_says_to_go_on_while_the_job_runs():
    step = _WaitStep(seconds=300, reason_safe="CI run", identified=True)
    with patch.object(_WaitStep, "_retire_card"):
        text = step._finish(ended_early=True, ended_by="", end_reason="job_running")
    assert text.startswith("Wait ended at once, after ")
    assert "its end reaches you by itself, in this turn or as a new one" in text
    assert "Do not wait for it, and do not end the turn yet" in text
    assert "With none left, end your turn and say what still runs" in text
    assert text.endswith(f"{_AGAIN}Was waiting for: CI run")


# ── a conductor, whose spec approves ``wait`` in advance and not ``schedule`` ──


@pytest.fixture
def agent_of(session, monkeypatch):
    """Set the agent :data:`SID`'s provider runs, beside one conductor."""
    from kiro_crew import crew_mode

    monkeypatch.setattr(crew_mode, "conductor_agents", lambda: frozenset({"kirocrew-conductor"}))
    return lambda agent: setattr(session, "kas_projected_agent", agent)


@pytest.mark.parametrize("tab", [SLOT, ""])
@pytest.mark.parametrize(
    "agent, told",
    [("kirocrew-conductor", True), ("kirocrew-worker", False), ("kirocrew", False), ("", False)],
)
def test_the_reply_says_the_sleep_is_a_conductors(session, running, agent_of, tab, agent, told):
    agent_of(agent)
    state = _state(_ChatSlot(SLOT) if tab else None)
    key = "dashboard:chat-7"
    first = _ping(state, {"wait_id": "w1", "remaining": 600}, session, tab=tab, key=key)
    jobs.observe_frame(SID, _notice_row())
    then = _ping(state, {"wait_id": "w2", "remaining": 600}, session, tab=tab, key=key)
    assert [r["end_wait_reason"] for r in (first, then)] == ["job_running", "job_end"]
    assert [r.get("end_wait_conductor") for r in (first, then)] == [told or None] * 2


def test_a_queued_message_ends_a_conductors_sleep_as_a_conductors(session, agent_of):
    agent_of("kirocrew-conductor")
    state = _state(_ChatSlot(SLOT))
    with patch("kiro_crew.dashboard.chat_runner.turn_end_starts", return_value=frozenset({"m"})):
        reply = _ping(state, {"wait_id": "w1", "remaining": 600}, session, key="dashboard:chat-7")
    assert reply["end_wait_reason"] == "queued"
    assert reply["end_wait_conductor"] is True


@pytest.mark.parametrize("agent, told", [("kirocrew-conductor", True), ("kirocrew", None)])
def test_a_conductor_on_a_harness_that_projects_no_agent_is_one_too(session, agent_of, agent, told):
    """Only a Kiro Agent session has ``kas_projected_agent``: the session's record names it."""
    state = _state(_ChatSlot(SLOT))
    state.sessions.get_agent.side_effect = {"dashboard:chat-7": agent}.get
    with patch("kiro_crew.dashboard.chat_runner.turn_end_starts", return_value=frozenset({"m"})):
        reply = _ping(state, {"wait_id": "w1", "remaining": 600}, session, key="dashboard:chat-7")
    assert reply["end_wait_reason"] == "queued"
    assert reply.get("end_wait_conductor") is told


@pytest.mark.parametrize("waited, more", [(0, 600), (560, 60)])
@pytest.mark.parametrize("reason", ["queued", "job_end", "job_running"])
def test_a_conductor_is_sent_back_to_wait_and_to_no_card(monkeypatch, reason, waited, more):
    """``schedule`` would show an approval card in a patrol nobody watches, and a card
    nobody answers is no "missing or refuses"."""
    from kiro_crew.mcp_tools import control

    def _reply(_path, body, **_kw):
        if body.get("wait_done"):
            return {"ok": True}
        end = {"end_wait": body["wait_id"], "end_wait_reason": reason}
        return {"ok": True, **end, "end_wait_conductor": True}

    now = [1000.0]
    monkeypatch.setattr(control.mcp_core, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(control.mcp_core, "_post", _reply)
    step = _WaitStep(seconds=600, reason_safe="CI run", identified=True)
    now[0] += waited
    text = step.step()
    assert text is not None and "schedule" not in text
    assert text.endswith("Was waiting for: CI run")
    if reason == "queued":
        assert f"at a set time, `wait` {more}s more in the turn that message starts" in text
        control.validate_tool_args({"seconds": more, "reason": "CI run"}, control.WAIT_SCHEMA)
    else:
        assert "for what is left of a time the user set, 60s at least, or for" in text
