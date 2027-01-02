"""The work-ledger tool schemas with the runtime fabric off and on.

Main's schema test stays in ``test_work_ledger_tools.py`` with the switch off; this
table pins both halves: the validator is main's, widened per call on.
"""

from __future__ import annotations

import pytest

from kiro_crew import validation
from kiro_crew import work_ledger as wl


@pytest.mark.parametrize("fabric", [False, True])
def test_the_tool_schemas_spell_the_stores_cap_ceilings(fabric, monkeypatch):
    """The validator is main's, bounded at main's 32, and widened per call to the
    fabric's ceiling with the fabric on (``fabric_fields.narrowed``). The MCP schema is
    built per list, so it quotes the bound in force: main's off, the fabric's on."""
    from kiro_crew import mcp_work

    if fabric:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    ceiling = wl.FABRIC_MAX_GOAL_CONCURRENCY_CAP if fabric else wl.MAX_GOAL_CONCURRENCY_CAP

    from kiro_crew.fabric_fields import narrowed

    record = validation.WORK_LEDGER_RECORD_SCHEMA
    assert all(f.name != "item_cap" for f in record.fields)
    concurrency = next(f for f in record.fields if f.name == "concurrency_cap")
    assert (concurrency.min_val, concurrency.max_val) == (1, wl.MAX_GOAL_CONCURRENCY_CAP)
    in_force = next(f for f in narrowed(record).fields if f.name == "concurrency_cap")
    assert in_force.max_val == ceiling
    tool = next(t for t in mcp_work._tool_definitions() if t["name"] == "work_ledger_record")
    props = tool["inputSchema"]["properties"]
    assert "item_cap" not in props and "item_cap" not in mcp_work._RECORD_FIELDS
    assert props["concurrency_cap"]["maximum"] == ceiling == wl.max_goal_concurrency_cap()
    default = (
        "default none where chats share; else 32."
        if fabric
        else f"default {ceiling}, the store's own bound."
    )
    assert default in props["concurrency_cap"]["description"]
    assert wl.MAX_GOAL_CONCURRENCY_CAP == 32
    assert "concurrency_cap" in mcp_work._RECORD_FIELDS
