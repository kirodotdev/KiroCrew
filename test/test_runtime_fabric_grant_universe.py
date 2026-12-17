"""``work_grant_mcp`` is in the managed-tool universe every permission surface reads.

With the runtime fabric on, ``kirocrew-dashboard`` lists ``work_grant_mcp``, so an app
that declared only ``work_dispatch`` must get it in its ``managedToolPolicy.exclude``
and be refused it at ``tools/call``. Off, the universe is main's.
"""

from __future__ import annotations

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


def test_the_universe_holds_the_grant_only_when_the_fabric_is_on():
    assert (GRANT in _app_policy().excluded) is runtime_fabric_on()
