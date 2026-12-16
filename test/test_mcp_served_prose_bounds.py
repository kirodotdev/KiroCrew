"""A free-text tool field that the validator refuses past a length serves that length.

A call is checked against the registered validator schema, which refuses a string
longer than the field's ``max_len``. A model that is not told the bound learns it
only from the refusal, after it has written the whole text. The served ``inputSchema``
carries the bound as ``maxLength`` and the description names it in words, the same two
things every other bounded tool field serves.
"""

from __future__ import annotations

import functools

import pytest

from kiro_crew.artifact_store.rules import MAX_NAME_LEN
from kiro_crew.mcp_tools import build_tool_list
from kiro_crew.validation import (
    MCP_CORE_SCHEMAS,
    ValidationError,
    validate_mcp_tool_arguments,
    validate_tool_args,
)

#: ``(tool, field, the tool's other required arguments)``: each pair is a free-text
#: field with a ``max_len`` and no clamp, so a longer value is refused.
_FIELDS = [
    ("route_crew", "task", {}),
    ("register_hook", "context_summary", {"hook_id": "review:pr-1"}),
    ("send_message", "text", {}),
    ("file_send", "description", {"path": "/tmp/report.txt"}),
    ("artifact_post_comment", "text", {"slug": "report"}),
    ("artifact_reply_comment", "text", {"slug": "report", "parent_id": "c1"}),
    ("workflow_author", "intent", {}),
    ("workflow_run", "intent", {}),
    ("workflow_run", "input", {"workflow": "saved-flow"}),
    ("artifact_save", "description", {"name": "Report", "content": "<p>x</p>"}),
    ("artifact_update", "description", {"slug": "report"}),
    ("artifact_save", "name", {"content": "<p>x</p>"}),
    ("artifact_update", "name", {"slug": "report"}),
]


@functools.cache
def _listing() -> dict[str, dict]:
    return {tool["name"]: tool for tool in build_tool_list()}


def _served_property(tool: str, field: str) -> dict:
    return _listing()[tool]["inputSchema"]["properties"][field]


def _validator_bound(tool: str, field: str) -> int:
    return next(s.max_len for s in MCP_CORE_SCHEMAS[tool].fields if s.name == field)


def _refused(check) -> bool:
    try:
        check()
    except ValidationError:
        return True
    return False


@pytest.mark.parametrize(("tool", "field", "others"), _FIELDS)
def test_the_served_bound_is_the_one_the_validator_refuses_past(tool, field, others) -> None:
    bound = _validator_bound(tool, field)
    served = _served_property(tool, field)
    assert served.get("maxLength") == bound
    assert f"HARD LIMIT: {bound} characters" in served["description"]

    def arguments(extra: int) -> dict:
        return {**others, field: "x" * (bound + extra)}

    schema = MCP_CORE_SCHEMAS[tool]
    input_schema = _listing()[tool]["inputSchema"]
    for check in (
        lambda args: validate_tool_args(args, schema),
        lambda args: validate_mcp_tool_arguments(args, input_schema),
    ):
        assert not _refused(lambda: check(arguments(0)))
        assert _refused(lambda: check(arguments(1)))


@pytest.mark.parametrize("tool", ["artifact_save", "artifact_update"])
def test_the_name_bound_is_the_one_the_artifact_store_refuses_past(tool) -> None:
    assert _validator_bound(tool, "name") == MAX_NAME_LEN
