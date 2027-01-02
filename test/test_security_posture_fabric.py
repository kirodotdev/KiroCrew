"""The posture view's validated tool schemas follow the runtime fabric's switch.

With the switch on, the fabric's own tool (``work_grant_mcp``, validated per call
through ``fabric_fields.schema_of``) is listed as the dashboard registry's, as the
pushed head listed it; with it off the list is main's and has no ``work_grant_mcp``.
"""

from __future__ import annotations

from kiro_crew.security_posture_controls import _tool_schema_items


def _listed() -> list[tuple[str, str]]:
    return [(item.label, item.detail) for item in _tool_schema_items()]


def test_on_the_fabric_tool_schema_is_listed(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    assert ("work_grant_mcp", "MCP_DASHBOARD_SCHEMAS") in _listed()


def test_off_no_fabric_tool_schema_is_listed(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert "work_grant_mcp" not in {label for label, _detail in _listed()}
