"""Each small Kiro Crew MCP server carries its own usage text as MCP ``instructions``.

The text lives in ``kiro_crew.mcp_instructions``, not in ``config/prompt.md`` or
``context_assembly/sections.py``. These cases pin what that rests on: the shared
stdio loop returns the text in ``initialize``, each real server process returns ITS
text, and every text fits the harnesses' limits (Claude Code cuts a server's
instructions at 4,096 characters; pi lists only the first line, up to 250). The agent
prompt carries none of these bullets, so a session reads each one from the server
that owns it and only when that server is mounted.
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest
from mcp_shared_helpers import _framing_undetected, _initialize, _LoopHarness  # noqa: F401

from kiro_crew import mcp_core, mcp_instructions, platform_compat
from kiro_crew.agent import _MANAGED_MCP_SERVERS
from kiro_crew.computer_use import enable_state
from kiro_crew.mcp_discovery_managed import _MANAGED_SERVER_TOOL_MODULES

_PROMPT = Path(mcp_instructions.__file__).with_name("config") / "prompt.md"

#: Server name -> the module whose ``run_mcp_server`` serves it.
_SERVER_MODULES = {
    "kirocrew-cron": "kiro_crew.mcp_cron",
    "kirocrew-guide": "kiro_crew.mcp_guide",
    "kirocrew-dashboard": "kiro_crew.mcp_dashboard",
    "kirocrew-computer": "kiro_crew.mcp_computer",
}


class TestStdioLoopInstructions:
    def test_initialize_returns_the_instructions_it_was_given(self, monkeypatch) -> None:
        harness = _LoopHarness(monkeypatch, lambda n, a: "ok", {"instructions": "Use it well."})
        try:
            harness.send(_initialize(1))
            assert harness.wait_for(lambda: len(harness.responses) >= 1)
            assert harness.responses[0][1]["instructions"] == "Use it well."
        finally:
            harness.close()

    def test_initialize_has_no_instructions_key_without_text(self, monkeypatch) -> None:
        harness = _LoopHarness(monkeypatch, lambda n, a: "ok")
        try:
            harness.send(_initialize(1))
            assert harness.wait_for(lambda: len(harness.responses) >= 1)
            assert "instructions" not in harness.responses[0][1]
        finally:
            harness.close()


@pytest.mark.parametrize("server", sorted(_SERVER_MODULES))
def test_each_real_server_returns_its_own_instructions(server: str, tmp_path: Path) -> None:
    """A real server process answers ``initialize`` with its entry from the table."""
    frame = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2024-11-05", "capabilities": {}},
    }
    env = {**os.environ, "KIROCREW_HOME": str(tmp_path / "home")}
    env.pop("KIROCREW_PORT", None)
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            f"from {_SERVER_MODULES[server]} import run_mcp_server; run_mcp_server()",
        ],
        input=json.dumps(frame) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=tmp_path,
        timeout=60,
        check=False,
    )
    replies = [json.loads(line) for line in completed.stdout.splitlines() if line.startswith("{")]
    result = next(r["result"] for r in replies if r.get("id") == 1)
    assert result["serverInfo"]["name"] == server
    assert result["instructions"] == mcp_instructions.BY_SERVER[server]


def test_the_table_names_exactly_the_servers_that_serve_it() -> None:
    assert set(mcp_instructions.BY_SERVER) == set(_SERVER_MODULES)
    assert set(mcp_instructions.BY_SERVER) <= set(_MANAGED_MCP_SERVERS)


@pytest.mark.parametrize("server", sorted(_SERVER_MODULES))
def test_each_text_fits_every_harness(server: str) -> None:
    text = mcp_instructions.BY_SERVER[server]
    assert len(text) <= mcp_instructions.MAX_INSTRUCTIONS_CHARS, (server, len(text))
    summary, _, body = text.partition("\n")
    assert summary and body, server
    assert len(summary) <= mcp_instructions.MAX_SUMMARY_CHARS, (server, len(summary))
    # The summary stands alone where pi lists it: no heading, no bullet.
    assert not summary.startswith(("#", "-", "*")), summary


#: Each server's text rides in every request of every agent that mounts it, on every
#: harness, so each has a character budget: its measured length (the longer platform
#: variant of the cron text) plus a small margin. A rule of one call belongs with that
#: tool; raising a budget is a decision made here in the open.
_INSTRUCTIONS_BUDGETS = {
    # 1,210 on native Windows and 1,200 elsewhere: the script path, timezones and
    # timeouts are in cron_add's description, cron_list's verbose/ids in its own.
    "kirocrew-cron": 1_260,
    # 650, cut by the prompt diet (2026-12) from 780.
    "kirocrew-guide": 700,
    # 730 and 3,802, as the prompt diet (2026-12) left them.
    "kirocrew-dashboard": 770,
    "kirocrew-computer": 3_850,
}


@pytest.mark.parametrize("server", sorted(_SERVER_MODULES))
@pytest.mark.parametrize("windows", [False, True])
def test_each_text_stays_inside_its_budget(server: str, windows: bool, monkeypatch) -> None:
    assert set(_INSTRUCTIONS_BUDGETS) == set(mcp_instructions.BY_SERVER)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    text = (
        mcp_instructions.cron_instructions()
        if server == "kirocrew-cron"
        else mcp_instructions.BY_SERVER[server]
    )
    assert len(text) <= _INSTRUCTIONS_BUDGETS[server], (server, windows, len(text))


def test_the_cron_text_keeps_the_script_contract_cron_add_does_not_state() -> None:
    """cron_add's own text says how a script is named and called, not what Report(msg)
    does or that ``async def`` is refused, so those stay in the server's text. The
    rules of the one call (the timezone fallback, the two timeouts) left it for
    cron_add, whose description states them beside its fields
    (:func:`test_a_tool_codex_strips_states_its_rules_outside_its_fields`)."""
    from kiro_crew import mcp_cron

    text = mcp_instructions.CRON
    for kept in ("`Report(msg)` to deliver/keep", "refuses `async def`", "job not found"):
        assert kept in text, kept
    for moved in ("IANA", "timeout_secs", "verbose=true", "cron_remove_all", "fields"):
        assert moved not in text, moved
    (cron_add,) = [t for t in mcp_cron._list_tools() if t["name"] == "cron_add"]
    fields = cron_add["inputSchema"]["properties"]
    assert "IANA timezone" in fields["timezone"]["description"]
    assert "Distinct from 'timeout'" in fields["timeout_secs"]["description"]
    assert "~/.kiro/crew/crons/file.py:function" in fields["script"]["description"]


#: Codex's cut-off for field text. Of a tool whose input schema, as compact JSON, is
#: over this many characters it shows the model the description and each field's type,
#: and drops every field description (docs/architecture/mcp.md, *Server instructions
#: travel with the server*).
_CODEX_FIELD_TEXT_LIMIT = 5_000

#: Every tool over it, with the rules its caller cannot guess. They have to be in the
#: tool's description or its server's text, where every harness shows them.
_RULES_OUTSIDE_THE_FIELDS = {
    "kirocrew-cron::cron_add": (
        "script='~/.kiro/crew/crons/<file>.py:<function name>'",
        "it takes one argument, ctx",
        "ctx.message",
        "ctx.notify(text)",
        "an IANA name ('America/New_York') or 'local'",
        "the global config timezone, then 'local'",
        "timeout bounds a script/command subprocess",
        "timeout_secs bounds the whole run (default 1800, max 86400)",
        "`Report(msg)` to deliver/keep",
        "refuses `async def`",
    ),
    "kirocrew-core::monitor_start": (
        "every interval_secs",
        "the exit condition in the message",
        "call monitor_stop",
        "pass gate=false",
        "max_cycles then counts",
    ),
    "kirocrew-core::spawn_run": (
        "Valid names right now: scout.",
        "An unknown agent name is refused",
        "use spawn_sub_agents",
        "Parallel work goes in `tasks`",
        "model or reasoning_effort",
    ),
}


def test_a_tool_codex_strips_states_its_rules_outside_its_fields(monkeypatch) -> None:
    """A rule kept only in a field of one of these tools never reaches a Codex session,
    so moving it there loses it for every Codex user. A tool that grows past the limit
    fails here until the rules its caller needs are named above and stated outside
    its fields."""
    monkeypatch.setattr(mcp_core, "list_agents", lambda: [types.SimpleNamespace(name="scout")])
    # The computer server lists no tool until its owner switches it on.
    monkeypatch.setattr(enable_state, "is_enabled", lambda: True)
    shown: dict[str, str] = {}
    for server, module in _MANAGED_SERVER_TOOL_MODULES.items():
        tools = importlib.import_module(module)._list_tools()
        assert tools, server
        for tool in tools:
            schema = json.dumps(tool["inputSchema"], ensure_ascii=False, separators=(",", ":"))
            if len(schema) > _CODEX_FIELD_TEXT_LIMIT:
                server_text = mcp_instructions.BY_SERVER.get(server, "")
                shown[f"{server}::{tool['name']}"] = tool["description"] + server_text
    assert set(shown) == set(_RULES_OUTSIDE_THE_FIELDS)
    for tool_id, rules in _RULES_OUTSIDE_THE_FIELDS.items():
        for rule in rules:
            assert rule in shown[tool_id], (tool_id, rule)


def test_the_prompt_no_longer_carries_the_moved_bullets() -> None:
    """A moved bullet would reach a session twice, and one without the server once."""
    prompt = _PROMPT.read_text(encoding="utf-8")
    for line in prompt.splitlines():
        assert not line.startswith(
            (
                "- `cron_add`:",
                "- `cron_list`:",
                "- `cron_update(",
                "- `kirocrew-guide`",
                "- Peer sessions:",
            )
        ), line
    for phrase in ("Tree first, always", "computer_launch_app", "New sessions are EMPTY"):
        assert phrase not in prompt, phrase


def test_the_spawn_bullet_still_points_long_lived_work_at_peer_sessions() -> None:
    """The spawn-versus-peer-session choice is the spawn tools' and stays beside them."""
    prompt = _PROMPT.read_text(encoding="utf-8")
    spawn = next(line for line in prompt.splitlines() if line.startswith("- `spawn_run`:"))
    assert "These are the ONLY subagent mechanisms" in spawn
    assert "peer session (`session_create`) when that tool is present" in spawn


def test_the_guide_server_says_to_write_nothing_before_its_calls() -> None:
    """A "Show me around" reply opened with "Let me check the real layout first."
    before the guide: every word an agent writes is shown, so the guide server's
    own text and its find_ui description both say not to narrate the lookup."""
    from kiro_crew import mcp_guide

    assert "Write no text before these calls" in mcp_instructions.GUIDE
    (find_ui,) = [t for t in mcp_guide._tool_definitions() if t["name"] == "find_ui"]
    assert "with no text before the call" in find_ui["description"]
