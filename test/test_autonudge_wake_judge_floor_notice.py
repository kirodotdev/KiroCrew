"""The judge's transcript notice on a tick that judged QUIET and still delivered a turn.

Two QUIET branches fire anyway (the quiet-streak floor, and a quiet whose state did
not persist); their notice must say why. Drives the real tick and ``nudge.wake`` point.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from unittest.mock import patch

import pytest
from autonudge_wake_judge_helpers import _restore_judge_process_globals  # noqa: F401 - fixture
from autonudge_wake_judge_helpers import _loop, answers
from test_autonudge_wake_judge_tick import _service

from kiro_crew.autonudge import AutoNudgeService, NudgeLoop
from kiro_crew.decisions.points import nudge_wake as point


def _armed() -> tuple[AutoNudgeService, NudgeLoop, list[str]]:
    svc = _service()
    sink: list[str] = []

    async def collect(loop: NudgeLoop, targets: list[str]) -> tuple[list[dict], int, dict]:
        item = {"source": "session:chat-2-2", "kind": point.KIND_TRANSCRIPT_TAIL}
        return [{**item, "age_s": 1.0, "text": "WORKING: still building"}], 0, {}

    async def emit(loop: NudgeLoop, line: str) -> None:
        sink.append(line)

    svc._collect_judge_evidence = collect
    svc._emit_judge_notice = emit
    svc._persist_soon = lambda: None  # type: ignore[method-assign]
    return svc, _loop({"wake_when": "RULING", "quiet_when": "WORKING"}), sink


def _tick(svc: AutoNudgeService, loop: NudgeLoop) -> Any:
    async def decide(*args: Any, **kwargs: Any) -> Any:
        return answers()  # a confident QUIET

    with (
        patch("kiro_crew.decisions.is_enabled", lambda *a, **k: True),
        patch("kiro_crew.decisions.decide", decide),
    ):
        return asyncio.run(svc._judge_tick_is_quiet(loop))


def _unexplained(line: str) -> bool:
    """A notice that says quiet and gives no reason for the turn that follows it."""
    return "quiet" in line and "delivering anyway" not in line


def test_a_quiet_watch_s_floor_ticks_explain_the_turn_they_deliver() -> None:
    """Twenty quiet ticks at the shipped floor of 10: the 10th and 20th deliver and say why.

    The 9th and 11th (and every other) tick withhold their turn and keep the plain line.
    """
    svc, loop, sink = _armed()
    floor = svc._judge_quiet_streak_floor()
    fired: list[int] = []
    for n in range(2 * floor):
        if _tick(svc, loop) is False:
            fired.append(n)
            loop.judge_wake_pending = False  # the owed turn was delivered
    assert len(sink) == 2 * floor, "one notice per verdict"
    assert fired == [floor - 1, 2 * floor - 1], "only each floor-th quiet verdict delivers"
    unexplained = [sink[n] for n in fired if _unexplained(sink[n])]
    assert unexplained == [], f"{len(unexplained)} delivered tick(s) read only 'quiet'"
    assert f"{floor} quiet verdicts in a row" in sink[fired[0]]
    # Every other tick withheld its turn, and its line stays the plain quiet line.
    assert all(_unexplained(sink[n]) for n in range(len(sink)) if n not in fired)


def test_a_floor_notice_counts_the_streak_that_reached_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A streak that ran past the floor (the floor was lowered under it) is named as run."""
    svc, loop, sink = _armed()
    floor = svc._judge_quiet_streak_floor()
    loop.judge_quiet_streak = floor + 2
    with caplog.at_level(logging.INFO, logger="kiro_crew.autonudge"):
        assert _tick(svc, loop) is False, "a streak past the floor delivers"
    assert f"{floor + 3} quiet verdicts in a row" in sink[0], sink[0]
    # The log line a reader greps for says the same count as the notice.
    logged = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.autonudge"]
    assert any(f"after {floor + 3} quiet verdicts" in m for m in logged), logged


def test_a_quiet_that_did_not_persist_explains_the_turn_it_delivers() -> None:
    svc, loop, sink = _armed()

    async def refuse(**_kwargs: Any) -> None:
        raise OSError("disk is gone")

    svc._persist_locked = refuse  # type: ignore[method-assign]
    assert _tick(svc, loop) is False, "the failed write fires the tick"
    assert len(sink) == 1
    assert not _unexplained(sink[0]), sink[0]
