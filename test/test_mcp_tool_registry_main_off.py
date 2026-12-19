"""Main's own tests for ``test_mcp_tool_registry.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import importlib

import pytest

from kiro_crew.mcp_tools import DOMAIN_MODULES


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


def _domain(name: str):
    return importlib.import_module(f"kiro_crew.mcp_tools.{name}")


def _all_handlers() -> dict[str, object]:
    out: dict[str, object] = {}
    for domain in DOMAIN_MODULES:
        out.update(_domain(domain).HANDLERS)
    return out


def _all_declared() -> list[str]:
    """Every tool name a domain declares, enabled or not.

    ``build_tool_list()`` is the ADVERTISED list and may omit a declared tool whose
    app is switched off (``app_tools.advertised()``); the two halves this file holds in
    sync are the declaration and the handler, so parity is read from ``schemas()``.
    """
    return [t["name"] for domain in DOMAIN_MODULES for t in _domain(domain).schemas()]


#: Domains whose tools come from installed apps' manifests: a fresh home declares none,
#: and a declared tool may carry its own ``title`` (``test_app_agent_tools.py``).
_MANIFEST_DOMAINS = frozenset({"app_tools"})


#: Modules in the package that are not tool domains: the tool table and its
#: dashboard port. Every other module must be a registered domain.
_SUPPORT_MODULES = frozenset({"table", "dashboard_client"})


# ── kirocrew-dashboard: one row per tool ────────────────────────────────────


def _dashboard_table():
    from kiro_crew.mcp_dashboard import TABLE

    return TABLE


def test_every_dashboard_tool_is_validated() -> None:
    """A row whose name is missing from the dashboard registry runs on raw args.

    ``ToolTable.validate`` passes an unregistered tool's arguments through as
    sent, so the registry and the table must name the same tools.
    """
    from kiro_crew.validation import MCP_DASHBOARD_SCHEMAS

    assert set(_dashboard_table().names()) == set(MCP_DASHBOARD_SCHEMAS)


def test_the_dashboard_advertises_its_rows_in_order(monkeypatch) -> None:
    """``tools/list`` is the rows in order, titled; ``_tool_definitions`` is untitled."""
    from kiro_crew import mcp_dashboard
    from kiro_crew.mcp_tool_titles import with_titles

    # Held on: with it off, `tools/list` drops `backend` from two rows on purpose
    # (test_session_harness_preview.py), which is not what this test compares.
    monkeypatch.setattr("kiro_crew.session_harness_preview.session_harness_enabled", lambda: True)
    # Held on for the same reason: with it off, `work_dispatch` drops `guidance`.
    monkeypatch.setattr("kiro_crew.worker_guidance.enabled", lambda cfg=None: True)
    # Held off, the default: `crew_list` is then the one row not listed.
    monkeypatch.setattr("kiro_crew.remote_dispatch.remote_dispatch_enabled", lambda: False)

    table = _dashboard_table()
    names = [n for n in table.names() if n != "crew_list"]
    assert [t["name"] for t in mcp_dashboard._list_tools()] == names
    assert all("title" not in d for d in mcp_dashboard._tool_definitions())
    assert mcp_dashboard._list_tools() == with_titles(
        mcp_dashboard.SERVER_NAME,
        [d for d in mcp_dashboard._tool_definitions() if d["name"] != "crew_list"],
    )
