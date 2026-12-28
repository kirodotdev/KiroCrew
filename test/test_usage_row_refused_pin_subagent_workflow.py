"""A sub-agent's and a workflow step's usage row name the model that ran.

Both rows carry an explicit pin: the spawn's ``info.model`` (``persist_usage_row``)
and the step's ``model`` (``persist_step_usage_row``). The shared rule
(``llm_helpers_parts/model_fallback.py``) is that a row blanks the pin while a
fallback serves the session and when the session refused or withheld the pin,
bills the bare model when a pair pin half applied, and records through
``engine_attributed_model``; a blank lets ``model_source`` name what ran. The
scheduled-job row follows it. These drive the real writers with the record
writer captured and read the model each row names.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

import kiro_crew.dashboard.handlers.usage as usage_mod
import kiro_crew.workflows.agent_exec as agent_exec
from kiro_crew.acp.engine_fallback import (
    TRACKER_ATTR,
    EngineFallbackTracker,
    ModelFallbackNotice,
)
from kiro_crew.acp.types import TurnUsage
from kiro_crew.llm_helpers_parts.model_fallback import TURN_FALLBACK_ATTR
from kiro_crew.subagent_manager.usage_row import persist_usage_row

pytestmark = pytest.mark.asyncio

PIN = "pinned-model"
PAIR_PIN = "pinned-model[high]"
SERVED = "served-model"
ENGINE_TARGET = "engine-target-model"


class _Client:
    """A session double: what it serves, and the pin verdicts it records."""

    def __init__(
        self,
        served: str = SERVED,
        *,
        refused: str = "",
        partial: str = "",
        fallback: bool = False,
        engine_move: bool = False,
    ) -> None:
        self.served_model = served
        self._model = served
        self._resolved_model_id = served
        self.model_pin_refused = refused
        self.model_pin_partial = partial
        self.last_prompt_usage = TurnUsage(input_tokens=10, output_tokens=5, credits=0.5)
        if fallback:
            setattr(self, TURN_FALLBACK_ATTR, (PIN, SERVED))
        if engine_move:
            tracker = EngineFallbackTracker()
            tracker.apply(
                self,
                [ModelFallbackNotice(from_model=served, to_model=ENGINE_TARGET, cause="refused")],
            )
            setattr(self, TRACKER_ATTR, tracker)


@pytest.fixture
def rows(monkeypatch):
    captured: list[dict] = []
    monkeypatch.setattr(
        usage_mod, "_write_token_record", lambda record, now: captured.append(record)
    )
    monkeypatch.setattr(
        agent_exec,
        "provider_last_turn_usage",
        lambda p: TurnUsage(input_tokens=10, output_tokens=5, credits=0.5),
    )
    return captured


async def _subagent_row(rows: list[dict], client: _Client, pin: str) -> str:
    manager = SimpleNamespace(_report_tasks=set())
    completion = SimpleNamespace(
        usage=TurnUsage(input_tokens=10, output_tokens=5, credits=0.5), stop_reason="end_turn"
    )
    info = SimpleNamespace(model=pin, app="")
    persist_usage_row(
        SimpleNamespace(_manager=manager),
        completion,
        "sub:row",
        client,
        info,
        "kirocrew",
        False,
        [time.monotonic()],
    )
    await asyncio.gather(*list(manager._report_tasks))
    assert len(rows) == 1
    assert rows[0]["surface"] == "subagent"
    return rows[0]["model"]


async def _step_row(rows: list[dict], client: _Client, pin: str) -> str:
    await agent_exec.persist_step_usage_row(
        slot_key="wf:run:0", model=pin, provider=client, agent="kirocrew", elapsed_ms=1000
    )
    assert len(rows) == 1
    assert rows[0]["surface"] == "workflow"
    return rows[0]["model"]


async def test_subagent_row_names_a_served_pin(rows) -> None:
    assert await _subagent_row(rows, _Client(served=PIN), PIN) == PIN


async def test_subagent_row_under_a_fallback_names_the_fallback(rows) -> None:
    assert await _subagent_row(rows, _Client(fallback=True), PIN) == SERVED


async def test_subagent_row_with_a_refused_pin_names_the_served_model(rows) -> None:
    assert await _subagent_row(rows, _Client(refused=PIN), PIN) == SERVED


async def test_subagent_row_with_a_half_applied_pair_pin_names_the_bare_model(rows) -> None:
    assert await _subagent_row(rows, _Client(served=PIN, partial=PIN), PAIR_PIN) == PIN


async def test_step_row_names_a_served_pin(rows) -> None:
    assert await _step_row(rows, _Client(served=PIN), PIN) == PIN


async def test_step_row_under_a_fallback_names_the_fallback(rows) -> None:
    assert await _step_row(rows, _Client(fallback=True), PIN) == SERVED


async def test_step_row_with_a_refused_pin_names_the_served_model(rows) -> None:
    assert await _step_row(rows, _Client(refused=PIN), PIN) == SERVED


async def test_step_row_with_a_half_applied_pair_pin_names_the_bare_model(rows) -> None:
    assert await _step_row(rows, _Client(served=PIN, partial=PIN), PAIR_PIN) == PIN


async def test_step_row_after_an_engine_move_names_the_engine_target(rows) -> None:
    assert await _step_row(rows, _Client(served=PIN, engine_move=True), PIN) == ENGINE_TARGET


async def test_step_row_with_no_pin_names_the_served_model(rows) -> None:
    assert await _step_row(rows, _Client(), "") == SERVED


async def test_step_row_keeps_the_pin_when_a_verdict_read_fails(rows) -> None:
    class _Unreadable(_Client):
        @property
        def model_pin_refused(self) -> str:
            raise RuntimeError("verdict unreadable")

        @model_pin_refused.setter
        def model_pin_refused(self, _value: str) -> None:
            pass

    assert await _step_row(rows, _Unreadable(served=PIN), PIN) == PIN
