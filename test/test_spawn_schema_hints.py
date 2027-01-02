"""The spawn tools advertise the bounds they enforce, and a refusal says how to fix the call."""

from __future__ import annotations

import functools

import pytest
from subagent_coverage_helpers import _info, _manager

from kiro_crew import edition_locks, validation
from kiro_crew.fabric_fields import narrowed
from kiro_crew.mcp_core_tool_list import _list_tools
from kiro_crew.validation import (
    FILE_SEND_SCHEMA,
    LIST_SESSIONS_SCHEMA,
    SPAWN_CONTINUE_SCHEMA,
    SPAWN_LIST_SCHEMA,
    SPAWN_RUN_SCHEMA,
    SPAWN_STATUS_SCHEMA,
    SPAWN_STEER_SCHEMA,
    SPAWN_SUB_AGENTS_SCHEMA,
    FieldSpec,
    ToolSchema,
    ValidationError,
    validate_tool_args,
)
from kiro_crew.validation_parts import field_engine


@pytest.fixture(autouse=True)
def _close_subagent_managers(close_subagent_managers) -> None:
    pass


def _served() -> dict[str, dict]:
    """Each served tool's ``properties`` in the runtime fabric switch state this call runs in."""
    return _served_in(edition_locks.runtime_fabric_on())


@functools.cache
def _served_in(fabric_on: bool) -> dict[str, dict]:
    """The tool list, built once per run in each switch state (*fabric_on*, the key)."""
    return {s["name"]: s["inputSchema"].get("properties", {}) for s in _list_tools()}


def _served_props(tool: str) -> dict:
    return _served()[tool]


def _is_integer_field(spec: FieldSpec) -> bool:
    kinds = spec.type if isinstance(spec.type, tuple) else (spec.type,)
    return int in kinds and bool not in kinds


def _spawn_schemas() -> list[ToolSchema]:
    """The ``SPAWN_*_SCHEMA`` of every served spawn tool.

    Some spawn handlers validate against their schema directly rather than through
    ``MCP_CORE_SCHEMAS``, so the sweep reads the schemas the validation facade serves.
    """
    served = set(_served())
    found = (getattr(validation, n) for n in dir(validation) if n.startswith("SPAWN_"))
    return [s for s in found if isinstance(s, ToolSchema) and s.tool_name in served]


def _item_properties(prop: dict) -> dict:
    """The object properties a list field's items are served with."""
    items = prop.get("items", {})
    members = [items, *items.get("anyOf", [])]
    return next((m["properties"] for m in members if "properties" in m), {})


def _integer_fields(schema: ToolSchema, props: dict, path: str = ""):
    for spec in schema.fields:
        if _is_integer_field(spec):
            yield f"{path}{spec.name}", spec, props.get(spec.name, {})
        if spec.item_schema is not None:
            nested = _item_properties(props.get(spec.name, {}))
            yield from _integer_fields(spec.item_schema, nested, f"{path}{spec.name}[].")


def _spawn_integer_fields() -> list[tuple[str, FieldSpec, dict]]:
    return [
        (f"{schema.tool_name}.{path}", spec, prop)
        for schema in _spawn_schemas()
        for path, spec, prop in _integer_fields(schema, _served_props(schema.tool_name))
    ]


def test_the_parity_sweep_covers_the_named_fields() -> None:
    found = {name for name, _spec, _prop in _spawn_integer_fields()}
    assert {
        "spawn_run.max_turns",
        "spawn_continue.max_turns",
        "spawn_status.offset",
        "spawn_status.limit",
    } <= found


def test_the_parity_sweep_reaches_nested_item_schemas() -> None:
    tasks = _item_properties(_served_props("spawn_run")["tasks"])
    assert set(tasks) == {f.name for f in validation.SPAWN_RUN_TASK_ITEM_SCHEMA.fields}


@pytest.mark.parametrize(
    ("name", "spec", "prop"),
    [pytest.param(*field, id=field[0]) for field in _spawn_integer_fields()],
)
def test_every_spawn_integer_field_serves_the_bounds_it_is_held_to(name, spec, prop) -> None:
    assert prop.get("type") == "integer", name
    assert (prop.get("minimum"), prop.get("maximum")) == (spec.min_val, spec.max_val)
    # A field with no upper bound says its floor; a bounded one says its range.
    hint = f"{spec.min_val} or more" if spec.max_val is None else f"{spec.min_val}-{spec.max_val}"
    assert hint in prop["description"]


def _served_core_schemas() -> list[ToolSchema]:
    served = set(_served())
    registered = [s for name, s in validation.MCP_CORE_SCHEMAS.items() if name in served]
    by_name = {s.tool_name: s for s in [*registered, *_spawn_schemas()]}
    return [by_name[name] for name in sorted(by_name)]


@pytest.mark.parametrize("schema", _served_core_schemas(), ids=lambda s: s.tool_name)
def test_a_core_tool_lists_exactly_the_fields_it_serves(schema) -> None:
    """An unknown-field refusal names what the tool list serves, no more and no less."""
    advertised = {f.name for f in narrowed(schema).fields if f.advertised}
    assert advertised == set(_served_props(schema.tool_name))


@pytest.mark.parametrize("schema", _served_core_schemas(), ids=lambda s: s.tool_name)
def test_with_the_fabric_on_a_core_tool_still_lists_exactly_the_fields_it_serves(
    schema, runtime_fabric_on
) -> None:
    """The fabric adds its fields to the schema and the list per call, the same ones."""
    test_a_core_tool_lists_exactly_the_fields_it_serves(schema)


@pytest.mark.parametrize(
    ("schema", "args"),
    [
        (SPAWN_RUN_SCHEMA, {"task": "t", "max_turns": -1}),
        (SPAWN_CONTINUE_SCHEMA, {"conversation": "c1", "task": "t", "max_turns": -1}),
        (SPAWN_STATUS_SCHEMA, {"agent_id": "a1", "offset": -1}),
        (SPAWN_STATUS_SCHEMA, {"agent_id": "a1", "limit": 2001}),
    ],
)
def test_the_validator_refuses_a_value_past_the_served_bound(schema, args) -> None:
    with pytest.raises(ValidationError, match="must be"):
        validate_tool_args(args, schema)


@pytest.mark.parametrize(
    ("schema", "args"),
    [
        (SPAWN_RUN_SCHEMA, {"task": "t", "max_turns": 1_000_000}),
        (SPAWN_CONTINUE_SCHEMA, {"conversation": "c1", "task": "t", "max_turns": 1_000_000}),
    ],
)
def test_a_turn_limit_has_no_upper_bound(schema, args) -> None:
    """A turn limit is the caller's own choice, so no value above the floor is refused."""
    assert validate_tool_args(args, schema)["max_turns"] == 1_000_000
    assert "maximum" not in _served_props(schema.tool_name)["max_turns"]


def test_a_status_limit_of_zero_is_accepted_as_served() -> None:
    assert validate_tool_args({"agent_id": "a1", "limit": 0}, SPAWN_STATUS_SCHEMA)["limit"] == 0
    assert _served_props("spawn_status")["limit"]["minimum"] == 0


@pytest.mark.parametrize(
    ("schema", "args", "field", "accepted"),
    [
        (
            SPAWN_STEER_SCHEMA,
            {"agent_id": "a1", "message": "m", "conversation": "c1"},
            "conversation",
            ["agent_id", "message", "mode"],
        ),
        (
            SPAWN_RUN_SCHEMA,
            {"tasks": [{"task": "t", "max_turns": 5}]},
            "tasks[0].max_turns",
            ["task", "model", "reasoning_effort", "backend", "label", "light"],
        ),
        (LIST_SESSIONS_SCHEMA, {"query": "x"}, "query", ["limit", "all_workspaces"]),
        (FILE_SEND_SCHEMA, {"path": "/a", "caption": "c"}, "caption", ["path"]),
    ],
)
def test_an_unknown_field_refusal_names_the_accepted_fields(schema, args, field, accepted) -> None:
    with pytest.raises(ValidationError) as exc:
        validate_tool_args(args, schema)
    assert exc.value.field == field
    assert exc.value.message.startswith("unknown field for tool ")
    listed = exc.value.message.split("accepted fields: ", 1)[1]
    assert set(accepted) <= set(listed.split(", "))


@pytest.mark.parametrize(
    "args", [{"b": "x"}, {"a": None, "b": "x", "c": None}], ids=["left-out", "null"]
)
def test_a_missing_field_refusal_names_the_tool_and_every_missing_field(args) -> None:
    schema = ToolSchema(
        tool_name="t",
        fields=[
            FieldSpec("a", str, required=True),
            FieldSpec("b", str),
            FieldSpec("c", str, required=True),
        ],
    )
    with pytest.raises(ValidationError) as exc:
        validate_tool_args(args, schema)
    assert exc.value.field == "a"
    assert exc.value.message == "required by tool 't'; also missing: c; accepted fields: a, b, c"


def test_every_registered_schema_carries_its_tool_name() -> None:
    registries = {
        name: getattr(validation, name)
        for name in dir(validation)
        if name.startswith("MCP_")
        and name.endswith("_SCHEMAS")
        and isinstance(getattr(validation, name), dict)
    }
    assert registries
    assert registries["MCP_CORE_SCHEMAS"] is validation.MCP_CORE_SCHEMAS
    for registry_name, schemas in registries.items():
        for tool_name, schema in schemas.items():
            assert schema.tool_name == tool_name, f"{registry_name}[{tool_name!r}]"


@pytest.mark.parametrize("tool_name", ["workflow_cancel", "workflow_result"])
def test_a_workflow_run_id_refusal_names_the_called_tool(tool_name) -> None:
    from kiro_crew import mcp_core

    assert mcp_core._call_tool(tool_name, {}) == (
        f"Error: run_id: required by tool '{tool_name}'; accepted fields: run_id"
    )


def test_a_missing_field_in_a_list_item_names_the_item_schema() -> None:
    with pytest.raises(ValidationError) as exc:
        validate_tool_args({"tasks": [{"model": "m"}]}, SPAWN_RUN_SCHEMA)
    assert exc.value.field == "tasks[0].task"
    assert exc.value.message.startswith("required by tool 'spawn_run.tasks[]'; accepted fields: ")


@pytest.mark.parametrize("field", ["include_memory", "include_lessons", "include_project"])
def test_a_call_level_field_inside_a_task_names_where_it_goes(field) -> None:
    with pytest.raises(ValidationError) as exc:
        validate_tool_args({"tasks": [{"task": "t", field: False}]}, SPAWN_RUN_SCHEMA)
    assert exc.value.field == f"tasks[0].{field}"
    assert f"`{field}` is a field of the call" in exc.value.message
    assert "beside `tasks`" in exc.value.message


def test_a_per_task_list_field_is_not_said_to_apply_to_every_task() -> None:
    # ``agents`` names one agent per task, so the hint must not say it applies to all.
    with pytest.raises(ValidationError) as exc:
        validate_tool_args({"tasks": [{"task": "t", "agents": ["a"]}]}, SPAWN_RUN_SCHEMA)
    assert "`agents` is a field of the call" in exc.value.message
    assert "every" not in exc.value.message


def test_an_item_field_the_call_does_not_take_gets_no_call_level_hint() -> None:
    with pytest.raises(ValidationError) as exc:
        validate_tool_args({"tasks": [{"task": "t", "colour": "red"}]}, SPAWN_RUN_SCHEMA)
    assert "field of the call" not in exc.value.message


def test_a_tool_with_no_fields_says_so() -> None:
    with pytest.raises(ValidationError) as exc:
        validate_tool_args({"x": 1}, SPAWN_LIST_SCHEMA)
    assert exc.value.message == "unknown field for tool 'spawn_list'; it accepts no fields"


def test_a_long_field_list_is_cut_at_a_name_and_counts_the_rest() -> None:
    names = [f"field_{i:03d}" for i in range(80)]
    schema = ToolSchema(tool_name="wide", fields=[FieldSpec(n, str) for n in names])
    with pytest.raises(ValidationError) as exc:
        validate_tool_args({"nope": "x"}, schema)
    listed = exc.value.message.split("accepted fields: ", 1)[1]
    head, _, more = listed.rpartition(", and ")
    shown = head.split(", ")
    assert shown == names[: len(shown)]
    assert more == f"{len(names) - len(shown)} more"
    assert len(listed) <= field_engine._ACCEPTED_FIELDS_MAX_CHARS


def test_a_list_that_fits_the_cap_exactly_is_not_cut(monkeypatch) -> None:
    schema = ToolSchema(tool_name="t", fields=[FieldSpec("abc", str), FieldSpec("de", str)])
    monkeypatch.setattr(field_engine, "_ACCEPTED_FIELDS_MAX_CHARS", len("abc, de"))
    with pytest.raises(ValidationError) as exc:
        validate_tool_args({"x": 1}, schema)
    assert exc.value.message.endswith("accepted fields: abc, de")


@pytest.mark.parametrize(
    ("schema", "base"),
    [(SPAWN_RUN_SCHEMA, {}), (SPAWN_SUB_AGENTS_SCHEMA, {"agents": [{"prompt": "p"}]})],
)
def test_an_accepted_but_unserved_field_is_not_listed(schema, base) -> None:
    with pytest.raises(ValidationError) as exc:
        validate_tool_args({**base, "__nope__": 1}, schema)
    assert "solo_reason" not in exc.value.message
    assert "solo_details" not in exc.value.message
    assert validate_tool_args({**base, "solo_reason": "r"}, schema)["solo_reason"] == "r"


def _names_the_continue_call(detail: str, run_id: str) -> bool:
    return f'spawn_continue(conversation="{run_id}"' in detail


@pytest.mark.asyncio
async def test_steer_on_a_finished_run_says_where_the_run_id_goes() -> None:
    mgr = _manager()
    mgr._agents["run7"] = _info("run7", done=True)
    ok, detail = await mgr.steer_run("run7", "fix the path")
    assert ok is False and detail.startswith("not_running:")
    assert _names_the_continue_call(detail, "run7"), detail


@pytest.mark.asyncio
async def test_steer_on_a_run_that_finishes_during_the_startup_wait() -> None:
    """The run is done by the first poll of the startup wait, so one poll answers."""
    mgr = _manager()
    info = _info("run8")
    mgr._agents["run8"] = info

    def _finish_on_first_lookup(_key: object) -> None:
        info.done = True
        return None

    mgr._sessions.get_provider.side_effect = _finish_on_first_lookup
    ok, detail = await mgr.steer_run("run8", "fix the path")
    assert ok is False and detail.startswith("not_running:")
    assert _names_the_continue_call(detail, "run8"), detail


@pytest.mark.asyncio
async def test_follow_up_on_a_finished_run_says_where_the_run_id_goes() -> None:
    mgr = _manager()
    mgr._agents["run9"] = _info("run9", done=True)
    ok, detail = await mgr.follow_up_run("run9", "also check the docs")
    assert ok is False and detail.startswith("not_running:")
    assert _names_the_continue_call(detail, "run9"), detail
