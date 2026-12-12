"""The gateway's own check of an MCP tool call's arguments (seam level 92).

An app that runs its own stdio loop, instead of :func:`serve_mcp_tools`, still has to
refuse a call whose arguments do not fit the ``inputSchema`` it lists before its handler
runs. :func:`check_mcp_tool_arguments` is that check: the gateway's own fail-closed
subset of JSON Schema (``validation.validate_mcp_tool_arguments``), looked up on the
``kiro_crew.validation`` facade at each call, so a check tightened in a later release
reaches the app with the wheel.

It is the check alone. Unlike ``serve_mcp_tools``, which owns the whole call, it turns
no number a client sent for a string argument back into its string, and it reads
missing ``arguments`` (``None``) as a value that is not an object, not as ``{}``. The
tool name is the caller's to check against the tools it lists. What the check does
keep is the gateway's own behaviour: an integral float in an ``integer``-only slot is
rewritten to ``int`` in place inside ``arguments``.

It adds no reach: it only refuses, and it holds no state. It reads and writes no file,
and the one process it can start is the gateway's own: a ``pattern`` is matched in a
short-lived child of this interpreter that runs a fixed ``re.search`` under a time
bound, in the caller's own confinement, as it is when the gateway checks a call.
"""

from __future__ import annotations

from typing import Any

__all__ = ["check_mcp_tool_arguments"]


def check_mcp_tool_arguments(arguments: Any, input_schema: Any) -> None:
    """Refuse *arguments* that do not fit *input_schema*, as the gateway refuses them.

    Returns ``None`` when the arguments fit, and raises the gateway's ``ValidationError``
    (an ``Exception``) when they do not: a value that is not a JSON object, a tool with
    no usable schema given any argument, a key the schema does not list (unless it
    allows extra ones), a missing required key, a wrong type, an ``enum``, ``pattern``,
    bound or size it breaks, a keyword the subset does not enforce, or nesting or a
    string past the transport caps. Nothing is coerced first.
    """
    from kiro_crew import validation

    validation.validate_mcp_tool_arguments(arguments, input_schema)
