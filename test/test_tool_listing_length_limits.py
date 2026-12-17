"""A session or work tool's listing states the length limit its validator enforces."""

from __future__ import annotations

import pytest

from kiro_crew import mcp_dashboard_tool_list, mcp_work_tool_list
from kiro_crew.validation import MCP_DASHBOARD_SCHEMAS, MCP_WORK_SCHEMAS
from kiro_crew.validation_parts.field_engine import ValidationError, validate_field

#: Each free-text field whose validator refuses a value past its limit, with the listing
#: that serves it and the registry that checks it.
CASES = [
    (mcp_dashboard_tool_list, MCP_DASHBOARD_SCHEMAS, "session_set_note", "note"),
    (mcp_dashboard_tool_list, MCP_DASHBOARD_SCHEMAS, "session_send", "message"),
    (mcp_dashboard_tool_list, MCP_DASHBOARD_SCHEMAS, "session_create", "message"),
    (mcp_dashboard_tool_list, MCP_DASHBOARD_SCHEMAS, "session_broadcast", "message"),
    (mcp_dashboard_tool_list, MCP_DASHBOARD_SCHEMAS, "work_dispatch", "seed"),
    (mcp_work_tool_list, MCP_WORK_SCHEMAS, "work_ledger_record", "decision"),
    (mcp_work_tool_list, MCP_WORK_SCHEMAS, "work_ledger_record", "goal"),
]
_IDS = [f"{tool}.{field}" for _listing, _registry, tool, field in CASES]


def _spec(registry, tool, field):
    return next(spec for spec in registry[tool].fields if spec.name == field)


def _served(listing, tool, field):
    definition = next(d for d in listing._tool_definitions() if d["name"] == tool)
    return definition["inputSchema"]["properties"][field]


@pytest.mark.parametrize(("listing", "registry", "tool", "field"), CASES, ids=_IDS)
def test_the_listing_states_the_limit_the_validator_enforces(listing, registry, tool, field):
    bound = _spec(registry, tool, field).max_len
    served = _served(listing, tool, field)

    assert bound > 0
    assert served.get("maxLength") == bound
    assert str(bound) in served["description"]


@pytest.mark.parametrize(
    ("tool", "field"),
    [
        ("session_set_note", "note"),
        ("session_send", "message"),
        ("session_create", "message"),
        ("session_broadcast", "message"),
        ("work_dispatch", "seed"),
    ],
)
def test_a_session_tool_names_its_limit_as_a_hard_limit(tool, field):
    bound = _spec(MCP_DASHBOARD_SCHEMAS, tool, field).max_len
    served = _served(mcp_dashboard_tool_list, tool, field)

    assert f"HARD LIMIT: {bound} characters" in served["description"]


@pytest.mark.parametrize(("listing", "registry", "tool", "field"), CASES, ids=_IDS)
def test_control_the_validator_refuses_past_the_limit_and_keeps_a_value_at_it(
    listing, registry, tool, field
):
    spec = _spec(registry, tool, field)
    at_limit = "x" * spec.max_len

    assert validate_field(at_limit, spec) == at_limit
    with pytest.raises(ValidationError):
        validate_field(at_limit + "x", spec)
