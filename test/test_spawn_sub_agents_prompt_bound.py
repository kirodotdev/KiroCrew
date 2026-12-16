"""spawn_sub_agents holds each member's prompt to the bound it serves, and never cuts it.

A prompt is a sub-agent brief, so it takes the task-spec bound spawn_run's briefs
take (``MAX_LONG_STRING``). Every prompt the advertised schema accepts must reach
``/api/spawn`` whole, and a longer one is refused and never posted, while the call's
other members still spawn: a cut brief would have its child work from the first part
of it with no word to anyone.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from kiro_crew import mcp_core
from kiro_crew.mcp_core import _call_tool
from kiro_crew.mcp_tools.spawn import spawn_sub_agents
from kiro_crew.mcp_tools.spawn_parts.schemas import schemas
from kiro_crew.validation import MAX_LONG_STRING, MAX_MEDIUM_STRING, ValidationError
from kiro_crew.validation_parts.json_schema_args import validate_mcp_tool_arguments

# Either side of ``MAX_MEDIUM_STRING``, a long brief as agents write them (6,000
# characters), and either side of the brief bound itself.
_SIZES = [
    MAX_MEDIUM_STRING,
    MAX_MEDIUM_STRING + 1,
    6_000,
    MAX_LONG_STRING,
    MAX_LONG_STRING + 1,
]


def _served() -> dict:
    return next(s for s in schemas() if s["name"] == "spawn_sub_agents")["inputSchema"]


def _call(monkeypatch: pytest.MonkeyPatch, prompt: str) -> tuple[object, list[str]]:
    """The handler's answer for one member, and the tasks it posted to ``/api/spawn``."""
    post = MagicMock(return_value={"id": "a1"})
    monkeypatch.setattr(mcp_core, "_post", post)
    monkeypatch.setattr(mcp_core, "_get", MagicMock())
    monkeypatch.setattr(mcp_core, "sel", lambda: MagicMock())
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: "dashboard:owner")
    step = spawn_sub_agents("spawn_sub_agents", {"agents": [{"prompt": prompt}]})
    if not isinstance(step, str):
        step.step()  # the submit phase posts the one member
    tasks = [c.args[1]["task"] for c in post.call_args_list if c.args and c.args[0] == "/api/spawn"]
    return step, tasks


@pytest.mark.parametrize("size", _SIZES)
def test_every_prompt_the_served_schema_accepts_reaches_the_child_whole(monkeypatch, size):
    prompt = "x" * size
    try:
        validate_mcp_tool_arguments({"agents": [{"prompt": prompt}]}, _served())
    except ValidationError:
        # Refused up front by what the model was told, which only a prompt over the
        # brief bound may be.
        assert size > MAX_LONG_STRING
        return
    _, tasks = _call(monkeypatch, prompt)
    assert [len(t) for t in tasks] == [size], (
        f"the served schema accepts a {size}-character prompt, but the handler posted "
        f"{[len(t) for t in tasks]} characters of it to /api/spawn"
    )


def test_a_prompt_over_the_bound_is_refused_and_spawns_nothing(monkeypatch):
    reply, tasks = _call(monkeypatch, "x" * (MAX_LONG_STRING + 1))
    assert reply == (
        f"Error: agents[0].prompt: exceeds max length {MAX_LONG_STRING} "
        f"(got {MAX_LONG_STRING + 1}, trim 1 chars)"
    )
    assert tasks == []


def test_an_over_bound_member_is_refused_alone_and_its_siblings_spawn(monkeypatch):
    post = MagicMock(return_value={"id": "a1"})
    monkeypatch.setattr(mcp_core, "_post", post)
    monkeypatch.setattr(
        mcp_core, "_get", MagicMock(return_value={"done": True, "agent": "w", "result": "ok"})
    )
    monkeypatch.setattr(mcp_core, "sel", lambda: MagicMock())
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:owner")
    result = _call_tool(
        "spawn_sub_agents",
        {"agents": [{"prompt": "a valid brief"}, {"prompt": "x" * (MAX_LONG_STRING + 1)}]},
    )
    tasks = [c.args[1]["task"] for c in post.call_args_list if c.args and c.args[0] == "/api/spawn"]
    assert tasks == ["a valid brief"]
    assert '"completed"' in result
    assert '"spawn_errors"' in result
    assert (
        f"agents[1].prompt: exceeds max length {MAX_LONG_STRING} "
        f"(got {MAX_LONG_STRING + 1}, trim 1 chars)"
    ) in result


def test_the_prompt_serves_the_bound_the_handler_holds_it_to():
    prompt = _served()["properties"]["agents"]["items"]["properties"]["prompt"]
    assert prompt.get("maxLength") == MAX_LONG_STRING
    assert f"HARD LIMIT: {MAX_LONG_STRING} characters" in prompt["description"]
