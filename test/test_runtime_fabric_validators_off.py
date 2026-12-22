"""With the Runtime Fabric off, every argument validator answers as main's does.

The schemas are built at import, so they carry the fabric's arguments in both states;
``fabric_fields.narrowed`` takes them out per call while the fabric is
off. Main's own answers at MAIN_BASE are the oracle: each text below is what its
validator says to the same call, byte for byte, "accepted fields" included. With the
fabric on each name is accepted, as on the trunk.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew import fabric_fields, fabric_fields_on
from kiro_crew import validation as v
from kiro_crew import work_ledger_records as wl
from kiro_crew.validation_parts import field_engine

#: (schema, gated name) -> main's refusal, read off main's validators.
MAINS_ANSWERS: dict[tuple[str, str], str] = {
    ("MCP_CORE_SCHEMAS.spawn_run", "mcp_servers"): (
        "mcp_servers: unknown field for tool 'spawn_run'; accepted fields: task, tasks, "
        "agent, agents, max_turns, cwd, isolate, model, reasoning_effort, backend, label, "
        "task_kind, light, keep, silent, include_memory, include_lessons, include_project, "
        "crew, target_member"
    ),
    ("MCP_CORE_SCHEMAS.spawn_sub_agents", "mcp_servers"): (
        "mcp_servers: unknown field for tool 'spawn_sub_agents'; accepted fields: agents, "
        "cwd, silent, include_memory, include_lessons, include_project"
    ),
    ("SPAWN_CONTINUE_SCHEMA", "mcp_servers"): (
        "mcp_servers: unknown field for tool 'spawn_continue'; accepted fields: "
        "conversation, task, agent, max_turns, model"
    ),
    ("MCP_CORE_SCHEMAS.task_run", "mcp_servers"): (
        "mcp_servers: unknown field for tool 'task_run'; accepted fields: spec, name, "
        "include_memory"
    ),
    ("MCP_DASHBOARD_SCHEMAS.session_create", "mcp_servers"): (
        "mcp_servers: unknown field for tool 'session_create'; accepted fields: title, "
        "agent, agent_kind, folder, model, reasoning_effort, backend, autocompact_pct, crew, "
        "work_item, requires, message, skills, include_memory, include_lessons"
    ),
    **{
        ("MCP_DASHBOARD_SCHEMAS.work_dispatch", name): (
            f"{name}: unknown field for tool 'work_dispatch'; accepted fields: title, "
            "acceptance, agent, agent_kind, folder, session_title, seed, model, "
            "reasoning_effort, backend, skills, guidance"
        )
        for name in ("mcp_servers", "items", "retry_unbound")
    },
    **{
        ("MCP_WORK_SCHEMAS.work_ledger_read", name): (
            f"{name}: unknown field for tool 'work_ledger_read'; accepted fields: events, "
            "item_id, state, since, compact"
        )
        for name in ("summary", "limit", "after")
    },
    **{
        ("MCP_WORK_SCHEMAS.accept_eval", name): (
            f"{name}: unknown field for tool 'accept_eval'; accepted fields: items, item_id"
        )
        for name in ("settle", "close_workers")
    },
}


@pytest.fixture(params=[False, True], ids=["off", "on"])
def fabric(request) -> bool:
    if request.param:
        request.getfixturevalue("runtime_fabric_on")
    else:
        request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
    return request.param


def _schema(key: str) -> field_engine.ToolSchema:
    registry, _, tool = key.partition(".")
    return getattr(v, registry)[tool] if tool else getattr(v, registry)


def _answer(schema: field_engine.ToolSchema, args: dict[str, Any]) -> str:
    try:
        v.validate_tool_args(args, schema)
    except v.ValidationError as refused:
        return str(refused)
    return "accepted"


@pytest.mark.parametrize("key, name", sorted(MAINS_ANSWERS))
def test_a_gated_name_is_refused_with_mains_text_off_and_taken_on(fabric, key, name):
    answer = _answer(_schema(key), {name: True})
    if fabric:
        assert "unknown field" not in answer
    else:
        assert answer == MAINS_ANSWERS[(key, name)]


def test_every_registered_schema_of_a_gated_tool_is_narrowed_off(fabric):
    """Walked, not listed: every registry and every module-level schema of a tool the
    fabric gates refuses each gated name off, whichever entry validates it."""
    seen = set()
    for name in dir(v):
        obj = getattr(v, name)
        schemas = obj.values() if isinstance(obj, dict) else [obj]
        for schema in schemas:
            if isinstance(schema, field_engine.ToolSchema):
                for gated in fabric_fields_on.FABRIC_FIELDS.get(schema.tool_name, ()):
                    seen.add(schema.tool_name)
                    refused = "unknown field" in _answer(schema, {gated: True})
                    assert refused is not fabric, (name, gated)
    assert seen == set(fabric_fields_on.FABRIC_FIELDS)


def test_a_cap_past_mains_bound_is_refused_with_mains_text_off(fabric):
    answer = _answer(v.WORK_LEDGER_RECORD_SCHEMA, {"action": "goal", "concurrency_cap": 33})
    assert answer == ("accepted" if fabric else "concurrency_cap: must be <= 32")
    cap = next(f for f in v.WORK_LEDGER_RECORD_SCHEMA.fields if f.name == "concurrency_cap")
    assert cap.max_val == wl.MAX_GOAL_CONCURRENCY_CAP


@pytest.mark.parametrize("count", [50, 51])
def test_a_broadcast_past_mains_targets_bound_is_refused_with_mains_text_off(fabric, count):
    """Main (MAIN_BASE) answers a 51-target ``session_broadcast`` at its schema,
    ``targets: exceeds max items 50``, and sends no request; on, the bound is 256."""
    args = {"message": "hi", "mode": "queue", "targets": [f"chat-{i}" for i in range(count)]}
    answer = _answer(v.SESSION_BROADCAST_SCHEMA, args)
    refused = count > 50 and not fabric
    assert answer == ("targets: exceeds max items 50" if refused else "accepted")


def test_the_validators_gate_what_the_lists_gate():
    for tool, added in fabric_fields_on._ADDED_PROPERTIES.items():
        assert fabric_fields_on.FABRIC_FIELDS[tool] == {name for _a, name, _s in added}, tool
    assert {fabric_fields_on.WORK_GRANT_MCP_ROW["name"]} == fabric_fields.FABRIC_TOOLS


def test_accept_eval_refuses_settle_off_at_the_work_servers_entry(fabric):
    from kiro_crew import mcp_work

    args = {"settle": True, "close_workers": True}
    if fabric:
        assert mcp_work._validate_args("accept_eval", args) == args
    else:
        with pytest.raises(v.ValidationError) as refused:
            mcp_work._validate_args("accept_eval", args)
        # Main names a call's other unknown fields too.
        assert str(refused.value) == MAINS_ANSWERS[
            ("MCP_WORK_SCHEMAS.accept_eval", "settle")
        ].replace("; accepted fields", "; also unknown: close_workers; accepted fields")


def test_work_grant_mcp_is_an_unknown_tool_off(fabric):
    from kiro_crew.mcp_dashboard import TABLE
    from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
    from kiro_crew.mcp_tools.table import Caller, ToolContext

    routes = {"POST /api/work-ledger/grant-mcp": {"ok": True, "servers_added": []}}
    ctx = ToolContext(InMemoryDashboardClient(routes), Caller.strict("dashboard:chat-1-100"))
    # The table the server dispatches through: main's off, the fabric's on.
    table = TABLE
    out = table.call("work_grant_mcp", {"item_id": "it_00000000", "servers": ["x"]}, ctx)
    assert (out == "Error: unknown tool 'work_grant_mcp'") is not fabric
    # Main has no schema for the name, so even arguments its schema would refuse
    # reach the unknown-tool answer.
    if not fabric:
        assert table.call("work_grant_mcp", {}, ctx) == "Error: unknown tool 'work_grant_mcp'"


@pytest.mark.parametrize("bound", [10, 100, None])
def test_an_app_schema_with_a_concurrency_cap_answers_as_on_main(fabric, bound):
    """Only Crew's own ``work_ledger_record`` takes main's bound off; an app tool's
    field keeps its own bound in both states, as on main."""
    schema = field_engine.ToolSchema(
        "app_tool", [field_engine.FieldSpec("concurrency_cap", int, min_val=1, max_val=bound)]
    )
    for value in (5, 20, 50, 150):
        taken = bound is None or value <= bound
        assert (_answer(schema, {"concurrency_cap": value}) == "accepted") is taken, value


@pytest.mark.parametrize(
    "tool, name", [("accept_eval", "settle"), ("session_create", "mcp_servers")]
)
def test_an_app_tool_named_like_a_crew_tool_keeps_its_fields(fabric, tool, name):
    """Narrowing keys on Crew's own registered schema, not on the tool's name."""
    schema = field_engine.ToolSchema(tool, [field_engine.FieldSpec(name, bool)])
    assert _answer(schema, {name: True}) == "accepted"


def test_on_a_batch_retry_needs_no_template_and_every_other_call_does(runtime_fabric_on):
    """The gateway's own recovery line is ``work_dispatch retry_unbound=true``."""
    schema = v.MCP_DASHBOARD_SCHEMAS["work_dispatch"]
    got = field_engine.validate_tool_args({"retry_unbound": True}, schema)
    assert got["retry_unbound"] is True and "title" not in got
    full = {"title": "t", "acceptance": {}, "agent": "a", "seed": "s"}
    assert field_engine.validate_tool_args(full, schema)["title"] == "t"
    for name in full:
        for more in ({}, {"retry_unbound": False}, {"items": [{}]}):
            args = {k: val for k, val in full.items() if k != name} | more
            with pytest.raises(v.ValidationError, match=f"^{name}: "):
                field_engine.validate_tool_args(args, schema)


@pytest.mark.parametrize("name", ["title", "agent", "seed"])
def test_an_empty_template_field_is_refused_before_anything_is_created(fabric, name):
    """As on main: an item made for an empty seed would keep a worker with no task."""
    schema = v.MCP_DASHBOARD_SCHEMAS["work_dispatch"]
    args = {"title": "t", "acceptance": {}, "agent": "a", "seed": "s", name: ""}
    with pytest.raises(v.ValidationError, match=f"^{name}: "):
        field_engine.validate_tool_args(args, schema)
