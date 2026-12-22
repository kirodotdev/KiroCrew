"""Which job notices KAS sent that its agent has not read yet (``agent_sdk.job_notes``).

The frame orders are KAS 0.66.179's own, recorded live: a notice sent to a busy session
is buffered (``bufferOnly``) and announced as read by ``steering_injected``; a cancelled
turn with an unread notice is followed by a turn KAS starts to deliver it; a turn that
ended in an error drops the notice and starts nothing.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.acp import kas_background_jobs as kbj
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import job_notes
from kiro_crew.agent_sdk.job_notes import JobNotes
from kiro_crew.testing.clock import ManualClock

SID = "sess-1"


def _info(**kiro: Any) -> JsonRpcMessage:
    update = {"sessionUpdate": "session_info_update", "_meta": {"kiro": kiro}}
    return JsonRpcMessage(method="session/update", params={"sessionId": SID, "update": update})


def _turn_start(tag: str | None = None) -> JsonRpcMessage:
    return _info(kind="turn_start", **({"userMessageTag": tag} if tag else {}))


def _turn_end(reason: str = "end_turn") -> JsonRpcMessage:
    return _info(kind="turn_end", stopReason=reason)


def _row(job: str = "job-a", *, buffered: bool = False, **over: Any) -> JsonRpcMessage:
    note: dict[str, Any] = {
        "kind": "system-notification",
        "notifyId": f"notify-job-{job}",
        "jobId": job,
        "jobEnd": {"status": "completed"},
    }
    if buffered:
        note["bufferOnly"] = True
    note.update(over)
    update = {
        "sessionUpdate": "user_message_chunk",
        "content": {"type": "text", "text": "…"},
        "_meta": {"kiro": {"notification": {k: v for k, v in note.items() if v is not None}}},
    }
    return JsonRpcMessage(method="session/update", params={"sessionId": SID, "update": update})


def _check_in(job: str = "job-a", n: int = 1) -> JsonRpcMessage:
    """A check-in's row: KAS names the job only inside ``notifyId``."""
    return _row(job, notifyId=f"notify-job-{job}-check-in-{n}", jobId=None, jobEnd=None)


def _job(status: str, job: str = "job-a") -> JsonRpcMessage:
    return JsonRpcMessage(
        method=kbj.METHOD_JOB_UPDATE,
        params={"sessionId": SID, "id": job, "kind": "shell", "status": status},
    )


def _says(kind: str = "agent_message_chunk") -> JsonRpcMessage:
    """The model's own output: a chunk of its text or thought, or a call it makes."""
    update = {"sessionUpdate": kind, "content": {"type": "text", "text": "…"}}
    return JsonRpcMessage(method="session/update", params={"sessionId": SID, "update": update})


def _feed(*frames: JsonRpcMessage) -> None:
    for frame in frames:
        kbj.observe_frame(SID, frame)


def _opens(frame: JsonRpcMessage) -> bool:
    _feed(frame)
    return bt.STORE.is_job_wake(SID, frame)


# ── which turns KAS starts are a job's ──


def test_the_turn_after_a_cancelled_one_that_left_a_notice_unread_is_the_jobs():
    _feed(_turn_start("t1"), _job("running"), _job("completed"), _row(buffered=True))
    _feed(_turn_end("cancelled"), _info(kind="steering_cleared", messageIds=["notify-job-job-a"]))
    assert _opens(_turn_start()) is True
    assert bt.STORE.wake_task_id(SID) is None  # nobody took it yet
    bt.STORE.take_wake(SID)
    assert bt.STORE.wake_task_id(SID) == "job-a"


def test_another_jobs_frames_between_a_notice_and_its_turn_do_not_hide_it():
    _feed(_job("completed"), _row(), _job("completed", "job-b"), _row("job-b", buffered=True))
    assert _opens(_turn_start()) is True
    bt.STORE.take_wake(SID)
    assert bt.STORE.wake_task_id(SID) == "job-a"


def test_a_check_in_opens_a_turn():
    _feed(_turn_start("t1"), _job("running"), _turn_end(), _check_in())
    assert _opens(_turn_start()) is True


def test_a_check_ins_reply_is_not_shown_as_the_jobs_end():
    # KAS names the same reason, ``job-end-wake``, on a check-in's turn.
    chunk = {
        "sessionUpdate": "agent_message_chunk",
        "content": {"type": "text", "text": "still running"},
        "_meta": {"kiro": {"agentInitiated": True, "agentInitiatedReason": "job-end-wake"}},
    }
    _feed(_job("running"), _check_in(), _turn_start())
    _feed(JsonRpcMessage(method="session/update", params={"sessionId": SID, "update": chunk}))
    bt.STORE.take_wake(SID)
    assert bt.STORE.wake_origin(SID) == {"reason": "check_in", "task_id": None}


def test_a_check_in_names_its_job_even_when_the_id_holds_the_marker():
    row = _check_in("x-check-in-2", 1)
    assert kbj.notice_of(row.params["update"]) == (
        "notify-job-x-check-in-2-check-in-1",
        "x-check-in-2",
        False,
        False,
    )


def test_a_notice_read_inside_a_turn_leaves_the_next_turn_unread():
    _feed(_turn_start("t1"), _job("completed"), _row(buffered=True))
    _feed(_info(kind="steering_injected", messageId="notify-job-job-a"), _turn_end())
    # A Kiro Workflows step's turn: no job stands behind it.
    assert _opens(_turn_start()) is False


def test_a_turn_with_no_unread_notice_is_no_jobs():
    _feed(_turn_start("t1"), _job("running"), _turn_end())
    assert _opens(_turn_start()) is False


def test_a_notice_an_errored_turn_dropped_lends_its_job_to_no_later_turn():
    # KAS starts nothing for it, so the next turn it starts is something else's, and
    # taking that one for a job's would give it the chat's Trust.
    _feed(_turn_start("t1"), _job("completed"), _row(buffered=True), _turn_end("error"))
    assert _opens(_turn_start()) is False
    assert bt.STORE.notes_pending(SID) is True  # still to be told


def test_a_notice_the_engine_left_past_the_grace_lends_its_job_to_no_later_turn(monkeypatch):
    _feed(_job("completed"), _row())
    monkeypatch.setattr(bt, "WAKE_GRACE_SECS", 0.0)
    assert _opens(_turn_start()) is False
    assert bt.STORE.notes_pending(SID) is True


def test_a_replayed_row_is_no_notice():
    row = _row()
    row.params["update"]["_meta"]["kiro"]["replay"] = True
    _feed(row)
    assert _opens(_turn_start()) is False


def test_a_prompt_that_overtakes_a_jobs_turn_leaves_its_notice_to_be_read():
    _feed(_job("completed"), _row(), _turn_start("t1"), _turn_end("cancelled"))
    assert _opens(_turn_start()) is True


def test_the_reason_of_a_rewake_is_the_jobs_end():
    update = {
        "sessionUpdate": "agent_message_chunk",
        "_meta": {"kiro": {"agentInitiated": True, "agentInitiatedReason": "notification-rewake"}},
    }
    assert kbj.wake_reason(update) == kbj.ORIGIN_JOB_END


# ── which ends the agent was never told ──


def _notes(**kw: Any) -> JobNotes:
    notes = JobNotes()
    notes.arrived("n1", "job-a", buffered=kw.get("buffered", True), ended=kw.get("ended", True))
    return notes


def test_an_unread_end_is_missed_once_the_session_is_idle_for_the_grace():
    notes = _notes()
    notes.turn_ended(failed=True)
    idle = notes.idle_since
    assert idle is not None
    assert notes.missed(idle + 29.0, 30.0) == []
    assert notes.missed(idle + 30.0, 30.0) == ["job-a"]


def test_nothing_is_missed_while_a_turn_runs():
    notes = JobNotes()
    notes.prompt_started()
    notes.arrived("n1", "job-a", buffered=True, ended=True)
    assert notes.missed(float("inf"), 30.0) == []


def test_an_end_the_agent_read_is_not_missed():
    notes = _notes()
    notes.read("n1")
    notes.turn_ended(failed=False)
    assert notes.missed(float("inf"), 30.0) == [] and notes.pending is False


def test_an_end_handed_to_a_model_call_that_failed_is_missed():
    notes = _notes()
    notes.read("n1")
    # Still the running turn's: a `wait` in it does not end for this job again.
    assert notes.pending is True and notes.unread_ends() == []
    notes.turn_ended(failed=True)
    assert notes.missed(float("inf"), 30.0) == ["job-a"]


def test_an_end_the_model_answered_is_heard_though_the_turn_fails_later():
    notes = _notes()
    notes.read("n1")
    notes.answered()
    assert notes.pending is False and list(notes.heard) == ["job-a"]
    notes.turn_ended(failed=True)
    assert notes.missed(float("inf"), 30.0) == []


def test_a_dropped_notice_a_later_prompt_read_after_all_is_not_missed():
    notes = _notes()
    notes.turn_ended(failed=True)
    notes.prompt_started()
    notes.read("n1")
    notes.turn_ended(failed=False)
    assert notes.pending is False


def test_an_unread_check_in_is_never_missed():
    assert _notes(ended=False).missed(float("inf"), 30.0) == []


def test_a_jobs_turn_that_failed_leaves_its_end_missed_once():
    notes = _notes(buffered=False)
    assert notes.engine_turn_started(30.0) == ("job-a", True)
    assert notes.pending is True
    notes.turn_ended(failed=True)
    assert notes.missed(float("inf"), 30.0) == ["job-a"]
    notes.told()
    assert notes.pending is False


def test_a_jobs_turn_that_ran_told_the_agent():
    notes = _notes(buffered=False)
    notes.engine_turn_started(30.0)
    notes.turn_ended(failed=False)
    assert notes.pending is False


def test_a_jobs_turn_the_model_answered_told_the_agent_though_it_fails_later():
    notes = _notes(buffered=False)
    notes.engine_turn_started(30.0)
    notes.answered()
    assert notes.pending is False and list(notes.heard) == ["job-a"]
    notes.turn_ended(failed=True)
    assert notes.missed(float("inf"), 30.0) == []


@pytest.mark.parametrize("rewake", [False, True], ids=["wake", "rewake"])
def test_a_wake_that_fails_after_the_model_wrote_is_not_owed_again(monkeypatch, rewake):
    """The agent read the notice at the turn's start; what failed is a later model call."""
    if rewake:  # a cancelled turn left it unread, and KAS starts a turn to deliver it
        _feed(_turn_start("t1"), _job("completed"), _row(buffered=True), _turn_end("cancelled"))
    else:
        _feed(_turn_start("t1"), _turn_end(), _job("completed"), _row())
    assert _opens(_turn_start()) is True
    _feed(_says(), _says("tool_call"), _turn_end("error"))
    assert bt.STORE.end_heard(SID, "job-a") is True
    monkeypatch.setattr(bt, "WAKE_GRACE_SECS", 0.0)
    assert bt.STORE.missed_ends(SID) == []


@pytest.mark.parametrize("answered_first", [False, True])
def test_a_notice_read_before_its_row_arrives_is_no_unread_one(answered_first):
    """KAS hands the notice to the model at once and sends the row after a file write."""
    notes = JobNotes()
    notes.prompt_started()
    notes.read("n1")
    if answered_first:
        notes.answered()
    notes.arrived("n1", "job-a", buffered=True, ended=True)
    assert notes.unread_ends() == [] and notes.end_wait("w1") is False
    assert notes.pending is not answered_first
    notes.answered()
    notes.turn_ended(failed=True)
    assert list(notes.heard) == ["job-a"] and notes.missed(float("inf"), 30.0) == []


def test_a_notice_read_before_its_row_is_missed_when_that_model_call_fails():
    notes = JobNotes()
    notes.prompt_started()
    notes.read("n1")
    notes.arrived("n1", "job-a", buffered=True, ended=True)
    notes.turn_ended(failed=True)
    assert notes.missed(float("inf"), 30.0) == ["job-a"]


def test_a_job_that_ends_long_into_an_idle_session_still_opens_its_turn(monkeypatch):
    """The ordinary long job: the chat has been idle for minutes when it ends."""
    clock = ManualClock()
    clock.install(monkeypatch, job_notes)
    notes = JobNotes()
    notes.prompt_started()
    notes.turn_ended(failed=False)
    clock.advance(600.0)
    notes.arrived("n1", "job-a", buffered=False, ended=True)
    clock.advance(1.0)
    assert notes.engine_turn_started(30.0) == ("job-a", True)


@pytest.mark.parametrize("kind", ["agent_message_chunk", "agent_thought_chunk", "tool_call"])
def test_the_store_says_which_ends_the_agent_heard(kind):
    _feed(_turn_start("t1"), _job("completed"), _row(buffered=True), _job("completed", "job-b"))
    _feed(_row("job-b", buffered=True))
    assert bt.STORE.end_heard(SID, "job-a") is False
    _feed(_info(kind="steering_injected", messageId="notify-job-job-a"))
    assert bt.STORE.end_heard(SID, "job-a") is False
    _feed(_says(kind))
    assert bt.STORE.end_heard(SID, "job-a") is True
    # A cancelled turn left the other unread; the turn KAS starts then delivers it.
    _feed(_turn_end("cancelled"), _turn_start())
    assert bt.STORE.end_heard(SID, "job-b") is False
    _feed(_turn_end())
    assert bt.STORE.end_heard(SID, "job-b") is True


def test_a_check_in_the_agent_read_is_not_its_jobs_end():
    _feed(_job("running"), _check_in(), _turn_start(), _turn_end())
    assert bt.STORE.end_heard(SID, "job-a") is False


def test_a_notice_in_the_model_call_that_lost_the_network_is_missed(monkeypatch):
    # KAS puts the held notice into the call that then fails: it says it was read.
    monkeypatch.setattr(bt, "WAKE_GRACE_SECS", 0.0)
    _feed(_turn_start("t1"), _job("running"), _job("completed"), _row(buffered=True))
    _feed(_info(kind="steering_injected", messageId="notify-job-job-a"), _turn_end("error"))
    assert [t.id for t in bt.STORE.missed_ends(SID)] == ["job-a"]


def test_the_store_names_the_tasks_an_errored_turn_dropped(monkeypatch):
    _feed(_turn_start("t1"), _job("running"), _job("completed"), _row(buffered=True))
    _feed(_turn_end("error"), _info(kind="steering_cleared", messageIds=["notify-job-job-a"]))
    assert bt.STORE.notes_pending(SID) is True
    assert bt.STORE.missed_ends(SID) == []
    monkeypatch.setattr(bt, "WAKE_GRACE_SECS", 0.0)
    assert [t.id for t in bt.STORE.missed_ends(SID)] == ["job-a"]
    bt.STORE.note_told(SID)
    assert bt.STORE.notes_pending(SID) is False


def test_a_dead_engines_notices_are_forgotten():
    kbj.observe_frame(SID, _job("completed"), "rt-1")
    kbj.observe_frame(SID, _row(buffered=True), "rt-1")
    bt.STORE.runtime_exited("rt-1", "gone")
    assert bt.STORE.notes_pending(SID) is False
