"""spawn_sub_agents advertises the bound its handler holds each member's prompt to.

The handler cuts ``agents[].prompt`` to ``MAX_MEDIUM_STRING`` characters with no
word in its reply, so a model that is not told the bound before it writes sends
a longer brief and its child silently works from the first part of it. Every
prompt the advertised schema accepts must reach ``/api/spawn`` whole.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from kiro_crew import mcp_core
from kiro_crew.mcp_tools.spawn import spawn_sub_agents
from kiro_crew.mcp_tools.spawn_parts.schemas import schemas
from kiro_crew.validation import MAX_LONG_STRING, MAX_MEDIUM_STRING, ValidationError
from kiro_crew.validation_parts.json_schema_args import validate_mcp_tool_arguments

# Either side of the clamp, exactly on it, and the bound spawn_run's own brief
# advertises (a pasted spec plus a file list fits there, not here).
_SIZES = [
    MAX_MEDIUM_STRING - 1,
    MAX_MEDIUM_STRING,
    MAX_MEDIUM_STRING + 1,
    MAX_LONG_STRING,
]


def _served() -> dict:
    return next(s for s in schemas() if s["name"] == "spawn_sub_agents")["inputSchema"]


def _posted_task_chars(monkeypatch: pytest.MonkeyPatch, prompt: str) -> int:
    """Characters of *prompt* the handler posts to ``/api/spawn`` for the member."""
    post = MagicMock(return_value={"id": "a1"})
    monkeypatch.setattr(mcp_core, "_post", post)
    monkeypatch.setattr(mcp_core, "_get", MagicMock())
    monkeypatch.setattr(mcp_core, "sel", lambda: MagicMock())
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: "dashboard:owner")
    step = spawn_sub_agents("spawn_sub_agents", {"agents": [{"prompt": prompt}]})
    step.step()  # the submit phase posts the one member
    spawn_posts = [c for c in post.call_args_list if c.args and c.args[0] == "/api/spawn"]
    assert len(spawn_posts) == 1
    return len(spawn_posts[0].args[1]["task"])


@pytest.mark.parametrize("size", _SIZES)
def test_every_prompt_the_served_schema_accepts_reaches_the_child_whole(monkeypatch, size):
    prompt = "x" * size
    try:
        validate_mcp_tool_arguments({"agents": [{"prompt": prompt}]}, _served())
    except ValidationError:
        # Refused up front by what the model was told, which only a prompt over the
        # clamp may be.
        assert size > MAX_MEDIUM_STRING
        return
    delivered = _posted_task_chars(monkeypatch, prompt)
    assert delivered == size, (
        f"the served schema accepts a {size}-character prompt, but the handler posted "
        f"{delivered} characters of it to /api/spawn; the reply does not say so"
    )


def test_the_prompt_description_names_the_bound():
    prompt = _served()["properties"]["agents"]["items"]["properties"]["prompt"]
    assert prompt.get("maxLength") == MAX_MEDIUM_STRING
    assert f"HARD LIMIT: {MAX_MEDIUM_STRING} characters" in prompt["description"]
