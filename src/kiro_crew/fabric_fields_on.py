"""The runtime fabric's arguments, bounds and tools, added to main's tool surface.

Loaded only with the runtime fabric on, by :mod:`kiro_crew.fabric_fields` and the
tool-list seams (``mcp_dashboard_tool_list``, ``mcp_work_tool_list``, the spawn,
control and workflow catalogs). Main's tables and schemas are never changed in
place: :func:`widened` and :func:`listed` return copies with the fabric's part added
in the places it has in the trunk, so a validator and a tool list agree
(``test_runtime_fabric_validators_off``).
"""

from __future__ import annotations

import copy
import dataclasses
import json
import re
from pathlib import Path
from typing import Any

from kiro_crew.platform.tool_paths import _TARGET_PATH_MAX_PATHS
from kiro_crew.validation_parts.field_engine import FieldSpec, ToolSchema, validate_field
from kiro_crew.validation_parts.input_bounds import FABRIC_MAX_BROADCAST_TARGETS

_MCP_SERVERS_FIELD = FieldSpec("mcp_servers", list, max_items=64, item_type=str, item_max_len=128)

#: Each tool's added arguments: ``(the field it follows, the field)``, in order.
_ADDED_FIELDS: dict[str, tuple[tuple[str, FieldSpec], ...]] = {
    # The MCP servers each child carries beside its kind's kept set
    # (``automated_mcp_scope``); the names are checked at the spawn route.
    "spawn_run": (("label", _MCP_SERVERS_FIELD),),
    # Servers the run reported missing (``mcp_grant_record``, fenced by the parent).
    "spawn_continue": (("model", _MCP_SERVERS_FIELD),),
    "spawn_sub_agents": (("cwd", _MCP_SERVERS_FIELD),),
    # The MCP servers every step carries (``automated_mcp_scope.step_execution``).
    "task_run": (("name", _MCP_SERVERS_FIELD),),
    # The worker's MCP servers; each name is checked against its spec at create.
    "session_create": (
        (
            "skills",
            FieldSpec(
                "mcp_servers", list, required=False, item_type=str, item_max_len=128, max_items=64
            ),
        ),
    ),
    # Batch form: the title, acceptance and seed are templates whose ``{{name}}``
    # placeholders each item fills; the gateway starts the sessions
    # (``dashboard/work_dispatch_batch.py``, which bounds each value).
    "work_dispatch": (
        ("backend", FieldSpec("items", list, required=False, item_type=dict, max_items=1000)),
        ("items", FieldSpec("retry_unbound", bool, required=False)),
        (
            "skills",
            FieldSpec(
                "mcp_servers", list, required=False, item_type=str, item_max_len=128, max_items=64
            ),
        ),
    ),
    # ``summary``: counts for the whole board and one page of the rows that need the
    # conductor; ``limit`` and ``after`` page it (``work_board_summary``).
    "work_ledger_read": (
        ("compact", FieldSpec("summary", bool)),
        ("summary", FieldSpec("limit", int, min_val=1, max_val=200)),
        (
            "limit",
            FieldSpec("after", str, max_len=16, pattern=re.compile(r"^\d{1,2}:it_[0-9a-f]{8}$")),
        ),
    ),
    # ``settle``: record each verdict and close each pass, as the caller;
    # ``close_workers``: with it, close each accepted item's worker chat.
    "accept_eval": (
        ("item_id", FieldSpec("settle", bool)),
        ("settle", FieldSpec("close_workers", bool)),
    ),
}
#: The fabric's arguments, by tool name.
FABRIC_FIELDS: dict[str, frozenset[str]] = {
    tool: frozenset(spec.name for _after, spec in added) for tool, added in _ADDED_FIELDS.items()
}
#: Each bound the fabric widens: tool name to (field, ``FieldSpec`` attribute, value).
#: The store and the verb refuse past the bound in force
#: (``work_ledger_records.max_goal_concurrency_cap``, ``input_bounds.max_broadcast_targets``).
_ON_BOUNDS: dict[str, tuple[str, str, int]] = {
    "work_ledger_record": ("concurrency_cap", "max_val", 1_000_000),
    "session_broadcast": ("targets", "max_items", FABRIC_MAX_BROADCAST_TARGETS),
}

#: ``work_grant_mcp``: the same bounds as its route (``handlers/work_grant_mcp.py``),
#: which also refuses an empty ``servers``.
WORK_GRANT_MCP_SCHEMA = ToolSchema(
    tool_name="work_grant_mcp",
    fields=[
        FieldSpec(
            "item_id", str, required=True, max_len=16, pattern=re.compile(r"^it_[0-9a-f]{8}$")
        ),
        FieldSpec("servers", list, required=True, item_type=str, item_max_len=128, max_items=16),
        FieldSpec("reason", str, max_len=200),
    ],
)
#: The fabric's own tools' schemas, by tool name.
FABRIC_SCHEMAS: dict[str, ToolSchema] = {"work_grant_mcp": WORK_GRANT_MCP_SCHEMA}
#: Spec name -> the grants the fabric has shipped on it, beyond main's history
#: (``conductor_agents._SHIPPED_GRANT_HISTORY``): an on start knows them as Crew's.
SHIPPED_GRANTS: dict[str, frozenset[str]] = dict.fromkeys(
    ("kirocrew-conductor", "kirocrew-ledger-conductor"),
    frozenset({"@kirocrew-dashboard/work_grant_mcp"}),
)


_GRANT = "@kirocrew-dashboard/work_grant_mcp"
_GRANT_AFTER = "@kirocrew-dashboard/worker_capabilities"


def granted(refs: tuple[str, ...]) -> tuple[str, ...]:
    """*refs* with ``work_grant_mcp`` after ``worker_capabilities`` when *refs* is the
    goal conductor's or a member's dashboard grant tuple (by identity: the pipeline and
    security conductors' tuples never gain it)."""
    from kiro_crew import agent as spec_grants  # noqa: PLC0415 -- main's facade

    tuples = (spec_grants._CONDUCTOR_DASHBOARD_GRANTS, spec_grants._MEMBER_DASHBOARD_GRANTS)
    if not any(refs is t for t in tuples) or _GRANT in refs:
        return refs
    items = list(refs)
    _insert_after(items, lambda ref: ref, _GRANT_AFTER, _GRANT)
    return tuple(items)


def _crew_schema(name: str) -> Any:
    """Crew's own registered schema of tool *name* (one object per tool), or ``None``."""
    from kiro_crew import validation as v

    for registry in (v.MCP_CORE_SCHEMAS, v.MCP_DASHBOARD_SCHEMAS, v.MCP_WORK_SCHEMAS):
        if name in registry:
            return registry[name]
    return v.SPAWN_CONTINUE_SCHEMA if name == "spawn_continue" else None


def _insert_after(items: list[Any], name_of: Any, after: str, item: Any) -> None:
    """Put *item* after the entry *name_of* names *after*, or last."""
    names = [name_of(x) for x in items]
    items.insert(names.index(after) + 1 if after in names else len(items), item)


def widened(schema: Any) -> Any:
    """*schema* with the fabric's arguments and bounds added: only Crew's own
    registered schemas, so an app tool's schema answers as it does on main."""
    added = _ADDED_FIELDS.get(schema.tool_name, ())
    bound = _ON_BOUNDS.get(schema.tool_name)
    if not (added or bound) or schema is not _crew_schema(schema.tool_name):
        return schema
    fields = [
        dataclasses.replace(f, **{bound[1]: bound[2]}) if bound and f.name == bound[0] else f
        for f in schema.fields
    ]
    for after, spec in added:
        _insert_after(fields, lambda f: f.name, after, spec)
    if schema.tool_name == "work_dispatch":
        return _retry_needs_no_template(schema, fields)
    return dataclasses.replace(schema, fields=fields)


def _retry_needs_no_template(schema: ToolSchema, fields: list[FieldSpec]) -> ToolSchema:
    """``work_dispatch``'s schema with its required fields asked for by every call but
    ``retry_unbound=true``: the gateway kept that batch's templates and reads no other."""
    required = [f for f in fields if f.required]

    def check(cleaned: dict[str, Any]) -> None:
        if cleaned.get("retry_unbound") is not True:
            for spec in required:  # absent, or empty where the field itself refuses that
                validate_field(cleaned.get(spec.name), spec)

    optional = [dataclasses.replace(f, required=False) if f in required else f for f in fields]
    return dataclasses.replace(schema, fields=optional, custom_validator=check)


# --- the tool lists -------------------------------------------------------------

_MCP_SERVERS_PROPERTY = {
    "type": "array",
    "items": {"type": "string", "maxLength": 128},
    "maxItems": 64,
    "description": (
        "Only narrows the new session's MCP servers, to names in [WORKER MCP]; "
        "kirocrew-core and kirocrew-work are always kept (and a conductor's "
        "kirocrew-dashboard). An unknown name, or a harness that cannot narrow, "
        "refuses. Omitted: a `kirocrew-worker` or a Bot's own worker gets only the "
        "always-kept servers (every server on a harness that cannot narrow), a "
        "narrowed caller passes its narrowing on, other agents keep theirs."
    ),
}
_CHILD_MCP_SERVERS_PROPERTY = {
    "type": "array",
    "items": {"type": "string", "maxLength": 128},
    "maxItems": 64,
    "description": (
        "Name them on this first call. Omitted, on kas a default-agent child gets only "
        "kirocrew-core (a worker's also kirocrew-work) unless a person typed this turn "
        "in their own dashboard chat or it is a Bot's run; any other child keeps its "
        "agent's servers. Never more than this session has."
    ),
}

#: Each tool's added properties: ``(the property it follows, name, schema)``.
_ADDED_PROPERTIES: dict[str, tuple[tuple[str, str, dict[str, Any]], ...]] = {
    "session_create": (("skills", "mcp_servers", _MCP_SERVERS_PROPERTY),),
    "work_dispatch": (
        (
            "reasoning_effort",
            "items",
            {
                "type": "array",
                "maxItems": 1000,
                "items": {"type": "object"},
                "description": (
                    "Batch: one {{name}} values object per item. A call names under "
                    f"{_TARGET_PATH_MAX_PATHS} paths in all (path, file_path, filePath, "
                    "targetFile keys, acceptance too): split a larger batch into calls."
                ),
            },
        ),
        (
            "items",
            "retry_unbound",
            {
                "type": "boolean",
                "description": (
                    "Call again with the same templates: restarts the open batch "
                    "items that have no worker and no start queued."
                ),
            },
        ),
        (
            "skills",
            "mcp_servers",
            {
                **_MCP_SERVERS_PROPERTY,
                "description": ("As session_create takes it. A batch item it refuses stays open."),
            },
        ),
    ),
    "work_ledger_read": (
        (
            "compact",
            "summary",
            {
                "type": "boolean",
                "description": (
                    "Counts for the whole board and one page of the open items "
                    "that need you. The patrol read for a board of any size."
                ),
            },
        ),
        (
            "summary",
            "limit",
            {
                "type": "integer",
                "minimum": 1,
                "maximum": 200,
                "description": "With summary=true: rows per page (default 50).",
            },
        ),
        (
            "limit",
            "after",
            {
                "type": "string",
                "description": "With summary=true: the next_after of the page before.",
            },
        ),
    ),
    "accept_eval": (
        (
            "item_id",
            "settle",
            {
                "type": "boolean",
                "description": (
                    "Ledger only: record each verdict, close each pass accepted and "
                    "count a fail in fails."
                ),
            },
        ),
        (
            "settle",
            "close_workers",
            {
                "type": "boolean",
                "description": (
                    "With settle: also close each accepted item's worker chat. Off "
                    "for a worker you will bind to its next step."
                ),
            },
        ),
    ),
    "spawn_run": (("silent", "mcp_servers", _CHILD_MCP_SERVERS_PROPERTY),),
    "spawn_sub_agents": (("silent", "mcp_servers", _CHILD_MCP_SERVERS_PROPERTY),),
    "spawn_continue": (
        (
            "model",
            "mcp_servers",
            {
                "type": "array",
                "items": {"type": "string", "maxLength": 128},
                "maxItems": 64,
                "description": (
                    "MCP servers to add to this run, by name, when it reported "
                    "one missing. Never more than this session has; they last "
                    "for the conversation."
                ),
            },
        ),
    ),
    "task_run": (
        (
            "name",
            "mcp_servers",
            {
                "type": "array",
                "items": {"type": "string", "maxLength": 128},
                "maxItems": 64,
                "description": (
                    "MCP servers every step carries, by name (kirocrew-core "
                    "included). Name them here, at the start."
                ),
            },
        ),
    ),
}
#: The sentence each tool's description gains.
_ADDED_SENTENCES: dict[str, str] = {
    "spawn_run": " Name the MCP servers the tasks call in mcp_servers.",
    "spawn_continue": (
        " It is also the way to add an MCP server a run reported missing: "
        "name it in mcp_servers and the run continues with it."
    ),
    "spawn_sub_agents": " Name the MCP servers the sub-agents call in mcp_servers.",
    "task_run": (
        ". Name the MCP servers the steps call in mcp_servers: on kas a "
        "default-agent step carries no MCP server it was not named, unless it is a "
        "Bot's run or a cron turn starts it."
    ),
    "workflow_run": (
        " In a script, pass mcp_servers=[...] to each ctx.agent() call that "
        "needs an MCP server: on kas a default-agent step carries no MCP "
        "server it was not named, unless it is a Bot's run."
    ),
}
#: The tools whose descriptions are the trunk's (``fabric_texts``, ``desc:<tool>[.<arg>]``).
_TRUNK_TEXT_TOOLS = frozenset({"work_dispatch", "work_ledger_read", "accept_eval"})

#: ``work_grant_mcp``'s ``name``, ``description`` and ``schema``, as ``Tool`` takes them;
#: the dashboard server lists it before ``session_run_queued``.
WORK_GRANT_MCP_ROW: dict[str, Any] = {
    "name": "work_grant_mcp",
    "description": "Add MCP servers to the worker an open item on your ledger is bound to, "
    "when that worker asked for them (a work_report question carrying "
    "mcp_request). Each name must be one [WORKER MCP] lists. It lands at the "
    "worker's turn boundary; the worker keeps its conversation and its item and "
    "is told. Closing the item takes the grant back.",
    "schema": {
        "type": "object",
        "properties": {
            "item_id": {"type": "string", "description": "The worker's open item."},
            "servers": {
                "type": "array",
                "items": {"type": "string", "maxLength": 128},
                "minItems": 1,
                "maxItems": 16,
                "description": "Server names to add, exactly as [WORKER MCP] lists them.",
            },
            "reason": {
                "type": "string",
                "maxLength": 200,
                "description": "Why, kept in the audit record; the worker does not see it.",
            },
        },
        "required": ["item_id", "servers"],
    },
}


#: Titles of the fabric's own tools, beside ``data/mcp_tool_titles.json`` (main's); the
#: dashboard's chat row reads the same file (``website/src/utils/toolCallTitle.ts``).
TOOL_TITLES: dict[str, dict[str, str]] = json.loads(
    (Path(__file__).resolve().parent / "data" / "mcp_tool_titles_fabric.json").read_text(
        encoding="utf-8"
    )
)


def tool_title(server: str, tool: str) -> str:
    """``mcp_tool_titles.declared_tool_title`` with the fabric's own tools titled too."""
    from kiro_crew.mcp_tool_titles import _table

    return _table().get(server, {}).get(tool, "") or TOOL_TITLES.get(server, {}).get(tool, "")


def _with_properties(props: dict[str, Any], added: Any) -> dict[str, Any]:
    """*props* with each ``(after, name, schema)`` of *added* in its place."""
    items = list(props.items())
    for after, name, schema in added:
        _insert_after(items, lambda kv: kv[0], after, (name, copy.deepcopy(schema)))
    return dict(items)


def listed(tools: list[dict[str, Any]], *, server: str = "") -> list[dict[str, Any]]:
    """*tools* (one server's ``tools/list``) with the fabric's part added.

    *server* ``kirocrew-dashboard`` also lists ``work_grant_mcp``, unless *tools*
    already holds it.
    """
    from kiro_crew import fabric_texts

    # A list built from the server's table already carries the tool's own row.
    grant_row = server == "kirocrew-dashboard" and all(t["name"] != "work_grant_mcp" for t in tools)
    out = []
    for tool in map(copy.deepcopy, tools):
        name = tool["name"]
        schema = tool.get("inputSchema")
        props = schema.get("properties") if isinstance(schema, dict) else None
        if name in _ADDED_PROPERTIES and isinstance(schema, dict) and isinstance(props, dict):
            schema["properties"] = props = _with_properties(props, _ADDED_PROPERTIES[name])
        if name in _ADDED_SENTENCES:
            # The roster stays last: a harness that cuts a long description cuts names only.
            rules, roster, names = tool["description"].partition(" Valid names right now:")
            tool["description"] = rules + _ADDED_SENTENCES[name] + roster + names
        if name in _TRUNK_TEXT_TOOLS:
            tool["description"] = fabric_texts.text(f"desc:{name}", tool["description"])
            for arg, prop in (props or {}).items():
                if name != "work_dispatch" and "description" in prop:
                    prop["description"] = fabric_texts.text(
                        f"desc:{name}.{arg}", prop["description"]
                    )
        if name == "work_ledger_record" and isinstance(props, dict) and "concurrency_cap" in props:
            cap = props["concurrency_cap"]
            cap["maximum"] = 1_000_000
            cap["description"] = cap["description"].replace(
                "default 32, the store's own bound.", "default none where chats share; else 32.", 1
            )
        if name == "session_run_queued" and grant_row:
            from kiro_crew.mcp_tool_titles import with_titles

            row = copy.deepcopy(WORK_GRANT_MCP_ROW)
            row["inputSchema"] = row.pop("schema")
            out.extend(with_titles(server, [row]))
        out.append(tool)
    return out
