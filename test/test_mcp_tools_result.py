"""The ``submit_result`` MCP handler: what it posts and what it answers the agent."""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew import mcp_core
from kiro_crew.mcp_tools import result as result_tool

SESSION = "dashboard:json-schema-turn"


def _wire(monkeypatch, *, session: tuple[str, str], answer: Any) -> list[tuple[str, Any, str]]:
    posted: list[tuple[str, Any, str]] = []

    def _post(path: str, body: Any, session_key: str = "") -> Any:
        posted.append((path, body, session_key))
        return answer

    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda refusal: session)
    monkeypatch.setattr(mcp_core, "_post", _post)
    return posted


def test_an_accepted_result_tells_the_agent_to_end_its_turn(monkeypatch) -> None:
    posted = _wire(monkeypatch, session=(SESSION, ""), answer={"ok": True})

    out = result_tool.submit_result(result_tool.RESULT_TOOL, {"verdict": "approve"})

    assert out == "The result was handed to the app. End your turn now."
    assert posted == [(result_tool.ROUTE, {"arguments": {"verdict": "approve"}}, SESSION)]


def test_a_refused_result_passes_the_gateway_reason_to_the_agent(monkeypatch) -> None:
    _wire(monkeypatch, session=(SESSION, ""), answer={"ok": False, "error": "risk: above maximum"})

    out = result_tool.submit_result(result_tool.RESULT_TOOL, {"risk": 9})

    assert out == "Error: the result was not accepted: risk: above maximum"


@pytest.mark.parametrize("answer", [{"ok": False}, {"ok": "yes"}, {}])
def test_a_refusal_without_a_reason_still_says_it_was_not_accepted(monkeypatch, answer) -> None:
    _wire(monkeypatch, session=(SESSION, ""), answer=answer)

    out = result_tool.submit_result(result_tool.RESULT_TOOL, {})

    assert out == "Error: the result was not accepted: the gateway refused it"


@pytest.mark.parametrize("answer", [None, "", ["ok"]])
def test_no_answer_from_the_gateway_says_the_result_was_not_handed_over(
    monkeypatch, answer
) -> None:
    _wire(monkeypatch, session=(SESSION, ""), answer=answer)

    out = result_tool.submit_result(result_tool.RESULT_TOOL, {})

    assert out == "Error: the gateway did not answer, so the result was not handed over."


def test_an_unverified_session_posts_nothing(monkeypatch) -> None:
    posted = _wire(monkeypatch, session=("", "Error: not verified"), answer={"ok": True})

    out = result_tool.submit_result(result_tool.RESULT_TOOL, {"verdict": "approve"})

    assert out == "Error: not verified"
    assert posted == []


def test_the_tool_is_served_by_this_handler() -> None:
    assert result_tool.HANDLERS == {result_tool.RESULT_TOOL: result_tool.submit_result}
