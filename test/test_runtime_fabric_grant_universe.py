"""``work_grant_mcp`` is in the managed-tool universe every permission surface reads.

With the runtime fabric on, ``kirocrew-dashboard`` lists ``work_grant_mcp``, so an app
that declared only ``work_dispatch`` must get it in its ``managedToolPolicy.exclude``
and be refused it at ``tools/call``. Off, the universe is main's.
"""

from __future__ import annotations

import pytest

from kiro_crew.apps.manifest import AppManifest, Permissions
from kiro_crew.apps.permissions import managed_tools_to_exclude
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mcp_shared_policy import ToolPolicy

GRANT = "work_grant_mcp"


def _app_policy() -> ToolPolicy:
    manifest = AppManifest(
        name="app",
        version="1.0.0",
        displayName="A",
        description="A",
        permissions=Permissions(mcpTools=["work_dispatch"]),
    )
    return ToolPolicy(frozenset(managed_tools_to_exclude(manifest)), "")


def test_on_an_app_without_the_grant_is_refused_it(runtime_fabric_on):
    policy = _app_policy()
    assert policy.excludes("kirocrew-dashboard", GRANT)
    assert not policy.excludes("kirocrew-dashboard", "work_dispatch")


def test_on_a_manifest_that_names_the_grant_keeps_it(runtime_fabric_on):
    manifest = AppManifest(
        name="app",
        version="1.0.0",
        displayName="A",
        description="A",
        permissions=Permissions(mcpTools=["work_dispatch", GRANT]),
    )
    assert GRANT not in managed_tools_to_exclude(manifest)


def _main_universe(server: str) -> list[str] | None:
    """Main's answer: each name of the module's ``_tool_definitions()``, in order."""
    import importlib

    from kiro_crew.mcp_discovery import _MANAGED_SERVER_TOOL_MODULES

    module = importlib.import_module(_MANAGED_SERVER_TOOL_MODULES[server])
    definitions = getattr(module, "_tool_definitions", None)
    if not callable(definitions):
        return None
    return [t["name"] for t in definitions() if isinstance(t, dict) and t.get("name")]


def test_off_the_universe_is_mains_and_reads_no_live_listing(monkeypatch):
    from kiro_crew import mcp_discovery
    from kiro_crew import mcp_discovery_managed as managed
    from kiro_crew.mcp_discovery import _MANAGED_SERVER_TOOL_MODULES

    if runtime_fabric_on():
        pytest.skip("the whole run is forced on; the off claim is read in the default run")
    reads: list[str] = []

    def spy(name: str):
        reads.append(name)
        return []

    monkeypatch.setattr(mcp_discovery, "_managed_tools_in_process", spy)
    checked = 0
    for server in _MANAGED_SERVER_TOOL_MODULES:
        expected = _main_universe(server)
        if expected is None:
            continue
        assert managed.managed_tool_names_for_policy(server) == expected
        checked += 1
    assert checked and reads == []
    assert GRANT not in _app_policy().excluded


def test_on_the_universe_adds_only_the_live_listings_extra_names(runtime_fabric_on):
    from kiro_crew import mcp_discovery_managed as managed

    names = managed.managed_tool_names_for_policy("kirocrew-dashboard")
    assert names is not None and names.count(GRANT) == 1
    assert names[:-1] == _main_universe("kirocrew-dashboard")
    from kiro_crew.mcp_discovery import _MANAGED_SERVER_TOOL_MODULES

    for server in _MANAGED_SERVER_TOOL_MODULES:
        expected = _main_universe(server)
        if expected is not None and server != "kirocrew-dashboard":
            assert managed.managed_tool_names_for_policy(server) == expected


def _unreadable_live_read(monkeypatch) -> None:
    """The dashboard's own listing fails to read: its config read raises."""
    from kiro_crew import remote_dispatch

    def refuse() -> bool:
        raise OSError("config unreadable")

    monkeypatch.setattr(remote_dispatch, "remote_dispatch_enabled", refuse)


def test_on_an_unreadable_live_listing_keeps_main_names_and_the_grant(
    runtime_fabric_on, monkeypatch
):
    from kiro_crew import mcp_discovery_managed as managed
    from kiro_crew.apps.permissions import managed_tool_exclusion

    _unreadable_live_read(monkeypatch)
    assert managed._managed_tools_in_process("kirocrew-dashboard") is None
    names = managed.managed_tool_names_for_policy("kirocrew-dashboard")
    assert names == [*_main_universe("kirocrew-dashboard"), GRANT]
    manifest = AppManifest(
        name="app",
        version="1.0.0",
        displayName="A",
        description="A",
        permissions=Permissions(mcpTools=["work_dispatch"]),
    )
    exclusion = managed_tool_exclusion(manifest)
    assert GRANT in exclusion.tools
    assert "kirocrew-dashboard" not in exclusion.servers


@pytest.mark.asyncio
@pytest.mark.parametrize("tools,hidden", [(["work_dispatch"], []), (["cron_add"], ["dash"])])
async def test_on_an_unreadable_live_listing_the_start_barrier_still_starts(
    tools, hidden, runtime_fabric_on, monkeypatch, tmp_path
):
    import asyncio
    import json

    from session_handle_helpers import bare_session_handle

    from kiro_crew.acp import mcp_start_wait, runtime_session_load
    from kiro_crew.acp.mcp_session_report import McpSessionReport
    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_KAS_MCP_STATUS, JsonRpcMessage
    from kiro_crew.apps.bridges_agents import _enforce_declared_mcp_tools

    dash = "kirocrew-dashboard"
    monkeypatch.setattr("kiro_crew.mcp_listing_gateway._package_tree_is_sealed", lambda: True)
    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr("kiro_crew.config.paths.kiro_agents_dir", lambda: agents)
    monkeypatch.setattr(runtime_session_load, "_declared_governed", lambda: False)
    monkeypatch.setattr(runtime_session_load, "MOUNTED_MCP_WAIT_SECS", 0)
    _unreadable_live_read(monkeypatch)
    manifest = AppManifest(
        name="app",
        version="1.0.0",
        displayName="A",
        description="A",
        permissions=Permissions(mcpTools=tools),
    )
    policy = _enforce_declared_mcp_tools({"name": "x"}, manifest)["managedToolPolicy"]
    assert "excludeServers" not in policy and GRANT in policy["exclude"]
    spec = {"name": "ag", "tools": ["read", f"@{dash}"], "managedToolPolicy": policy}
    (agents / "ag.json").write_text(json.dumps(spec))
    params = {
        "sessionId": "sess-r3",
        "mcpServers": [{"name": dash}],
        "_meta": {"kiro": {"customAgents": [{"id": "ag", "tools": ["read", f"@{dash}"]}]}},
    }
    runtime = AcpRuntime(work_dir=tmp_path / "ws", sandbox_mode="off", acp_backend=ACP_BACKEND_KAS)
    handle = bare_session_handle("sess-r3", runtime=runtime)
    handle.kas_bundle_engine_version = ""
    handle._mcp_report = McpSessionReport()
    handle._mcp_report.begin_session([])
    handle._queue = asyncio.Queue()
    client = {"kiro": {"resource": {"source": {"origin": "client"}}}}
    frame = JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS,
        params={
            "sessionId": "sess-r3",
            "servers": [
                {
                    "name": dash,
                    "status": "connected",
                    "tools": [{"name": "work_dispatch"}],
                    "_meta": client,
                }
            ],
        },
    )
    handle._mcp_report.fold_frame(frame)
    handle._queue.put_nowait(frame)
    handle._apply_init_notification = lambda *_a, **_k: None
    got = mcp_start_wait.policy_hidden_servers("ag", (dash,))
    assert sorted(got) == [dash for _ in hidden]
    # Returns at once: a refused start would wait out this whole budget, then raise.
    await runtime._wait_managed_mcp(handle, params, "ag", 30.0, 0)


def test_on_an_empty_live_listing_is_an_answer_that_adds_nothing(runtime_fabric_on, monkeypatch):
    from kiro_crew import mcp_discovery
    from kiro_crew import mcp_discovery_managed as managed

    monkeypatch.setattr(mcp_discovery, "_managed_tools_in_process", lambda name: [])
    names = managed.managed_tool_names_for_policy("kirocrew-dashboard")
    assert names == _main_universe("kirocrew-dashboard")
