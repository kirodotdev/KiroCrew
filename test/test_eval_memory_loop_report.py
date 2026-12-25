"""``EvalRunner``'s memory loop between sessions, as the report shows it.

After each session the runner appends the session's turns to the conversation log,
and before each next session it runs one consolidation pass, so that session's
context carries what was learned. ``HistoryConsolidator._consolidate`` reports most failures by returning,
not raising: an unusable or empty extraction reply, a turn that raised inside the
stream, and a refused span all return with the rows still unconsolidated. The
runner counts every one of them, and names a refusal caused by automatic memory
writes being off as that setting instead. The appends take the transcript's file
lock off the event loop, so the strict on-loop discipline (``KIROCREW_DEV_MODE=1``)
runs the whole scenario. The real runner, log and consolidator run here; only the
model is scripted.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from typing import Any
from unittest.mock import patch

import pytest

from kiro_crew.acp.types import AcpEvent as LLMEvent
from kiro_crew.config.loader import update_config_locked
from kiro_crew.eval.runner import EvalRunner, format_results, merge_repeats
from kiro_crew.eval.scenario import Assertion, AssertionType, Scenario, Session, Turn
from kiro_crew.history import ConversationLog
from kiro_crew.history_consolidation_span import _CONSOLIDATION_PROMPT_BUDGET_CHARS
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK

#: The consolidation passes here are background helper turns, which are refused while
#: the host's memory posture is critical (see ``ample_host_free_memory``).
pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

_GOOD_JSON = json.dumps(
    {
        "history_entry": "The user's favourite colour is teal.",
        "preferences": "# User Preferences\n- Favourite colour: teal\n",
    }
)
_WARNING = "consolidation failure(s)"
_WRITES_OFF = (
    "automatic memory writes are off (memory.writes_enabled), "
    "which stopped at least one consolidation pass"
)


class _Provider:
    """Scenario sessions answer in text; the consolidation session answers per *mode*."""

    cwd = ""
    model_pin_refused = ""
    session_head_held = False

    def __init__(self, key: str, mode: str, reply: str) -> None:
        self._key = key
        self._mode = mode
        self._reply = reply

    async def start(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass

    async def approve_tool(self, request_id: Any) -> None:
        pass

    async def reject_tool(self, request_id: Any) -> None:
        pass

    def context_usage_pct(self) -> float:
        return 0.0

    async def stream(self, message: str, **_kw: Any):
        if self._key.startswith("eval_teach"):
            text = self._reply
        elif self._key.startswith(("eval_recall", "eval_again")):
            if self._mode == "writes_off_during_recall":
                await _write_memory_config({"writes_enabled": False})
            text = "Teal." if "teal" in message else "I don't know."
        elif self._mode == "raises":
            raise RuntimeError("backend dropped the consolidation turn")
        elif self._mode in ("prose", "prose_then_writes_off"):
            if self._mode == "prose_then_writes_off":
                await _write_memory_config({"writes_enabled": False})
            text = "I'm sorry, I can't produce that summary right now."
        elif self._mode == "empty":
            text = "{}"
        else:
            text = _GOOD_JSON
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=text)
        yield LLMEvent(kind=EVENT_COMPLETE)


async def _write_memory_config(memory: dict[str, Any]) -> None:
    # Through the config lock, as the dashboard writes a setting.
    def _mutate(doc: dict) -> dict:
        doc.setdefault("memory", {}).update(memory)
        return doc

    await asyncio.to_thread(update_config_locked, mutate=_mutate)


def _scenario(again: bool = False) -> Scenario:
    check = [Assertion(type=AssertionType.CONTAINS, value="teal")]
    sessions = [
        Session(name="teach", turns=[Turn(user="My favourite colour is teal.", assertions=check)]),
        Session(name="recall", turns=[Turn(user="What is my colour?", assertions=check)]),
    ]
    if again:
        # A third session, so the recall pass runs between two sessions.
        sessions.append(Session(name="again", turns=[Turn(user="My colour?", assertions=check)]))
    return Scenario(name="colour", dimensions=["memory_recall"], sessions=sessions)


_SESSIONS = len(_scenario().sessions)
#: The passes the runner makes: one between each two sessions, none after the last.
_PASSES = _SESSIONS - 1
_ROWS = 2 * sum(len(s.turns) for s in _scenario().sessions)


async def _run(tmp_path, mode: str = "json", reply: str = "Noted: teal.", again: bool = False):
    runner = EvalRunner(
        provider_factory=lambda key, **kw: _Provider(key, mode, reply), workspace_dir=tmp_path
    )
    return await runner.run_scenario(_scenario(again))


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["prose", "empty", "raises"])
async def test_failed_extraction_turn_is_counted(tmp_path, mode: str) -> None:
    result = await _run(tmp_path, mode)
    # Every pass's consolidation turn failed, so no later session got the rows before it.
    assert result.consolidation_failures == _PASSES
    assert not result.passed
    report = format_results([result])
    assert f"{_PASSES} {_WARNING}" in report
    assert _WRITES_OFF not in report


@pytest.mark.asyncio
async def test_memory_writes_off_is_named_not_counted(tmp_path) -> None:
    await _write_memory_config({"writes_enabled": False})
    result = await _run(tmp_path)
    assert result.consolidation_failures == 0
    assert result.memory_writes_off == "memory.writes_enabled"
    assert merge_repeats([[result], [result]])[0].memory_writes_off == "memory.writes_enabled"
    report = format_results([result])
    assert _WRITES_OFF in report
    assert _WARNING not in report


@pytest.mark.asyncio
async def test_writes_turned_off_during_a_failed_pass_still_count_it(tmp_path) -> None:
    # The first pass starts with writes on and its turn fails; the switch goes off
    # inside that turn, so only the later pass is refused by the setting.
    result = await _run(tmp_path, "prose_then_writes_off", again=True)
    assert result.consolidation_failures == 1
    assert result.memory_writes_off == "memory.writes_enabled"


@pytest.mark.asyncio
async def test_writes_turned_off_after_memory_carried_over_name_only_the_stopped_pass(
    tmp_path,
) -> None:
    # The teach pass consolidates and recall answers from that memory; writes go off
    # during recall, so only the recall pass is refused. The Note names the setting
    # without claiming that no memory carried over.
    result = await _run(tmp_path, "writes_off_during_recall", again=True)
    assert result.passed
    assert result.consolidation_failures == 0
    assert result.memory_writes_off == "memory.writes_enabled"
    report = format_results([result])
    assert _WRITES_OFF in report
    assert "reached the next session" not in report


@pytest.mark.asyncio
async def test_a_pass_over_the_prompt_budget_is_not_counted(tmp_path) -> None:
    # One pass covers one budget-sized chunk and leaves the rest for a later pass;
    # it moved the cursor, so it is no failure, as on main.
    big = "teal " + "x" * _CONSOLIDATION_PROMPT_BUDGET_CHARS
    result = await _run(tmp_path, reply=big)
    assert result.consolidation_failures == 0


@pytest.mark.asyncio
async def test_completed_pass_is_not_counted(tmp_path) -> None:
    # Left alone: a pass that consolidated its rows is no failure, as on main.
    result = await _run(tmp_path)
    assert result.passed
    assert result.consolidation_failures == 0
    assert result.memory_writes_off == ""
    report = format_results([result])
    assert "consolidation failure" not in report
    assert _WRITES_OFF not in report


@pytest.mark.asyncio
async def test_raised_pass_still_counted_once(tmp_path) -> None:
    # A pass that raises is counted once per pass, one between each two sessions.
    with patch(
        "kiro_crew.history.HistoryConsolidator._consolidate",
        side_effect=RuntimeError("consolidation boom"),
    ):
        result = await _run(tmp_path)
    assert result.consolidation_failures == _PASSES


@pytest.mark.asyncio
async def test_strict_on_loop_discipline_runs_the_scenario(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("KIROCREW_DEV_MODE", "1")
    monkeypatch.delenv("KIROCREW_STRICT_ON_LOOP_PERSIST", raising=False)
    result = await _run(tmp_path)
    assert [s.name for s in result.sessions] == ["teach", "recall"]
    assert result.passed
    assert result.consolidation_failures == 0


@pytest.mark.asyncio
async def test_appends_run_off_the_loop_and_keep_their_order(monkeypatch, tmp_path, caplog) -> None:
    # Default (warn) discipline, as a person's run has it: the rows land in order,
    # user then assistant, each turn once, none on the loop, and no on-loop warning.
    monkeypatch.delenv("KIROCREW_STRICT_ON_LOOP_PERSIST", raising=False)
    monkeypatch.delenv("KIROCREW_DEV_MODE", raising=False)
    loop_thread = threading.get_ident()
    threads: list[int] = []
    real = ConversationLog.append

    def recording(self, key, role, content, *a, **kw):
        if str(key).startswith("eval_"):
            threads.append(threading.get_ident())
        return real(self, key, role, content, *a, **kw)

    monkeypatch.setattr(ConversationLog, "append", recording)
    with caplog.at_level(logging.WARNING):
        result = await _run(tmp_path)
    assert result.passed
    assert len(threads) == _ROWS
    assert loop_thread not in threads
    assert "ON the event loop" not in caplog.text
    rows = await asyncio.to_thread(ConversationLog(base_dir=tmp_path).read_messages, "eval_teach")
    assert [(r["role"], r["content"]) for r in rows] == [
        ("user", "My favourite colour is teal."),
        ("assistant", "Noted: teal."),
    ]


@pytest.mark.asyncio
async def test_an_append_error_still_reaches_the_run(monkeypatch, tmp_path) -> None:
    real = ConversationLog.append

    def failing(self, key, role, content, *a, **kw):
        if str(key).startswith("eval_"):
            raise OSError("disk full")
        return real(self, key, role, content, *a, **kw)

    monkeypatch.setattr(ConversationLog, "append", failing)
    with pytest.raises(OSError, match="disk full"):
        await _run(tmp_path)
