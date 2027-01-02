"""KAS staleness check: a batch reads fresh right after it is projected, whatever
mix of PreToolUse matchers the hooks carry.

The check re-reads the hooks against the servers the session's recorded answer
names (``approved_mcp_servers``). When an unscoped ``ask`` or ``deny`` cancels the
``mcp`` grant (a hook on a server the agent does not auto-approve, ``@mcp``, or the
author's own rule), that answer must still name the servers the projection read:
otherwise a bare tool-name hook reads as one on every capability, the fresh batch
reads stale, and every run ends in ``StaleProjectionError``.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
from kiro_crew.acp import kas_permissions
from kiro_crew.acp.kas_hook_mcp import approved_mcp_servers

#: Real tool names per server, as the MCP probe cache would hold them.
_TOOLS = {"srv": ["get_creds", "search"]}


def _tool_names(server):
    return _TOOLS.get(server)


_ALLOW_SRV = {"capability": "mcp", "match": ["srv/*"], "effect": "allow"}


def _still_approved(rules: list, matchers: list[str]) -> set[str]:
    """What the staleness check finds still auto-approved right after projection,
    read the way ``spec_hooks.hook_projection_stale`` reads it."""
    projected = kas_permissions.withhold_hook_gated_auto_approval(
        {"rules": rules}, matchers, mcp_tool_names=_tool_names
    )
    part = kas_permissions.unprompted_capabilities(projected)
    covered = kas_permissions.hook_gated_capabilities(
        matchers, mcp_servers=approved_mcp_servers(part), mcp_tool_names=_tool_names
    )
    return kas_permissions.hook_gated_auto_approved(covered, part)


@pytest.mark.parametrize(
    ("rules", "matchers"),
    [
        # An MCP-form hook on a server the agent does not auto-approve.
        ([_ALLOW_SRV], ["@other/x", "get_creds"]),
        ([_ALLOW_SRV], ["mcp__other__x", "get_creds"]),
        ([_ALLOW_SRV], ["@other/x|get_creds"]),
        # A server-only hook on such a server.
        ([_ALLOW_SRV], ["@other", "get_creds"]),
        # A hook on all of MCP.
        ([_ALLOW_SRV], ["@mcp", "get_creds"]),
        # The author's own unscoped rule cancels the grant.
        ([_ALLOW_SRV, {"capability": "mcp", "effect": "ask"}], ["get_creds"]),
        ([_ALLOW_SRV, {"capability": "mcp", "effect": "deny"}], ["get_creds"]),
    ],
)
def test_a_cancelled_mcp_grant_with_a_bare_hook_reads_fresh(rules, matchers):
    assert _still_approved(rules, matchers) == set()


@pytest.mark.parametrize(
    "matchers",
    [
        ["@srv/get_creds", "get_creds"],
        ["@srv", "get_creds"],
        ["get_creds"],
        ["@other/x"],
        ["*", "get_creds"],
    ],
)
def test_a_live_mcp_grant_with_a_bare_hook_still_reads_fresh(matchers):
    assert _still_approved([_ALLOW_SRV], matchers) == set()


def test_the_cancelled_grant_still_names_its_servers_and_asks_for_all_of_mcp():
    # The hook on an unapproved server keeps every MCP call on Crew's path, where
    # both hooks run: the projection itself is what it was.
    projected = kas_permissions.withhold_hook_gated_auto_approval(
        {"rules": [_ALLOW_SRV]}, ["@other/x", "get_creds"], mcp_tool_names=_tool_names
    )
    assert projected["rules"] == [_ALLOW_SRV, {"capability": "mcp", "effect": "ask"}]
    approved = kas_permissions.auto_approved_capabilities(projected)
    assert approved == {"mcp-server:srv"}
    assert approved_mcp_servers(approved) == {"srv"}


@pytest.mark.parametrize(
    ("rules", "matchers"),
    [
        ([_ALLOW_SRV], ["@other/x", "get_creds"]),
        ([_ALLOW_SRV], ["@mcp", "get_creds"]),
        ([_ALLOW_SRV, {"capability": "mcp", "effect": "ask"}], ["get_creds"]),
    ],
)
def test_a_cancelled_mcp_grant_never_reads_as_auto_approved(rules, matchers):
    # The server entries name where the grant pointed; they never grant a call.
    from kiro_crew.acp.batch_guard import _auto_approved

    projected = kas_permissions.withhold_hook_gated_auto_approval(
        {"rules": rules}, matchers, mcp_tool_names=_tool_names
    )
    approved = kas_permissions.auto_approved_capabilities(projected)
    assert "mcp" not in approved
    assert not any(e.startswith("mcp-held:") for e in approved)
    for resource in ("srv/get_creds", "srv/search", "other/x"):
        assert not _auto_approved(projected["rules"], resource)
    # Every MCP coverage entry still reads as not auto-approved.
    covered = {"mcp", "mcp:srv/get_creds", "mcp:srv/*", "mcp:*/get_creds"}
    assert kas_permissions.hook_gated_auto_approved(covered, approved) == set()


def test_an_entry_that_only_names_servers_lets_kas_decide_nothing():
    # Every capability asks, and the `mcp` allow only names where it pointed:
    # nothing is decided without Crew, so the stale check has nothing to read.
    from kiro_crew.acp.kas_subagent_targets import registered_unprompted

    entry = {"permissions": {"rules": [{"capability": "all", "effect": "deny"}, _ALLOW_SRV]}}
    assert kas_permissions.unprompted_capabilities(entry["permissions"]) == {"mcp-server:srv"}
    assert registered_unprompted(None, [entry]) == []
    assert registered_unprompted(frozenset({"mcp-server:srv"}), []) == []


def test_a_hook_added_later_on_a_built_in_still_reads_stale():
    # The fix must not hide a real gap: a shell hook added after the batch was
    # projected still re-projects it.
    projected = kas_permissions.withhold_hook_gated_auto_approval(
        {"rules": [_ALLOW_SRV]}, ["@other/x", "get_creds"], mcp_tool_names=_tool_names
    )
    part = kas_permissions.unprompted_capabilities(projected)
    matchers = ["@other/x", "get_creds", "execute_bash"]
    covered = kas_permissions.hook_gated_capabilities(
        matchers, mcp_servers=approved_mcp_servers(part), mcp_tool_names=_tool_names
    )
    assert "shell" in kas_permissions.hook_gated_auto_approved(covered, part)


@pytest.fixture
def worker_spec(monkeypatch, tmp_path):
    """An agent file that auto-approves ``srv`` and hooks a tool on another server
    and an ``srv`` tool by its bare name, with the Hooks page empty."""
    from kiro_crew.acp import kas_agents
    from kiro_crew.agent_sdk import spec_hooks
    from kiro_crew.hooks import ScriptHookStore

    agents = tmp_path / "home" / "agents"
    agents.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    monkeypatch.setattr(kas_permissions, "cached_mcp_tool_names", _tool_names)
    store = ScriptHookStore(config_dir=tmp_path / "hooks")
    monkeypatch.setattr(kas_agents, "get_global_hook_store", lambda: store)
    hooks = [{"matcher": m, "command": "guard.sh"} for m in ("@other/x", "get_creds")]
    spec = {
        "name": "worker",
        "prompt": "You do the work.",
        "tools": ["*"],
        "allowedTools": ["fs_read", "@srv"],
        "hooks": {"preToolUse": hooks},
    }
    (agents / "worker.json").write_text(json.dumps(spec), encoding="utf-8")
    spec_hooks._cache.clear()
    yield
    spec_hooks._cache.clear()


@pytest.mark.asyncio
async def test_a_run_with_the_mixed_hooks_starts_on_a_fresh_batch(worker_spec):
    from kiro_crew.acp.harness.kas import KasHarness
    from kiro_crew.agent_sdk import spec_hooks
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.capabilities import capabilities_for

    extras = await KasHarness().session_extras("worker", work_dir=None)
    handle = SimpleNamespace()
    KasHarness().record_session_projection(handle, extras.custom_agents, "worker")

    async def _shutdown():
        return None

    live = SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KAS),
        kas_auto_approved_capabilities=handle.kas_auto_approved,
        kas_registered_agents=handle.kas_registered_agents,
        kas_projected_agent=handle.kas_projected_agent,
        shutdown=_shutdown,
    )

    async def _recreate():
        return live

    assert await spec_hooks.hook_projection_stale(live, "worker") is False
    # The run's own path: a fresh batch is used as it is, never replaced.
    assert await spec_hooks.replace_stale_shared_session(live, "worker", _recreate) is live
