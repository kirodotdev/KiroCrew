"""Every advertised tool schema stays inside what each provider accepts.

Every provider a harness can reach reads the same tool lists, so a schema one of
them refuses silences every session on that provider that mounts the server: the
harness turns the 400 into an empty reply. Two walks cover every stdio server
:data:`kiro_crew.mcp_entry.SLIM_SERVERS` starts, nested properties included, plus
the two lists a setting gates (``mcp-computer`` advertises nothing while the feature
is off; ``mcp-work`` has a remote-dispatch variant).

* **maxLength.** The OpenAI Responses API rejects a request whose tool list has any
  string ``maxLength`` over 1,000,000 (``'maxLength' must not exceed 1000000``).
* **The portable subset.** OpenAI refuses function parameters whose top level is not
  a plain object schema. Gemini and Vertex read one ``type`` name per schema. A
  keyword outside the set the servers use today is refused until someone checks each
  provider takes it. And every argument carries a description, because it is the
  only thing the model reads about it.

A type list and an undescribed argument predate the walk on some servers. Each one
is recorded on its own line, and the scan must match the record exactly: a new gap
fails, and a closed one fails until its line is deleted. The computer tools have
neither.
"""

from __future__ import annotations

import importlib
from collections import Counter
from typing import Any, Callable, Iterator

import pytest

from kiro_crew import (
    mcp_computer,
    mcp_entry,
    mcp_mate_tool_list,
    mcp_shared_listing,
    mcp_work,
    member_goals,
)

#: The OpenAI Responses API's ceiling, spelled here so the walk holds whatever the
#: shipped constant says.
PROVIDER_MAX_LENGTH = 1_000_000


def _max_lengths(schema: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    """Every ``maxLength`` in *schema*, with the JSON path it sits at."""
    if isinstance(schema, dict):
        for key, value in schema.items():
            here = f"{path}.{key}" if path else key
            if key == "maxLength":
                yield here, value
            else:
                yield from _max_lengths(value, here)
    elif isinstance(schema, list):
        for index, value in enumerate(schema):
            yield from _max_lengths(value, f"{path}[{index}]")


def _over_the_limit(tools: list[dict[str, Any]]) -> list[tuple[str, str, Any]]:
    return [
        (tool["name"], path, value)
        for tool in tools
        for path, value in _max_lengths(tool.get("inputSchema", {}))
        if type(value) is not int or value > PROVIDER_MAX_LENGTH
    ]


def _advertised_tools(command: str) -> list[dict[str, Any]]:
    module_name, _ = mcp_entry.SLIM_SERVERS[command]
    return importlib.import_module(module_name)._list_tools()


@pytest.mark.parametrize("command", sorted(mcp_entry.SLIM_SERVERS))
def test_no_advertised_max_length_exceeds_the_provider_limit(command: str) -> None:
    assert _over_the_limit(_advertised_tools(command)) == []


def test_the_gated_lists_hold_too() -> None:
    assert _over_the_limit(mcp_computer._tool_definitions()) == []
    for remote_dispatch in (False, True):
        assert _over_the_limit(mcp_work._tool_definitions(remote_dispatch)) == []


def test_save_goal_report_advertises_the_clamped_html_cap() -> None:
    """The hint is clamped; the server's real byte cap is untouched."""
    tool = next(t for t in mcp_mate_tool_list._list_tools() if t["name"] == "save_goal_report")
    html = tool["inputSchema"]["properties"]["html"]
    cap = mcp_shared_listing.ADVERTISED_MAX_LENGTH_CAP
    assert html["maxLength"] == min(member_goals.REPORT_HTML_MAX_BYTES, cap)


def test_the_walk_sees_a_nested_or_mistyped_max_length() -> None:
    schema = {
        "type": "object",
        "properties": {
            "a": {"type": "string", "maxLength": 5},
            "b": {"type": "array", "items": {"type": "string", "maxLength": 7}},
            "c": {"type": "object", "properties": {"d": {"type": "string", "maxLength": 9}}},
            "e": {"anyOf": [{"type": "string", "maxLength": 11}, {"type": "null"}]},
        },
    }
    assert sorted(value for _path, value in _max_lengths(schema)) == [5, 7, 9, 11]
    tool = {"name": "t", "inputSchema": {"properties": {"f": {"maxLength": 3e6}}}}
    assert _over_the_limit([tool]) == [("t", "properties.f.maxLength", 3e6)]


# ── The portable subset ──

#: Every keyword an advertised schema may use, anywhere in it: the set the servers
#: use today. ``$ref``, ``oneOf``, ``allOf``, ``not``, ``const`` and ``format`` are
#: among those left out.
PORTABLE_KEYWORDS = frozenset(
    {
        "type",
        "description",
        "properties",
        "required",
        "items",
        "enum",
        "default",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "pattern",
        "additionalProperties",
        "anyOf",
    }
)

#: What OpenAI refuses at the top of a function's parameters.
TOP_LEVEL_REFUSED = ("anyOf", "oneOf", "allOf", "enum", "not")

_TYPE_NAMES = frozenset({"array", "boolean", "integer", "number", "object", "string"})

#: The refusal every server holds with no exception.
REFUSED = "refused"
#: The two gaps some servers had before the walk, each recorded site by site.
TYPE_LIST = "type list"
UNDESCRIBED = "undescribed"
OLDER_GAPS = (TYPE_LIST, UNDESCRIBED)

#: How a line of :data:`KNOWN_GAPS` joins its four fields.
_SEP = " | "

#: Every older gap still open, one line per site: ``server | kind | tool | argument
#: path``. The scan must match these lines exactly, so a new gap fails and a closed
#: one fails until its line is deleted. Delete a line when you close its gap; never
#: add one. A server with no line has none.
KNOWN_GAPS: tuple[str, ...] = (
    "mcp-core | type list | monitor_start | judge.type",
    "mcp-core | type list | monitor_update | judge.type",
    "mcp-core | type list | spawn_run | tasks[].type",
    "mcp-core | undescribed | learn_add | trigger.arg",
    "mcp-core | undescribed | learn_add | trigger.command",
    "mcp-core | undescribed | learn_add | trigger.match",
    "mcp-core | undescribed | learn_add | trigger.tool",
    "mcp-core | undescribed | learn_add | trigger.value",
    "mcp-core | undescribed | learn_update | applies",
    "mcp-core | undescribed | learn_update | current",
    "mcp-core | undescribed | mcp_server_wait | server",
    "mcp-core | undescribed | memory_recall | as_of",
    "mcp-core | undescribed | memory_recall | id",
    "mcp-core | undescribed | memory_recall | kind",
    "mcp-core | undescribed | memory_recall | mode",
    "mcp-core | undescribed | memory_recall | query",
    "mcp-core | undescribed | memory_recall | since",
    "mcp-core | undescribed | memory_recall | until",
    "mcp-core | undescribed | monitor_stop | reason",
    "mcp-core | undescribed | monitor_update | max_provider_errors",
    "mcp-core | undescribed | monitor_update | max_tokens",
    "mcp-core | undescribed | monitor_update | objective",
    "mcp-core | undescribed | monitor_watch | interval_secs",
    "mcp-core | undescribed | monitor_watch | kind",
    "mcp-core | undescribed | monitor_watch | max_provider_errors",
    "mcp-core | undescribed | monitor_watch | max_runtime_secs",
    "mcp-core | undescribed | monitor_watch | max_tokens",
    "mcp-core | undescribed | monitor_watch | objective",
    "mcp-core | undescribed | pinned_memory | op",
    "mcp-core | undescribed | request_server | reason",
    "mcp-core | undescribed | resource_unsubscribe | subscription_id",
    "mcp-core | undescribed | send_notification | actions[].id",
    "mcp-core | undescribed | send_notification | actions[].label",
    "mcp-core | undescribed | send_notification | actions[].url",
    "mcp-core | undescribed | spawn_run | tasks[].backend",
    "mcp-core | undescribed | spawn_run | tasks[].label",
    "mcp-core | undescribed | spawn_run | tasks[].light",
    "mcp-core | undescribed | spawn_run | tasks[].model",
    "mcp-core | undescribed | spawn_run | tasks[].reasoning_effort",
    "mcp-core | undescribed | workflow_cancel | run_id",
    "mcp-core | undescribed | workflow_library_list | search",
    "mcp-core | undescribed | workflow_result | run_id",
    "mcp-core | undescribed | workflow_status | run_id",
    "mcp-guide | undescribed | diagnose_settings | topic",
    "mcp-guide | undescribed | find_setting | query",
    "mcp-guide | undescribed | find_ui | lang",
    "mcp-guide | undescribed | find_ui | query",
    "mcp-guide | undescribed | get_change_status | change_id",
    "mcp-guide | undescribed | get_member_capabilities | member",
    "mcp-guide | undescribed | guide_cancel | guide_id",
    "mcp-guide | undescribed | guide_start | actions",
    "mcp-guide | undescribed | guide_status | guide_id",
    "mcp-guide | undescribed | propose_change | reason",
    "mcp-guide | undescribed | search_docs | offset",
    "mcp-guide | undescribed | search_docs | page",
    "mcp-guide | undescribed | search_docs | query",
    "mcp-mate | undescribed | find_capabilities | query",
    "mcp-mate | undescribed | key_result_progress | current",
    "mcp-mate | undescribed | key_result_progress | id",
    "mcp-mate | undescribed | memory_list | kind",
    "mcp-mate | undescribed | memory_list | limit",
    "mcp-mate | undescribed | memory_list | offset",
    "mcp-mate | undescribed | memory_list | query",
    "mcp-mate | undescribed | memory_list | sort",
    "mcp-mate | undescribed | offer_dashboard_page | reason",
    "mcp-mate | undescribed | propose_memory_changes | changes",
    "mcp-mate | undescribed | propose_memory_changes | changes[].action",
    "mcp-mate | undescribed | propose_memory_changes | changes[].id",
    "mcp-mate | undescribed | propose_memory_changes | changes[].kind",
    "mcp-mate | undescribed | propose_memory_changes | changes[].reason",
    "mcp-mate | undescribed | propose_memory_changes | changes[].text",
    "mcp-mate | undescribed | propose_memory_changes | changes[].value",
    "mcp-mate | undescribed | propose_memory_changes | reason",
    "mcp-mate | undescribed | request_capabilities | draft",
    "mcp-mate | undescribed | request_capabilities | reason",
    "mcp-mate | undescribed | save_goal_report | html",
    "mcp-mate | undescribed | save_goal_report | kind",
    "mcp-mate | undescribed | save_goal_report | markdown",
    "mcp-mate | undescribed | save_goal_report | title",
    "mcp-mate | undescribed | save_notes | text",
    "mcp-mate | undescribed | set_approval_mode | approval_mode",
    "mcp-mate | undescribed | set_approval_mode | reason",
    "mcp-mate | undescribed | set_check_ins | daily",
    "mcp-mate | undescribed | set_check_ins | heartbeat",
    "mcp-mate | undescribed | set_check_ins | interval",
    "mcp-mate | undescribed | set_check_ins | month_day",
    "mcp-mate | undescribed | set_check_ins | monthly",
    "mcp-mate | undescribed | set_check_ins | reason",
    "mcp-mate | undescribed | set_check_ins | time",
    "mcp-mate | undescribed | set_check_ins | weekday",
    "mcp-mate | undescribed | set_check_ins | weekly",
    "mcp-mate | undescribed | set_goal | goal_id",
    "mcp-mate | undescribed | set_goal | long_term",
    "mcp-mate | undescribed | set_goal | reason",
    "mcp-mate | undescribed | set_key_results | items",
    "mcp-mate | undescribed | set_key_results | items[].goal_ids",
    "mcp-mate | undescribed | set_key_results | items[].target",
    "mcp-mate | undescribed | set_key_results | items[].text",
    "mcp-mate | undescribed | set_key_results | reason",
    "mcp-mate | undescribed | set_model | model",
    "mcp-mate | undescribed | set_model | reason",
    "mcp-mate | undescribed | set_model | reasoning_effort",
    "mcp-mate | undescribed | update_self | avatar",
    "mcp-mate | undescribed | update_self | avatar.traits",
    "mcp-mate | undescribed | update_self | avatar.traits.accessory",
    "mcp-mate | undescribed | update_self | avatar.traits.blush",
    "mcp-mate | undescribed | update_self | avatar.traits.brows",
    "mcp-mate | undescribed | update_self | avatar.traits.eyes",
    "mcp-mate | undescribed | update_self | avatar.traits.flip",
    "mcp-mate | undescribed | update_self | avatar.traits.mouth",
    "mcp-mate | undescribed | update_self | avatar.traits.prop",
    "mcp-mate | undescribed | update_self | avatar.traits.tile",
    "mcp-mate | undescribed | update_self | description",
    "mcp-mate | undescribed | update_self | display_name",
    "mcp-work | undescribed | work_ask_record | options",
    "mcp-work | undescribed | work_ask_record | options[].label",
    "mcp-work | undescribed | work_ask_record | options[].outcome",
    "mcp-work | undescribed | work_ask_record | pick",
    "mcp-work | undescribed | work_ask_record | pick_why",
    "mcp-work | undescribed | work_ask_record | what",
    "mcp-work | undescribed | work_ask_record | why",
    "mcp-work | undescribed | work_ledger_record | reason",
)

#: The lists a setting gates, read whatever the setting says.
_GATED: dict[str, Callable[[], list[dict[str, Any]]]] = {
    "mcp-computer": lambda: mcp_computer._tool_definitions(),
    "mcp-work": lambda: mcp_work._tool_definitions(False) + mcp_work._tool_definitions(True),
}


def _at(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def _schema_gaps(node: Any, path: str) -> Iterator[tuple[str, str]]:
    """``(kind, path)`` for each place under *node* that leaves the portable subset."""
    if not isinstance(node, dict):
        yield REFUSED, f"{path or 'the schema'} is not a schema object"
        return
    for key in node:
        if key not in PORTABLE_KEYWORDS:
            yield REFUSED, _at(path, key)
    if "type" in node:
        kind = node["type"]
        if isinstance(kind, list):
            yield TYPE_LIST, _at(path, "type")
        elif kind not in _TYPE_NAMES:
            yield REFUSED, f"{_at(path, 'type')} is {kind!r}"
    properties = node.get("properties") or {}
    for name, sub in properties.items():
        here = _at(path, name)
        described = isinstance(sub, dict) and str(sub.get("description") or "").strip()
        if not described:
            yield UNDESCRIBED, here
        yield from _schema_gaps(sub, here)
    # A branch that only lists ``required`` names its parent's properties.
    if "properties" in node or node.get("type") == "object":
        for name in node.get("required") or ():
            if name not in properties:
                yield REFUSED, f"{_at(path, 'required')} names {name!r}, which is not declared"
    if "items" in node:
        yield from _schema_gaps(node["items"], f"{path}[]")
    if isinstance(node.get("additionalProperties"), dict):
        yield from _schema_gaps(node["additionalProperties"], f"{path}{{}}")
    for index, sub in enumerate(node.get("anyOf") or ()):
        yield from _schema_gaps(sub, _at(path, f"anyOf[{index}]"))


def _tool_gaps(tool: dict[str, Any]) -> Iterator[tuple[str, str]]:
    schema = tool.get("inputSchema")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        yield REFUSED, "the top level is not an object schema"
    else:
        yield from ((REFUSED, f"a top-level {key}") for key in TOP_LEVEL_REFUSED if key in schema)
    yield from _schema_gaps(schema, "")


def _server_gaps(command: str) -> set[tuple[str, str, str]]:
    """``(kind, tool, path)`` for every gap in what *command* can advertise."""
    tools = _advertised_tools(command) + _GATED.get(command, lambda: [])()
    return {(kind, tool["name"], path) for tool in tools for kind, path in _tool_gaps(tool)}


@pytest.mark.parametrize("command", sorted(mcp_entry.SLIM_SERVERS))
def test_every_advertised_schema_stays_in_the_portable_subset(command: str) -> None:
    refused = sorted((tool, path) for kind, tool, path in _server_gaps(command) if kind == REFUSED)
    assert refused == []


def _older_gap_lines(command: str, gaps: set[tuple[str, str, str]]) -> set[str]:
    """The :data:`KNOWN_GAPS` line each older gap in *gaps* would have."""
    return {
        _SEP.join((command, kind, tool, path)) for kind, tool, path in gaps if kind in OLDER_GAPS
    }


def _record_drift(command: str, found: set[str], record: tuple[str, ...]) -> str:
    """What *found* and *command*'s lines in *record* disagree on, or ``""``."""
    recorded = {line for line in record if line.split(_SEP, 1)[0] == command}
    new, closed = sorted(found - recorded), sorted(recorded - found)
    parts = []
    if new:
        parts.append(
            f"{command} has {len(new)} {TYPE_LIST} or {UNDESCRIBED} argument(s) KNOWN_GAPS "
            "does not list. Give an undescribed argument a description and a type list one "
            "type name (or an anyOf), rather than adding a line:\n"
            + "\n".join(f"  {line}" for line in new)
        )
    if closed:
        parts.append(
            f"{len(closed)} KNOWN_GAPS line(s) for {command} name a gap that is closed. "
            "Delete each of these lines from KNOWN_GAPS:\n"
            + "\n".join(f'    "{line}",' for line in closed)
        )
    return "\n".join(parts)


@pytest.mark.parametrize("command", sorted(mcp_entry.SLIM_SERVERS))
def test_the_older_gaps_are_exactly_the_recorded_ones(command: str) -> None:
    drift = _record_drift(command, _older_gap_lines(command, _server_gaps(command)), KNOWN_GAPS)
    assert drift == "", drift


def test_each_recorded_line_names_a_server_a_kind_and_one_site() -> None:
    """A line no scan can match would never be compared, so it would hold a gap open."""
    for line in KNOWN_GAPS:
        fields = line.split(_SEP)
        assert len(fields) == 4 and all(fields), line
        assert fields[0] in mcp_entry.SLIM_SERVERS and fields[1] in OLDER_GAPS, line
    repeated = sorted(line for line, seen in Counter(KNOWN_GAPS).items() if seen > 1)
    assert repeated == [], f"delete the repeated line(s) from KNOWN_GAPS: {repeated}"


def test_two_closed_gaps_leave_no_room_for_a_new_one() -> None:
    """Two changes each close a gap and delete its line, then a third adds one: refused.

    Each change edits its own line, so the merged record keeps no allowance for the
    third one to take.
    """
    first, second, kept = (_SEP.join(("mcp-core", UNDESCRIBED, "t", a)) for a in "abc")
    other = _SEP.join(("mcp-mate", UNDESCRIBED, "t", "a"))
    record = (first, second, kept, other)
    merged = (kept, other)
    assert _record_drift("mcp-core", {kept}, merged) == ""
    added = _SEP.join(("mcp-core", UNDESCRIBED, "t", "d"))
    drift = _record_drift("mcp-core", {kept, added}, merged)
    assert drift.endswith(f"\n  {added}") and "Delete" not in drift, drift
    # A change that closes a gap but keeps its line is refused on its own run.
    drift = _record_drift("mcp-core", {second, kept}, record)
    assert drift.endswith(f'\n    "{first}",') and "rather than" not in drift, drift


def test_the_computer_tools_have_no_gap_at_all() -> None:
    """The frozen contract is held to every rule, the older gaps included."""
    assert _server_gaps("mcp-computer") == set()
    assert not [line for line in KNOWN_GAPS if line.startswith(f"mcp-computer{_SEP}")]


def test_the_portable_walk_sees_each_gap() -> None:
    clean = {
        "name": "t",
        "inputSchema": {
            "type": "object",
            "properties": {
                "a": {"type": "string", "description": "a"},
                "b": {
                    "anyOf": [{"type": "string"}, {"type": "integer"}],
                    "description": "b",
                },
                "e": {
                    "type": "object",
                    "description": "e",
                    "properties": {"f": {"type": "string", "description": "f"}},
                    "anyOf": [{"required": ["f"]}],
                },
            },
            "required": ["a"],
        },
    }
    assert list(_tool_gaps(clean)) == []
    planted = {
        "name": "t",
        "inputSchema": {
            "type": "object",
            "anyOf": [{"type": "object"}],
            "properties": {
                "a": {"type": "string"},
                "b": {"type": ["string", "null"], "description": "b"},
                "c": {
                    "type": "array",
                    "description": "c",
                    "items": {
                        "type": "object",
                        "properties": {
                            "d": {"type": "string", "format": "uri", "description": "d"}
                        },
                        "additionalProperties": {"type": "any"},
                    },
                },
            },
            "required": ["a", "z"],
        },
    }
    assert sorted(_tool_gaps(planted)) == [
        (REFUSED, "a top-level anyOf"),
        (REFUSED, "c[].d.format"),
        (REFUSED, "c[]{}.type is 'any'"),
        (REFUSED, "required names 'z', which is not declared"),
        (TYPE_LIST, "b.type"),
        (UNDESCRIBED, "a"),
    ]
    assert list(_tool_gaps({"name": "t", "inputSchema": {"type": "array"}}))[0] == (
        REFUSED,
        "the top level is not an object schema",
    )
