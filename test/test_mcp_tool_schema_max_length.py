"""No advertised tool schema carries a ``maxLength`` a provider refuses.

The OpenAI Responses API rejects a request whose tool list has any string
``maxLength`` over 1,000,000 (``'maxLength' must not exceed 1000000``), and the
harness turns that 400 into an empty reply, so one oversized hint silences every
session on that provider that mounts the server. The walk below covers every
stdio server :data:`kiro_crew.mcp_entry.SLIM_SERVERS` starts, nested properties
included, plus the two lists a setting gates (``mcp-computer`` advertises nothing
while the feature is off; ``mcp-work`` has a remote-dispatch variant), so the next
oversized value fails here instead of in production.
"""

from __future__ import annotations

import importlib
from typing import Any, Iterator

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
