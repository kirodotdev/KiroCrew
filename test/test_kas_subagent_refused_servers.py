"""A sub-agent run on KAS does not mount ``kirocrew-mate`` or ``kirocrew-guide``.

Every ``kirocrew-mate`` tool refuses a ``subagent:`` caller (403
``subagent_caller``), so the server was a process each child started and could
never use. ``kirocrew-guide`` guides the person, whom a sub-agent never talks
to (owner ruling). These tests pin that only a ``subagent:`` session loses
them, servers and refs together, and that every other session gets its batch
back as is.

It also leaves out the one listed tool that refuses such a caller
(``SUBAGENT_DEAD_TOOLS``), and no other.
"""

from __future__ import annotations

import copy
import json
import re

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
from kiro_crew import mcp_core
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.acp.kas_agents_session_hoist import (
    SUBAGENT_DEAD_TOOLS,
    without_subagent_dead_tools,
    without_subagent_refused_servers,
)
from kiro_crew.acp.types import PROVIDER_LABEL_KAS
from kiro_crew.context import ContextBuilder
from kiro_crew.mcp_tools import build_tool_names
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader
from kiro_crew.subagent import _SYSTEM_PREFIX

MATE = {"command": "kirocrew", "args": ["mcp-mate"]}
CORE = {"command": "kirocrew", "args": ["mcp-core"]}
GUIDE = {"command": "kirocrew", "args": ["mcp-guide"]}


def _batch() -> list[dict]:
    return [
        {
            "name": "kirocrew",
            "tools": [
                "read",
                "@kirocrew-core",
                "@kirocrew-mate",
                "@kirocrew-mate/goal_read",
                "@kirocrew-guide",
            ],
            "allowedTools": [
                "read",
                "@kirocrew-mate/set_goal",
                "@kirocrew-core/wait",
                "@kirocrew-guide/find_ui",
            ],
            "mcpServers": {
                "kirocrew-core": dict(CORE),
                "kirocrew-mate": dict(MATE),
                "kirocrew-guide": dict(GUIDE),
            },
        },
        {"name": "reviewer", "tools": ["read"], "mcpServers": {"kirocrew-core": dict(CORE)}},
    ]


def test_a_subagent_run_loses_mate_guide_and_their_refs() -> None:
    batch = _batch()
    before = copy.deepcopy(batch)
    out = without_subagent_refused_servers(batch, "subagent:abc123")
    assert batch == before, "the caller's batch is never written"
    head = out[0]
    assert head["mcpServers"] == {"kirocrew-core": CORE}
    assert head["tools"] == ["read", "@kirocrew-core"]
    assert head["allowedTools"] == ["read", "@kirocrew-core/wait"]
    assert out[1] is batch[1], "an entry without either is passed through"


@pytest.mark.parametrize(
    "key",
    ["dashboard:chat-12", "dashboard:member-ar-tpm-bot", "member-mate.worker-1", ""],
    ids=["plain-chat", "bot-chat", "bot-worker", "no-key"],
)
def test_every_other_session_keeps_mate_and_guide(key) -> None:
    batch = _batch()
    assert without_subagent_refused_servers(batch, key) is batch


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "mounted"),
    [("subagent:c1", False), ("dashboard:parent", True), ("member-mate.worker-1", True)],
    ids=["subagent", "parent-chat", "bot-worker"],
)
async def test_the_kas_session_start_applies_it(monkeypatch, tmp_path, key, mounted) -> None:
    """``session_extras`` serves both the shared and the dedicated KAS start."""
    spec = {
        "name": "w",
        "prompt": "p",
        "tools": ["read", "@kirocrew-mate", "@kirocrew-guide", "@kirocrew-core"],
        "mcpServers": {
            "kirocrew-mate": dict(MATE),
            "kirocrew-guide": dict(GUIDE),
            "kirocrew-core": dict(CORE),
        },
    }
    user = tmp_path / "agents"
    user.mkdir()
    (user / "w.json").write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)

    extras = await KasHarness().session_extras("w", work_dir=None, session_key=key)

    entry = next(a for a in extras.custom_agents if a.get("id") == "w")
    for name in ("kirocrew-mate", "kirocrew-guide"):
        assert (name in entry["mcpServers"]) is mounted
        assert (f"@{name}" in entry["tools"]) is mounted
    assert "kirocrew-core" in entry["mcpServers"]
    assert entry["mcpServers"]["kirocrew-core"]["env"]["KIROCREW_SESSION_KEY"] == key
    assert entry.get("excludedTools", []) == ([] if mounted else _DEAD_REFS)


def test_a_name_that_only_looks_like_mate_is_kept() -> None:
    batch = [
        {
            "name": "kirocrew",
            "tools": ["kirocrew-mate", "@kirocrew-mate-extra"],
            "mcpServers": {"kirocrew-mate": dict(MATE), "kirocrew-mate-extra": {"command": "x"}},
        }
    ]
    out = without_subagent_refused_servers(batch, "subagent:abc123")
    assert out[0]["tools"] == ["kirocrew-mate", "@kirocrew-mate-extra"]
    assert list(out[0]["mcpServers"]) == ["kirocrew-mate-extra"]


# -- Nor does it list the tool that refuses it -----------------------------------

_DEAD_REFS = ["@kirocrew-core/autonudge_stop"]


def test_a_subagent_run_leaves_out_the_tool_that_refuses_it() -> None:
    batch = [
        {"id": "w", "tools": ["@kirocrew-core"], "excludedTools": ["@kirocrew-core/cron_add"]},
        {"id": "reviewer", "tools": ["@kirocrew-core"]},
    ]
    before = copy.deepcopy(batch)
    out = without_subagent_dead_tools(batch, "subagent:c1")
    assert batch == before, "the caller's batch is never written"
    assert out[0]["excludedTools"] == ["@kirocrew-core/cron_add", *_DEAD_REFS]
    assert out[1]["excludedTools"] == _DEAD_REFS, "an agent it starts calls under its key"
    assert out[0]["tools"] == ["@kirocrew-core"]
    assert without_subagent_dead_tools(batch, "dashboard:chat-12") is batch


def test_only_a_tool_that_refuses_the_key_is_left_out() -> None:
    """A renamed tool would leave its exclusion matching nothing. The key does not say who
    runs the turn: a loop a person sets on a sub-agent's tab ends its quiet turns on
    ``nothing_to_do``, and a task may ask a sub-agent for helpers."""
    assert SUBAGENT_DEAD_TOOLS == {("kirocrew-core", "autonudge_stop")}
    assert {tool for _server, tool in SUBAGENT_DEAD_TOOLS} <= set(build_tool_names())
    assert mcp_core._autonudge_binding_key("subagent:c1") is None


@pytest.mark.parametrize("agent", [None, "my-own-agent"], ids=["default", "custom"])
@pytest.mark.parametrize("start", [True, False], ids=["first-message", "after-compaction"])
@pytest.mark.parametrize("focused", [True, False], ids=["unnamed", "named"])
def test_no_text_of_crews_sends_a_sub_agent_to_a_tool_it_lacks(
    monkeypatch, tmp_path, agent, start, focused
) -> None:
    """The contract, ``[TOOL NAMES]``, the capability notes and the task prefix."""
    # The full Browser section, whatever this host has installed.
    monkeypatch.setattr("kiro_crew.context_assembly.agent_spec._live_browser_gate", lambda: True)
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )
    message, _ = builder.build_message(
        (_SYSTEM_PREFIX if focused else "") + "do it",
        start,
        "subagent:c1",
        agent=agent,
        interactive=False,
        needs_reinjection=not start,
        spawns_forbidden=focused,
        provider_type=PROVIDER_LABEL_KAS,
    )
    assert "[TOOL NAMES]" in message
    assert [t for _, t in SUBAGENT_DEAD_TOOLS if re.search(rf"\b{t}\b", message)] == []
