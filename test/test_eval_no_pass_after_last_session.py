"""``EvalRunner`` runs its memory loop between sessions, not after the last one.

After each session the runner appends the session's turns to the conversation log
and runs one billed consolidation turn so the NEXT session's context carries what was
learned. After a scenario's last session there is no next session: the scenario's
memory folder is thrown away unread, so a pass there would cost one model turn and,
when it failed, print "cross-session memory may be incomplete" for a scenario whose
every session got its memory. The real runner, log and consolidator run here; only the
model is scripted, and the test counts the consolidation turns it is sent.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from kiro_crew.acp.types import AcpEvent as LLMEvent
from kiro_crew.eval.runner import EvalRunner, format_results
from kiro_crew.eval.scenario import Assertion, AssertionType, Scenario, Session, Turn
from kiro_crew.history import ConversationLog
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK

_LEARNED = "The user's favourite colour is teal."
_GOOD_JSON = json.dumps({"history_entry": _LEARNED})
_WARNING = "consolidation failure(s)"


class _Provider:
    """Scenario sessions echo; the consolidation session answers per *mode*.

    Every prompt is recorded in *seen* under the provider's session key.
    """

    cwd = ""
    model_pin_refused = ""
    session_head_held = False

    def __init__(self, key: str, mode: str, seen: list[tuple[str, str]]) -> None:
        self._key = key
        self._mode = mode
        self._seen = seen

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
        self._seen.append((self._key, message))
        if self._key.startswith("eval_"):
            text = "teal"
        else:
            text = _GOOD_JSON if self._mode == "json" else "Sorry, I can't summarise that now."
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=text)
        yield LLMEvent(kind=EVENT_COMPLETE)


def _scenario(sessions: int) -> Scenario:
    check = [Assertion(type=AssertionType.CONTAINS, value="teal")]
    return Scenario(
        name=f"s{sessions}",
        dimensions=["memory_recall"],
        sessions=[
            Session(
                name=f"part{i}",
                turns=[Turn(user=f"Turn {i}: my colour is teal.", assertions=check)],
            )
            for i in range(1, sessions + 1)
        ],
    )


async def _run(tmp_path, sessions: int, mode: str):
    seen: list[tuple[str, str]] = []
    # Parametrized tmp paths can be recycled after a passing case. Keep each
    # case's consolidation backoff metadata in its own workspace.
    workspace = tmp_path / f"{mode}-{sessions}"
    runner = EvalRunner(
        provider_factory=lambda key, **kw: _Provider(key, mode, seen), workspace_dir=workspace
    )
    results = await runner.run_scenarios([_scenario(sessions)])
    passes = [m for k, m in seen if not k.startswith("eval_")]
    turns = [(k, m) for k, m in seen if k.startswith("eval_")]
    return results[0], passes, turns


@pytest.mark.asyncio
@pytest.mark.parametrize("sessions", [1, 2, 3])
async def test_one_consolidation_turn_per_gap_between_sessions(tmp_path, sessions: int) -> None:
    result, passes, turns = await _run(tmp_path, sessions, "json")
    assert result.passed
    # A pass between session k and k+1 only: sessions - 1 billed turns.
    assert len(passes) == sessions - 1
    assert result.consolidation_failures == 0
    # Pass k reads session k's rows.
    for i, prompt in enumerate(passes, start=1):
        assert f"Turn {i}:" in prompt
    # Every session after the first starts from the memory the pass before it wrote.
    assert len(turns) == sessions
    assert _LEARNED not in turns[0][1]
    assert all(_LEARNED in message for _, message in turns[1:])
    # Every session's rows, the last one's included, still reach the log.
    log = ConversationLog(base_dir=tmp_path / f"json-{sessions}")
    for i in range(1, sessions + 1):
        rows = await asyncio.to_thread(log.read_messages, f"eval_part{i}")
        assert [(r["role"], r["content"]) for r in rows] == [
            ("user", f"Turn {i}: my colour is teal."),
            ("assistant", "teal"),
        ]


@pytest.mark.asyncio
async def test_parameter_cases_do_not_share_consolidation_backoff(tmp_path) -> None:
    _, first_passes, _ = await _run(tmp_path, 2, "prose")
    _, second_passes, _ = await _run(tmp_path, 3, "prose")

    assert len(first_passes) == 1
    assert len(second_passes) == 2


@pytest.mark.asyncio
async def test_one_session_scenario_never_warns_about_cross_session_memory(tmp_path) -> None:
    result, passes, _ = await _run(tmp_path, 1, "prose")
    assert passes == []
    assert result.passed
    assert result.consolidation_failures == 0
    assert _WARNING not in format_results([result])


@pytest.mark.asyncio
@pytest.mark.parametrize("sessions", [2, 3])
async def test_failed_pass_between_sessions_is_still_counted(tmp_path, sessions: int) -> None:
    # Each failed pass that a later session depends on is counted, and the report
    # names how many.
    result, passes, _ = await _run(tmp_path, sessions, "prose")
    assert len(passes) == sessions - 1
    assert result.consolidation_failures == sessions - 1
    assert f"{sessions - 1} {_WARNING}" in format_results([result])
