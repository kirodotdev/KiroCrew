"""The ``workers`` fold's ``last_said`` joins a reply the runner logged in parts.

A worker that ends its text with a URL, a path or a commit sha and then calls a tool
(its ``work_report``, say) has that last run held by the stream redactor at the tool
call. The runner flushes the row without it, as one ``message/sent``, and logs the run
it gives back once it settles as a SECOND ``message/sent`` under the same turn and the
same model call (``turn_reply_seams._log_given_back``). The chat row shows the whole
line; the ``workers`` fold took the last line of the newest entry alone, so the Bot's
Dashboard showed the bare URL, path or sha as what the worker last said.

The first test drives the real ``_run_chat`` through ``turn_harness.run_turn`` and pins
the split; the second folds those two bodies, as the emitter writes them, through the
real ``worker`` fold over a real crew log.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from turn_harness import TurnScript, run_turn

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import projection_workers as pw
from kiro_crew.crew_log import schema as lg
from kiro_crew.crew_log.projection_values import TEXT_LIMIT

MATE = "member-dm:tide"

#: Last lines a worker commonly writes just before its final tool call.
LINES = (
    "Opened the PR: https://github.com/kirodotdev/KiroCrew/pull/49110",
    "Pushed the fix as commit 3f9a2c1d4e5b6a7c8d9e0f1a2b3c4d5e6f7a8b9c",
    "The fix is in src/kiro_crew/crew_log/emit_text.py",
)


async def _sent_parts(line: str) -> tuple[list[tuple[str, int]], list[str]]:
    """The ``message/sent`` bodies with the step each names, and the saved rows, of
    one turn that writes *line*, calls a tool and ends."""
    events = [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text=line),
        AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="tc-1", title="work_report", tool_kind="other"),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]
    record = await run_turn(TurnScript(events=events))
    calls = record.crew("on_message_sent")
    parts = [(call.kwargs.get("text") or "", call.kwargs.get("step") or 0) for call in calls]
    rows = [row["content"] for row in record.rows("assistant")]
    return [part for part in parts if part[0]], rows


async def _sent_bodies(line: str) -> list[str]:
    parts, _rows = await _sent_parts(line)
    return [body for body, _step in parts]


@pytest.mark.parametrize("line", LINES)
@pytest.mark.asyncio
async def test_the_runner_logs_a_held_tail_as_a_second_message_sent(line: str) -> None:
    parts, rows = await _sent_parts(line)
    assert rows == [line], "the chat row is the whole line"
    bodies = [body for body, _step in parts]
    assert len(bodies) == 2 and "".join(bodies) == line, bodies
    # The emitter resolves an unnamed step (0) to the call the turn is on, so both
    # parts land under one model call only when they name the same step.
    assert len({step for _body, step in parts}) == 1, parts


@pytest.fixture
def _home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    crew_log.forget_slot_folds()
    yield
    crew_log.forget_slot_folds()


_n = iter(range(10_000))


def _unit(slot: str, entries: list[tuple[str, dict[str, Any]]], *, parent: str = "") -> str:
    unit = f"s-split-{next(_n)}"
    handle = CrewLog.create(lg.KIND_SESSION, unit, owner="raymond", agent="kirocrew", slot=slot)
    opened: dict[str, Any] = {"agent": "kirocrew", "slot": slot, "model": "", "cwd": "/tmp"}
    opened.update({"owner": "raymond", "resumed": False})
    if parent:
        opened["parent"] = {"slot": parent}
    handle.append("session/opened", opened, src="gateway")
    for entry_type, data in entries:
        handle.append(entry_type, data, src="gateway")
    handle.release_ownership()
    return unit


def _last_said(worker_entries: list[tuple[str, dict[str, Any]]]) -> str:
    mate = _unit(MATE, [("session/spawned", {"child": {"slot": "w1"}})])
    worker = _unit("w1", worker_entries, parent=MATE)
    own = crew_log.fold_slot_warm("workers", (mate,), slot=MATE).state
    fold = crew_log._FOLDS["worker"]
    value = fold.render(crew_log.fold_slot_warm("worker", (worker,), slot="w1").state)
    (row,) = pw.merge_render(own, MATE, {"w1": value})["items"]
    return row["last_said"]


def _start() -> list[tuple[str, dict[str, Any]]]:
    return [
        ("message/received", {"turn": 1, "role": "user", "source": "crew", "text": "go"}),
        ("turn/started", {"turn": 1, "actor": "crew", "depth": 1}),
    ]


@pytest.mark.parametrize("line", LINES)
@pytest.mark.asyncio
async def test_last_said_is_the_whole_last_line_of_a_reply_logged_in_parts(
    line: str, _home: None
) -> None:
    bodies = await _sent_bodies(line)
    # As the emitter writes them: the row's flush takes the turn's current step, and
    # the give-back passes the step recorded at the cut, which is the same model call.
    parts = [("message/sent", {"turn": 1, "step": 1, "text": body}) for body in bodies]
    done = ("turn/completed", {"turn": 1, "stop_reason": "end_turn"})
    assert _last_said(_start() + parts + [done]) == line


def test_a_later_model_call_still_replaces_the_last_line(_home: None) -> None:
    said = [
        ("message/sent", {"turn": 1, "step": 1, "text": "Opened the PR: "}),
        ("message/sent", {"turn": 1, "step": 1, "text": "https://example.com/pull/1"}),
        ("message/sent", {"turn": 1, "step": 2, "text": "All checks pass."}),
    ]
    assert _last_said(_start() + said) == "All checks pass."


def test_a_turn_run_again_does_not_join_the_earlier_reply(_home: None) -> None:
    said = [
        ("message/sent", {"turn": 1, "step": 1, "text": "Opened the PR: https://x/pull/1"}),
        ("turn/completed", {"turn": 1, "stop_reason": "end_turn"}),
        ("turn/started", {"turn": 1, "actor": "crew", "depth": 1}),
        ("message/sent", {"turn": 1, "step": 1, "text": "Regenerated answer."}),
    ]
    assert _last_said(_start() + said) == "Regenerated answer."


#: Free text past every clamp the ``worker`` fold applies, in the widest UTF-8 character
#: (4 bytes): the fold clamps by CHARACTERS, so this is the width its byte cost is
#: measured at, as ``_SLOT_FOLD_ROW_BYTES`` says.
_WIDE = "\U0001f600" * 2_000
_OWNER = {"owner": "raymond", "resumed": False}


def _widest_cell(text: str) -> tuple[dict[str, Any], int]:
    """A ``worker`` cell with every text cell and the reply tail at its clamp in
    *text*, and what it weighs the way ``_SLOT_FOLD_ROW_BYTES`` is measured."""
    slot = _WIDE[:TEXT_LIMIT]
    entries: list[tuple[str, dict[str, Any]]] = [
        # A later opener of the same slot renames its agent, so it lands at its clamp too.
        ("session/opened", {"agent": text, "slot": slot, "model": "", "cwd": "/tmp", **_OWNER}),
        ("message/received", {"turn": 1, "role": "user", "source": "crew", "text": text}),
        ("turn/started", {"turn": 1, "actor": "crew", "depth": 1}),
        ("message/sent", {"turn": 1, "step": 1, "text": text}),
        (
            "work/recorded",
            {
                "slot": slot,
                "actor": "worker",
                "by": slot,
                "action": "report",
                "item_id": "it-0",
                "status": "progress",
                "summary": text,
            },
        ),
        ("turn/completed", {"turn": 1, "stop_reason": text}),
        ("session/closed", {"reason": text}),
    ]
    worker = _unit(slot, entries, parent=_WIDE)
    state = crew_log.fold_slot_warm("worker", (worker,), slot=slot).state
    assert len(state["said_tail"]) == pw.WORKERS_TEXT_LIMIT * 8, "the tail is not at its clamp"
    # The opener's parent slot is read at TEXT_LIMIT before the row clamp applies.
    assert len(state["parent"]) == TEXT_LIMIT, "the parent is not at its clamp"
    assert state["row"]["closed_reason"] and state["row"]["report"], "a text cell stayed empty"
    return state, len(json.dumps(state, ensure_ascii=False).encode("utf-8"))


def test_the_worker_cells_charge_covers_its_widest_row(_home: None) -> None:
    """MUTATION-SENSITIVE: the ``worker`` row cost is its cell at every clamp.

    The one cell holds one row and the reply tail a split reply joins onto, so a
    one-line reply leaves that tail at its clamp. The recorded figure must be at least
    the measured cell and within 10% of it, so a tail or clamp widened or dropped
    without re-measuring fails here.
    """
    state, measured = _widest_cell(_WIDE)
    recorded = crew_log.slot_fold_row_bytes("worker")
    assert measured <= recorded <= 1.1 * measured, (
        f"a worker cell at every clamp weighs {measured:,} bytes against the recorded "
        f"{recorded:,}; re-measure and update _SLOT_FOLD_ROW_BYTES"
    )
    assert measured <= crew_log.slot_fold_cell_bytes("worker", state)


def test_a_worker_cell_of_escaped_characters_stays_under_its_charge(_home: None) -> None:
    """A control character survives the fold's clamps and serializes as a 6-byte
    escape, wider than the 4-byte character the row cost is measured in. The cell's
    charge, its row plus the header row, still covers it."""
    state, measured = _widest_cell("\x01" * 2_000)
    assert measured > crew_log.slot_fold_row_bytes("worker"), "this text is not the wider one"
    assert measured <= crew_log.slot_fold_cell_bytes("worker", state)


def test_a_part_of_an_unreadable_call_does_not_stand_for_it(_home: None) -> None:
    said = [
        ("message/sent", {"turn": 1, "step": 1, "chunks": [7, 8], "chars": 90000}),
        ("message/sent", {"turn": 1, "step": 1, "text": "https://example.com/pull/1"}),
    ]
    assert _last_said(_start() + said) == ""
