"""With no ``availableAgents``, the hand-off notice names only agents the file names.

kiro-cli's own way to list the agents an agent may start is one ``subagent/<name>``
entry in ``tools`` each. A KAS session whose agent file has no
``toolsSettings.subagent.availableAgents`` registers no agent, and its session-start
notice names an agent only when the file's ``tools`` name it that way and this chat
cannot run it: its file is one the backend skips, or it is a bundled agent Kiro Crew
denies to a narrowed parent. A file that names no agent gets no hand-off notice, and
the deny rules are the same either way.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.acp.kas_subagent_targets import ENGINE_WIDE_AGENTS, mounts_subagent_tool

#: Written for kiro-cli: ``allowedTools`` and no ``permissions`` block, which the
#: backend's own loader skips.
_OLD = {
    "name": "slack-agent",
    "description": "Reads and posts Slack messages",
    "prompt": "You are the Slack agent.",
    "tools": ["fs_read"],
    "allowedTools": ["fs_read"],
}

#: The engine's bundled agents whose own tools reach past a narrowed parent's.
_WIDE_DENY = {
    "capability": "subagent",
    "match": ["custom-agent-creator", "general-task-execution"],
    "effect": "deny",
}


@pytest.fixture
def agents_dir(monkeypatch, tmp_path) -> Path:
    user = tmp_path / "home" / "agents"
    user.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    return user


def _write(directory: Path, spec: dict) -> None:
    (directory / f"{spec['name']}.json").write_text(json.dumps(spec), encoding="utf-8")


def _write_roster(agents_dir: Path) -> None:
    """Two agent files the backend skips and one it loads."""
    _write(agents_dir, _OLD)
    _write(agents_dir, {**_OLD, "name": "other-old"})
    _write(agents_dir, {**_OLD, "name": "kas-ready", "permissions": {"rules": []}})


def _parent(tools: list[str], **extra) -> dict:
    """An agent with no ``availableAgents``."""
    return {
        "name": "delegator",
        "prompt": "Delegate.",
        "tools": ["fs_read", *tools],
        "allowedTools": ["fs_read"],
        **extra,
    }


def _listing(*names: str, bare: bool = True) -> dict:
    """An agent that lists its sub-agents kiro-cli's own way, beside the sub-agent
    tool itself when *bare*, and starts them without a prompt."""
    tools = [*(["subagent"] if bare else []), *(f"subagent/{n}" for n in names)]
    return _parent(tools, toolsSettings={"subagent": {"trustedAgents": list(names)}})


async def _start() -> tuple[dict, str]:
    """The session agent's own entry and the session-start notice."""
    extras = await KasHarness().session_extras("delegator", work_dir=None)
    assert [a["id"] for a in extras.custom_agents] == ["delegator"]
    return extras.custom_agents[0], extras.withheld_credentials_notice


def _subagent_denies(entry: dict) -> list[dict]:
    rules = (entry.get("permissions") or {}).get("rules") or []
    return [r for r in rules if r.get("capability") == "subagent" and r.get("effect") == "deny"]


@pytest.mark.asyncio
async def test_an_agent_that_names_no_sub_agent_gets_no_notice(agents_dir):
    _write(agents_dir, _parent(["use_subagent"]))
    _write_roster(agents_dir)

    parent, notice = await _start()

    assert mounts_subagent_tool(parent)
    assert "cannot hand work to" not in notice


@pytest.mark.asyncio
@pytest.mark.parametrize("bare", [True, False], ids=["beside-the-tool", "per-agent-entries-only"])
async def test_the_notice_names_only_the_skipped_agents_tools_name(agents_dir, bare):
    """Never an agent the file does not name, one the backend loads, or a name with
    no file, which may be one of the engine's own."""
    _write(agents_dir, _listing("slack-agent", "kas-ready", "ghost", bare=bare))
    _write_roster(agents_dir)

    parent, notice = await _start()

    assert mounts_subagent_tool(parent) is bare
    assert "agent delegator cannot hand work to slack-agent (its agent file has" in notice
    assert "no permissions block, so this backend does not load it" in notice
    # A list registers a target only for an entry that mounts the sub-agent tool,
    # so only that entry is told to name the agent in one.
    assert ("availableAgents" in notice) is bare
    for unnamed in ("other-old", "kas-ready", "ghost", *ENGINE_WIDE_AGENTS):
        assert unnamed not in notice


@pytest.mark.asyncio
async def test_an_agent_that_denies_every_sub_agent_is_not_told_to_list_one(agents_dir):
    """With the bare ``subagent`` deny a list registers nothing, so the line stops
    at the reason."""
    deny_all = {"rules": [{"capability": "subagent", "effect": "deny"}]}
    _write(agents_dir, _parent(["use_subagent", "subagent/slack-agent"], permissions=deny_all))
    _write_roster(agents_dir)

    parent, notice = await _start()

    assert mounts_subagent_tool(parent)
    assert "slack-agent (its agent file has" in notice
    assert "so this backend does not load it)" in notice
    assert "availableAgents" not in notice


@pytest.mark.asyncio
async def test_an_agent_named_beside_every_tool_is_still_named(agents_dir):
    """The projection folds a ``tools`` list holding ``*`` into ``"*"``; the name is
    read from the file's own list."""
    _write(agents_dir, _parent(["*", "subagent/slack-agent"]))
    _write_roster(agents_dir)

    parent, notice = await _start()

    assert parent["tools"] == "*"
    assert "agent delegator cannot hand work to slack-agent (its agent file has" in notice
    assert "other-old" not in notice


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tools, extra",
    [
        pytest.param(["subagent", "subagent/*"], {}, id="every-agent-pattern"),
        pytest.param(["subagent", "subagent/slack-*"], {}, id="prefix-pattern"),
        pytest.param(
            ["subagent", "subagent/slack-agent"],
            {"excludedTools": ["subagent/slack-agent"]},
            id="excluded-by-its-tag",
        ),
        pytest.param(
            ["subagent", "subagent/slack-agent"],
            {"excludedTools": ["subagent/slack-*"]},
            id="excluded-by-a-tag-pattern",
        ),
        pytest.param(
            ["subagent/slack-agent"],
            {"excludedTools": ["subagent_slack-agent"]},
            id="excluded-by-its-tool-id",
        ),
        pytest.param(
            ["subagent/slack-agent"],
            {"excludedTools": ["subagent_*"]},
            id="excluded-by-a-tool-id-pattern",
        ),
        pytest.param(
            ["subagent", "subagent/slack-agent"],
            {"excludedTools": ["use_subagent"]},
            id="sub-agent-tool-excluded",
        ),
    ],
)
async def test_a_tools_entry_that_names_no_agent_adds_no_notice(agents_dir, tools, extra):
    _write(agents_dir, _parent(tools, **extra))
    _write_roster(agents_dir)

    _parent_entry, notice = await _start()

    assert "cannot hand work to" not in notice


@pytest.mark.asyncio
async def test_a_denied_bundled_agent_the_file_names_is_named(agents_dir):
    """A narrowed parent that mounts the sub-agent tool is denied the engine's wide
    agents. The notice names the one its ``tools`` name, and not the other."""
    _write(agents_dir, _listing("general-task-execution"))

    parent, notice = await _start()

    assert _WIDE_DENY in _subagent_denies(parent)
    assert "general-task-execution (a built-in agent that keeps its own tool list" in notice
    assert "custom-agent-creator" not in notice
    # A bundled agent is no file a chat can start with.
    assert "Choose that agent for a chat of its own" not in notice


@pytest.mark.asyncio
async def test_a_bundled_agent_that_is_not_denied_is_not_named(agents_dir):
    """With per-agent entries only, the sub-agent tool is not mounted and no wide
    deny is added, so the notice claims none."""
    _write(agents_dir, _listing("general-task-execution", bare=False))

    parent, notice = await _start()

    assert _WIDE_DENY not in _subagent_denies(parent)
    assert "cannot hand work to" not in notice


@pytest.mark.asyncio
async def test_with_available_agents_the_names_in_tools_change_nothing(agents_dir):
    """``availableAgents`` decides what is registered and named, as it did."""
    listed = {"subagent": {"availableAgents": ["slack-agent", "ghost"]}}
    _write(agents_dir, _parent(["use_subagent", "subagent/other-old"], toolsSettings=listed))
    _write_roster(agents_dir)

    extras = await KasHarness().session_extras("delegator", work_dir=None)

    assert [a["id"] for a in extras.custom_agents] == ["delegator", "slack-agent"]
    notice = extras.withheld_credentials_notice
    assert "No agent named ghost was found, so it can't be used from this chat." in notice
    assert "other-old" not in notice and "slack-agent" not in notice
