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


def test_on_an_unreadable_live_listing_withholds_the_server(runtime_fabric_on, monkeypatch):
    from kiro_crew import mcp_discovery
    from kiro_crew import mcp_discovery_managed as managed
    from kiro_crew.apps.permissions import managed_tool_exclusion

    monkeypatch.setattr(mcp_discovery, "_managed_tools_in_process", lambda name: None)
    assert managed.managed_tool_names_for_policy("kirocrew-dashboard") is None
    manifest = AppManifest(
        name="app",
        version="1.0.0",
        displayName="A",
        description="A",
        permissions=Permissions(mcpTools=["work_dispatch"]),
    )
    assert "kirocrew-dashboard" in managed_tool_exclusion(manifest).servers


def test_on_an_empty_live_listing_is_an_answer_that_adds_nothing(runtime_fabric_on, monkeypatch):
    from kiro_crew import mcp_discovery
    from kiro_crew import mcp_discovery_managed as managed

    monkeypatch.setattr(mcp_discovery, "_managed_tools_in_process", lambda name: [])
    names = managed.managed_tool_names_for_policy("kirocrew-dashboard")
    assert names == _main_universe("kirocrew-dashboard")
