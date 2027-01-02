"""The dashboard table and the Runtime Fabric's ``work_grant_mcp`` row.

Off, the table answers as main: ``tools/list`` has no such row, and a call's arguments
are validated against main's registry only, loading no fabric module. On, the row is
listed, and its arguments meet the same schema at the MCP layer that the pushed head
used (``fabric_fields_on.WORK_GRANT_MCP_SCHEMA``), before they reach the route.
"""

from __future__ import annotations

import sys

import pytest

from kiro_crew.validation_parts.field_engine import ValidationError

_BAD = {"item_id": "not-an-item", "servers": ["slack"]}
_GOOD = {"item_id": "it_0123abcd", "servers": ["slack"]}


def _table():
    from kiro_crew.fabric_fields import table_served
    from kiro_crew.mcp_dashboard import TABLE

    return table_served(TABLE) or TABLE


def test_off_the_row_is_not_listed_and_its_arguments_pass_as_main(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    table = _table()
    monkeypatch.delitem(sys.modules, "kiro_crew.fabric_fields_on", raising=False)
    assert "work_grant_mcp" not in {d["name"] for d in table.list()}
    # Main has no such tool: no schema, the arguments are returned as sent.
    assert table.validate("work_grant_mcp", dict(_BAD)) == _BAD
    assert "kiro_crew.fabric_fields_on" not in sys.modules


def test_on_the_row_is_listed_and_its_arguments_meet_the_schema(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    table = _table()
    assert "work_grant_mcp" in {d["name"] for d in table.list()}
    assert table.validate("work_grant_mcp", dict(_GOOD))["item_id"] == "it_0123abcd"
    with pytest.raises(ValidationError):
        table.validate("work_grant_mcp", dict(_BAD))
