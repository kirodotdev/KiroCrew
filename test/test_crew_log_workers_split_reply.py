"""A worker's ``last_said`` is the whole last line of a reply the runner logged in parts.

A reply whose text ends in a run the live redactor holds back (a URL, a commit sha, a
path) and then calls a tool reaches the crew log as two ``message/sent`` of ONE model
call: the segment flush writes the row without the run, naming no step (the emitter
gives it the call the turn is on), and the give-back writes the run under the step that
call started with. The chat row shows the whole line, so the Bot's Dashboard must too.

The first test pins that split on the real runner. The others write those parts
through the real emitter the way its two callers do and fold the worker's real log the
way the ``workers`` read folds it.
"""

from __future__ import annotations

from typing import Any

import pytest
from crew_log_drain import assert_drained, settle
from turn_harness import TurnScript, run_turn

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.crew_log import CrewLog, emit
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import projection_workers as pw
from kiro_crew.crew_log import schema as lg

MATE = "member-dm:tide"
WORKER = "chat-worker-1"
WORKER_SID = "acp-worker-1"

#: Last lines a worker writes just before its final tool call, split where the runner
#: splits them.
PARTS = (
    ("Opened the PR: ", "https://github.com/kirodotdev/KiroCrew/pull/49110"),
    ("Pushed the fix as commit ", "3f9a2c1d4e5b6a7c8d9e0f1a2b3c4d5e6f7a8b9c"),
    ("The fix is in ", "src/kiro_crew/crew_log/emit_text.py"),
)


@pytest.mark.parametrize("parts", PARTS, ids=["url", "sha", "path"])
@pytest.mark.asyncio
async def test_the_runner_logs_a_held_run_after_the_row_it_was_cut_from(parts):
    line = "".join(parts)
    events = [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text=line),
        AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="tc-1", title="work_report", tool_kind="other"),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]
    record = await run_turn(TurnScript(events=events))
    assert [row["content"] for row in record.rows("assistant")] == [line]
    assert [call.kwargs.get("text") for call in record.crew("on_message_sent")] == list(parts)


@pytest.fixture
def _emitting(tmp_path, _floor_monkeypatch):
    """The real emitter writing into a private data home."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    emit.reset_caches()
    crew_log.forget_slot_folds()
    yield
    settle()
    emit.reset_caches()
    crew_log.forget_slot_folds()


def _reply(turn: int, head: str, run: str = "") -> None:
    """One model call's reply as the runner logs it: the row, then the run given back."""
    step = emit.on_step_started(WORKER_SID, turn)
    emit.on_message_sent(WORKER_SID, turn, text=head)
    if run:
        emit.on_message_sent(WORKER_SID, turn, step=step, text=run)


def _last_said() -> str:
    """The worker's ``last_said`` on its creator's Dashboard, folded as the read folds it."""
    assert_drained()
    mate = f"s-mate-{WORKER}"
    handle = CrewLog.create(lg.KIND_SESSION, mate, owner="default", agent="kirocrew", slot=MATE)
    opened: dict[str, Any] = {"agent": "kirocrew", "slot": MATE, "model": "", "cwd": "/w"}
    handle.append("session/opened", {**opened, "owner": "default", "resumed": False}, src="gateway")
    handle.append("session/spawned", {"child": {"slot": WORKER}}, src="gateway")
    handle.release_ownership()
    own = crew_log.fold_slot_warm("workers", (mate,), slot=MATE).state
    cell = crew_log.fold_slot_warm("worker", (WORKER_SID,), slot=WORKER).state
    (row,) = pw.merge_render(own, MATE, {WORKER: crew_log._FOLDS["worker"].render(cell)})["items"]
    return row["last_said"]


def _worker_turn() -> None:
    """The worker's session opened under its creator, given its task, and its turn begun."""
    emit.on_session_opened(WORKER_SID, agent="kirocrew-worker", slot=WORKER, parent_slot=MATE)
    emit.on_message_received(WORKER_SID, 1, role="user", text="Fix it.", source="crew")
    emit.on_turn_started(WORKER_SID, 1, "crew")


@pytest.mark.parametrize("parts", PARTS, ids=["url", "sha", "path"])
def test_last_said_is_the_whole_line_of_a_reply_logged_in_parts(parts, _emitting):
    _worker_turn()
    _reply(1, *parts)
    emit.on_turn_completed(WORKER_SID, 1, stop_reason="end_turn")
    assert _last_said() == "".join(parts)


def test_a_given_back_run_does_not_stand_for_a_call_stored_as_chunks(_emitting):
    _worker_turn()
    _reply(1, "x" * (lg.MAX_ENTRY_BYTES + 1000), "https://example.com/pull/1")
    assert _last_said() == ""


def test_a_later_model_call_still_replaces_the_line(_emitting):
    _worker_turn()
    _reply(1, *PARTS[0])
    _reply(1, "All checks pass.")
    assert _last_said() == "All checks pass."


def test_a_turn_run_again_does_not_join_the_earlier_reply(_emitting):
    _worker_turn()
    _reply(1, "Opened the PR: https://example.com/pull/1")
    emit.on_turn_completed(WORKER_SID, 1, stop_reason="end_turn")
    emit.on_turn_started(WORKER_SID, 1, "crew", attempt=2)
    _reply(1, "Regenerated answer.")
    assert _last_said() == "Regenerated answer."
