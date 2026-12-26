"""What core holds of the pinned Dev Fleet app's pod tools, read from its pin row.

Dev Fleet declares the ``pod_*`` tools in its manifest and serves them through the
``agentTools`` seam; with no wheel copy, core reads the pin row's frozen block. What is
worth pinning here is the core side of that path:

* every pod route the frozen ``hostGrants`` names is admitted for the internal secret
  on an adopted record, and the bare ``/pod`` prefix never is,
* the core relay hands every other pod reply on unchanged,
* the tools keep their ``pod_*`` names in the core listing, and no core domain or core
  table keys a tool or a capability on the app.
"""

from __future__ import annotations

import pytest

_POD_TOOLS = ("pod_up", "pod_restart", "pod_down", "pod_status", "pod_ls")
#: Every declared tool: lifecycle, API call and the provision run.
_ALL_POD_TOOLS = (
    *_POD_TOOLS,
    "pod_api",
    "pod_provision_start",
    "pod_provision_status",
)


_EXPECTED_ROUTES = {
    ("POST", "/api/apps/dev-fleet/pod/up"),
    ("POST", "/api/apps/dev-fleet/pod/restart"),
    ("POST", "/api/apps/dev-fleet/pod/down"),
    ("GET", "/api/apps/dev-fleet/pod/status"),
    ("GET", "/api/apps/dev-fleet/pod/list"),
}


def test_every_route_is_named_in_the_strict_internal_table(monkeypatch) -> None:
    """An unlisted route 403s for the agent; a listed prefix admits its whole subtree.

    Both halves matter, so this asserts the paths are present AND that the bare
    ``/pod`` prefix is not -- Dev Fleet's neighbourhood includes worktree prune and
    the Make Live cutover, which must never inherit an internal-secret grant. The
    paths come from the pin row's frozen ``hostGrants``, which apply to a record
    adopted under pin trust, so the set is the one the middleware chains build once
    the boot has adopted it.
    """
    from kiro_crew.apps import builtin_adoption_gate
    from kiro_crew.dashboard.server import _MIXED_INTERNAL_API_PATHS, _strict_internal_api_paths

    monkeypatch.setattr(
        builtin_adoption_gate, "adopted_under_pin_trust", lambda name: name == "dev-fleet"
    )
    strict = _strict_internal_api_paths()
    for _method, path in _EXPECTED_ROUTES:
        assert path in strict, path
    assert "/api/apps/dev-fleet/pod" not in strict
    # Strict, not mixed: no browser calls these. The dashboard's pod buttons go
    # through the app-backend reverse proxy instead.
    assert not any(p.startswith("/api/apps/dev-fleet/pod") for p in _MIXED_INTERNAL_API_PATHS)


@pytest.mark.parametrize(
    "text",
    [
        "Pod `kc-wt-1`: up port=7913 health=200 memory=4G cpu=200%",
        "2 pod(s) active:\n  kc-wt-1  port=7913 health=200\n  kc-wt-2  port=7940 health=0",
        "Pod `kc-wt-1` is stopped and its data directory reclaimed.",
        "Error: pod up 'kc-wt-1' failed [pod_up_failed]: no built dist",
    ],
)
def test_the_core_relays_every_other_pod_reply_unchanged(text: str) -> None:
    from kiro_crew.mcp_tools import app_tools

    assert app_tools._text_answer("pod_ls", {"text": text}) == text


def test_the_pod_tools_keep_their_names_in_the_core_listing() -> None:
    """The names an agent, a skill or a policy knows stay ``pod_*``, under ``kirocrew-core``."""
    from kiro_crew.apps import app_agent_tools
    from kiro_crew.mcp_tools import app_tools, build_tool_names

    shipped = {t.name for t in app_agent_tools.shipped_tools.__wrapped__() if t.app == "dev-fleet"}
    assert shipped == set(_ALL_POD_TOOLS)
    assert set(_ALL_POD_TOOLS) <= set(build_tool_names())
    assert set(_ALL_POD_TOOLS) <= set(app_tools.HANDLERS)
    # No core domain declares them any more, so nothing in core keys a tool on this app.
    assert not set(_ALL_POD_TOOLS) & app_tools._core_tool_names()


def test_adoption_no_longer_refuses_dev_fleet_on_a_core_tool_table() -> None:
    """E10 refused a pin for an app a core table keys a capability on."""
    from kiro_crew.apps.builtin_adoption_checks import core_named_apps

    assert "dev-fleet" not in core_named_apps()
