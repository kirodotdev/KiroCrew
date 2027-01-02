"""KAS background jobs: a job's wake turn is read whatever frames come before it.

KAS sends state between a job's notification row and the turn it starts for it: the end
of the turn that was running, its usage, the context size, the focus, another job's
card. Taken as "the turn is not coming", such a frame left the turn with no reader, so
an ask in it waited for an answer nobody gave. The frame orders below are the ones KAS
0.66.179 sent in live runs.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_kas_background_jobs import _collect, _feed, _session, _stop
from test_kas_background_jobs_check_in import _permission

from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.acp.session_handle_agent_turns import KasJobsFrameQueue
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, JsonRpcMessage
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import held_job_notices as held
from kiro_crew.agent_sdk import pending_wakes
from kiro_crew.testing.wait import async_wait_until, await_until

SID = "sess-job"


@pytest.fixture(autouse=True)
def _a_running_job():
    """KAS reports each job before any notice of it, so the session has a record."""
    bt.STORE.upsert(SID, bt.BACKEND_KAS, "j1", status=bt.STATUS_RUNNING)


def _raw(update: dict) -> dict:
    return {"method": "session/update", "params": {"sessionId": SID, "update": update}}


def _info(kind: str, **kiro: Any) -> dict:
    return _raw({"sessionUpdate": "session_info_update", "_meta": {"kiro": {"kind": kind, **kiro}}})


def _row(job: str = "j1", *, held: bool = False, check_in: int = 0) -> dict:
    note: dict[str, Any] = {"notifyId": f"notify-job-{job}"}
    if check_in:
        note["notifyId"] += f"-check-in-{check_in}"
    else:
        note["jobId"] = job
    if held:
        note["bufferOnly"] = True
    return _raw(
        {
            "sessionUpdate": "user_message_chunk",
            "content": {"type": "text", "text": "[JOB NOTIFICATION] ..."},
            "_meta": {"kiro": {"notification": note, "source": "steer"}},
        }
    )


def _card(job: str) -> dict:
    meta = {"job": {"id": job, "kind": "shell", "end": {"status": "completed"}}}
    return _raw({"sessionUpdate": "tool_call_update", "toolCallId": job, "_meta": {"kiro": meta}})


def _job_update(job: str) -> dict:
    params = {"sessionId": SID, "id": job, "kind": "shell", "status": "completed"}
    return {"method": "_kiro/job/update", "params": params}


def _read(job: str = "j1") -> dict:
    return _info("steering_injected", messageId=f"notify-job-{job}")


def _cleared(*job_ids: str) -> dict:
    return _info("steering_cleared", messageIds=[f"notify-job-{j}" for j in job_ids])


def _end(stop_reason: str = "end_turn") -> dict:
    return _info("turn_end", stopReason=stop_reason)


_START = _info("turn_start", turnStart=True)
_PROMPT = _info("turn_start", turnStart=True, userMessageTag="prompt_1")

#: Every frame KAS sent, or can send, on a session between a job's row and its turn.
_BETWEEN = {
    "context_usage": _info("context_usage", usagePercentage=12),
    "focus_update": _info("focus_update", title="t"),
    "session_usage": _info("session_usage"),
    "turn_completion": _info("turn_completion"),
    "user_message_id_assigned": _info("user_message_id_assigned"),
    "steering_queued": _info("steering_queued", messageId="steer-1"),
    "a_persons_steer_read": _info("steering_injected", messageId="steer-1"),
    "clear_of_nothing": _cleared(),
    "clear_of_a_persons_steer": _info("steering_cleared", messageIds=["steer-1"]),
    "usage_update": _raw({"sessionUpdate": "usage_update"}),
    "config_option_update": _raw({"sessionUpdate": "config_option_update"}),
    "commands_update": _raw({"sessionUpdate": "available_commands_update"}),
    "late_text": _raw({"sessionUpdate": "agent_message_chunk", "content": {"text": "x"}}),
    "a_persons_row": _raw({"sessionUpdate": "user_message_chunk", "content": {"text": "x"}}),
    "another_jobs_card": _card("j2"),
    "another_jobs_update": _job_update("j2"),
    "another_jobs_held_row": _row("j2", held=True),
    "documents_changed": {"method": "_kiro/steering/documents_changed", "params": {}},
    "a_request": {"id": 7, "method": "fs/read_text_file", "params": {"sessionId": SID}},
    "a_response": {"id": 8, "result": {}},
}


def _see(*frames: dict) -> list[bool]:
    """Observe *frames* in order; for each ``turn_start``, whether it is a job's wake."""
    wakes: list[bool] = []
    for raw in frames:
        msg = JsonRpcMessage.from_dict(raw)
        jobs.observe_frame(SID, msg)
        if raw in (_START, _PROMPT):
            wakes.append(bt.STORE.is_job_wake(SID, msg))
    return wakes


@pytest.mark.parametrize("name", sorted(_BETWEEN))
def test_no_frame_before_the_turn_takes_the_jobs_wake_back(name):
    between = _BETWEEN[name]
    assert _see(_row(), between, _START) == [True]
    # A check-in's too, and what a turn that ended left unread.
    assert _see(_end(), _row(check_in=1), between, _START, _end()) == [True]


@pytest.mark.parametrize("name", sorted(set(_BETWEEN) - {"another_jobs_held_row"}))
def test_the_same_frames_make_no_wake_of_a_workflow_steps_turn(name):
    between = _BETWEEN[name]
    # No notice waits: before any job, and once each one's turn has come.
    assert _see(_end(), between, _START, _end()) == [False]
    assert _see(_row(), _START, _end(), between, _START) == [True, False]


def test_a_job_that_ends_as_the_turn_does_wakes_the_chat():
    # The turn made its last model call before the notice came: it ends without it.
    ends = (_end(), _info("context_usage"), _START, _read(), _end(), _START)
    assert _see(_PROMPT, _row(held=True), *ends) == [False, True, False]


def test_a_held_row_that_comes_after_its_turns_end_wakes_the_chat():
    # KAS saves the row aside, so the turn's end can overtake it.
    rest = (_info("context_usage"), _row(held=True), _START, _read(), _end(), _START)
    assert _see(_PROMPT, _end(), *rest) == [False, True, False]


def test_a_stopped_turns_notice_wakes_the_chat_once():
    # KAS clears it and starts the turn, and reports no read of it there.
    stopped = (_end("cancelled"), _cleared("j1"), _info("focus_update"), _START, _end())
    assert _see(_PROMPT, _row(held=True), *stopped, _START) == [False, True, False]


def test_a_failed_turns_notice_wakes_nothing():
    assert _see(_PROMPT, _row(held=True), _end("error"), _cleared("j1"), _START) == [False, False]


def test_a_result_whose_row_comes_after_the_failed_turns_end_goes_with_the_next_prompt():
    assert _see(_PROMPT, _end("error"), _row(held=True), _cleared("j1"), _START) == [False, False]
    assert held.carry_owed(SID) == ["[JOB NOTIFICATION] ..."]


def test_a_result_whose_row_comes_after_another_turns_end_is_owed_to_no_prompt():
    late = (_end("cancelled"), _row(held=True), _cleared("j1"), _START)
    assert _see(_PROMPT, *late) == [False, True]
    assert held.carry_owed(SID) == []


def test_a_notice_the_running_turn_read_wakes_nothing():
    assert _see(_PROMPT, _row(held=True), _read(), _end(), _START) == [False, False]


def test_a_read_reported_before_its_row_leaves_nothing_waiting():
    # KAS clears the notice from its buffer at the turn's end and starts no turn for it.
    late = (_PROMPT, _read(), _row(held=True))
    assert _see(*late, _end(), _cleared("j1"), _START) == [False, False]
    assert SID not in held._HELD  # nor does it end a later `wait`


def test_two_jobs_one_turn_reads_make_one_wake():
    assert _see(_PROMPT, _row("j1", held=True), _row("j2", held=True), _end(), _START) == [
        False,
        True,
    ]
    bt.STORE.note_wake_reason(SID, "job_end")
    bt.STORE.take_wake(SID)
    assert bt.STORE.wake_origin(SID) == {"reason": "job_end", "task_id": "j1"}
    assert _see(_read("j1"), _read("j2"), _end(), _START) == [False]


def test_a_job_that_ends_behind_a_check_in_names_the_turn():
    assert _see(_row("j1", check_in=1), _row("j2"), _START) == [True]
    bt.STORE.note_wake_reason(SID, "job_end")
    bt.STORE.take_wake(SID)
    assert bt.STORE.wake_origin(SID) == {"reason": "job_end", "task_id": "j2"}


def test_a_row_a_load_brings_waits_for_a_turn_that_leaves_it_unread():
    # A lost job's notice after ``session/load``: no turn follows it by itself, and the
    # next prompt's turn reads it.
    assert _see(_row(held=True), _START) == [False]
    assert _see(_read(), _end(), _START) == [False]


def test_the_engines_exit_forgets_what_waited():
    bt.STORE.upsert(SID, bt.BACKEND_KAS, "j1", runtime_tag="kas-1", status=bt.STATUS_COMPLETED)
    _see(_row())
    bt.STORE.runtime_exited("kas-1", "The engine stopped.")
    assert _see(_START) == [False]


def test_a_job_the_model_stopped_leaves_another_jobs_wake():
    bt.STORE.upsert(SID, bt.BACKEND_KAS, "j2", status=bt.STATUS_CANCELLED, stop_reason="model")
    assert _see(_row("j1"), _row("j2"), _START) == [True]


def test_a_held_result_of_a_job_the_model_stopped_waits_for_no_wake():
    bt.STORE.upsert(SID, bt.BACKEND_KAS, "j2", status=bt.STATUS_CANCELLED, stop_reason="model")
    assert _see(_PROMPT, _row("j2", held=True), _end(), _START) == [False, False]
    assert held.owe_unread(SID) is False


def test_a_prompts_turn_is_no_wake_and_reads_what_waited():
    assert _see(_row(), _PROMPT, _end(), _START) == [False, False]


def test_a_held_row_with_no_id_waits_for_nothing():
    row = _row(held=True)
    del row["params"]["update"]["_meta"]["kiro"]["notification"]["notifyId"]
    assert _see(_PROMPT, row, _end(), _START) == [False, False]


@pytest.fixture
def most(monkeypatch) -> int:
    """The limit of one session's record, with nothing dropped yet."""
    monkeypatch.setattr(pending_wakes, "_dropped", 0)
    return pending_wakes.NOTICES_MAX


def test_past_the_limit_the_turn_keeps_its_origin_and_the_rest_are_counted(most, caplog):
    rows = [_row(f"n{n}") for n in range(most + 5)]
    assert _see(*rows, rows[0], _START, _START) == [True, False]
    bt.STORE.note_wake_reason(SID, "job_end")
    bt.STORE.take_wake(SID)
    assert bt.STORE.wake_origin(SID) == {"reason": "job_end", "task_id": "n0"}
    assert len(bt.STORE.wake_ended_ids(SID)) == most
    said = [r.args for r in caplog.records if r.name == pending_wakes.__name__]
    assert said == [(most, n) for n in (1, 2, 4)]


def test_only_reads_with_no_row_yet_are_kept_and_no_more_than_the_limit(most, caplog):
    # A read and its row settle each other, whichever comes first, and leave room.
    _see(_PROMPT, _row(held=True), _read())
    for n in range(most + 1):
        _see(_read(f"n{n}"), _row(f"n{n}", held=True))
    assert not caplog.records and SID not in held._HELD
    _see(*(_info("steering_injected", messageId=f"steer-{n}") for n in range(most + 1)))
    assert [r.args for r in caplog.records] == [(most, 1)]


def test_a_failed_turn_past_the_limit_still_owes_its_first_results(most):
    rows = [_row(f"n{n}", held=True) for n in range(most + 1)]
    _see(_PROMPT, *rows, _end("error"), _cleared(*(f"n{n}" for n in range(most + 1))))
    assert list(held._HELD[SID]) == [f"notify-job-n{n}" for n in range(most)]
    assert len(held.carry_owed(SID)) == most


@pytest.mark.usefixtures("most")
def test_a_result_past_the_limit_is_not_told_again_at_the_sessions_end(monkeypatch):
    """KAS's turn told of both, and its record names the first alone."""
    monkeypatch.setattr(pending_wakes, "NOTICES_MAX", 1)
    _see(_row("j1"), _row("j2"), _START)
    bt.STORE.take_wake(SID)
    assert held.owe_unread(SID) is False


@pytest.mark.usefixtures("most")
def test_a_held_result_past_the_limit_ends_its_wait_and_is_not_told_again(monkeypatch):
    monkeypatch.setattr(pending_wakes, "NOTICES_MAX", 1)
    _see(_PROMPT, _row("j1", held=True))
    assert held.take_for_wait(SID, "wait-1")
    _see(_row("j2", held=True))
    assert held.take_for_wait(SID, "wait-2")
    _see(_end(), _START)
    bt.STORE.take_wake(SID)
    assert held.owe_unread(SID) is False


@pytest.mark.asyncio
async def test_an_ask_in_the_turn_of_a_job_that_ended_with_the_last_one_reaches_the_chat():
    """Through the real reader loop: the wake turn is read, so its ask is answered."""
    rt, reader, proc, handle, task = await _session(KasJobsFrameQueue())
    calls: list[str] = []
    try:
        handle.watch_agent_turns(lambda: calls.append("turn"))
        for frame in (_row(), _START, _row("j2", held=True), _end()):
            _feed(reader, frame)
        await async_wait_until(lambda: calls == ["turn"], describe=lambda: "the first wake")
        first = await await_until(
            asyncio.ensure_future(_collect(handle.stream_unsolicited())), what="the first wake"
        )
        assert first[-1].kind == EVENT_COMPLETE
        for frame in (_info("context_usage"), _START, _read("j2"), _permission(9, "tc-commit")):
            _feed(reader, frame)
        await async_wait_until(lambda: len(calls) == 2, describe=lambda: "the second wake")
        stream = handle.stream_unsolicited()
        seen = None
        async for event in stream:
            seen = event
            if event.kind in (EVENT_PERMISSION_REQUEST, EVENT_COMPLETE):
                break
        await stream.aclose()
    finally:
        await _stop(task)
    assert seen is not None and seen.kind == EVENT_PERMISSION_REQUEST
