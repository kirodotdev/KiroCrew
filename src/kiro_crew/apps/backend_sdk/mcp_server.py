"""An app's own stdio MCP server: the loop, argument checks and a per-call audit (level 28).

An app that serves tools to its own agents runs a stdio MCP server, which kiro-cli starts
from the app's manifest. :func:`serve_mcp_tools` is that server: the gateway's own stdio
loop (``mcp_shared.run_mcp_stdio_loop``), each call's arguments coerced and checked
against the ``inputSchema`` the server lists (``validation.coerce_mcp_tool_args_json_schema``
and ``validation.validate_mcp_tool_arguments``), and one security event log row per call
written through the gateway's own ``mcp_shared.call_tool_with_logging``, attributed to
``app:<name>``. Every piece is looked up at call time, so a check tightened later reaches
the app with the wheel.

It adds no reach: the tools are the app's own handlers, run in the app's own process, and
the server answers only the tools it lists. Whether the gateway's managed tool policy
applies is decided by where the app's handler lives, exactly as when the app hands the
loop its own handler: an installed app's handler is outside the gateway's package, so its
calls are gated where the session is (the agent's ``tools``, ``allowedTools`` and
``disabledTools``), not by a policy read that names only the gateway's own tools.

It holds no per-caller state. What the server keeps is fixed when it starts and is the
same for every caller: its name, the app's name and the tools it lists.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from kiro_crew.apps.backend_sdk import _platform

__all__ = ["serve_mcp_tools"]


def _served_app_name(app_name: str) -> str:
    """*app_name*, checked against the app-name grammar."""
    from kiro_crew.apps.execution import APP_NAME_RE

    name = app_name.strip() if isinstance(app_name, str) else ""
    if not APP_NAME_RE.fullmatch(name):
        raise LookupError(f"app_name must be the app's own name, not {app_name!r}")
    return name


def _listed_tools(tools: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """A private JSON copy of *tools*, each a named tool listed once."""
    if isinstance(tools, (str, bytes)) or not isinstance(tools, Sequence):
        raise TypeError("tools must be a list of tool definitions")
    try:
        listed = json.loads(json.dumps(list(tools)))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"tools must be JSON: {exc}") from exc
    seen: set[str] = set()
    for tool in listed:
        name = tool.get("name") if isinstance(tool, dict) else None
        if not isinstance(name, str) or not name:
            raise ValueError("every tool needs a non-empty string name")
        if name in seen:
            raise ValueError(f"tool {name!r} is listed twice")
        seen.add(name)
    return listed


def serve_mcp_tools(
    server_name: str,
    version: str,
    tools: Sequence[Mapping[str, Any]],
    call_tool: Callable[[str, dict[str, Any]], str],
    *,
    app_name: str,
) -> None:
    """Serve *tools* over stdio until the client closes the stream.

    *tools* is the ``tools/list`` answer, each a ``name`` with its ``description`` and
    ``inputSchema``. It is copied once, and the copy is both what the server lists and
    what each call is checked against, so the schema enforced is the schema published.
    *call_tool* runs one call as ``call_tool(name, arguments)`` and returns its text; an
    answer that starts with ``Error:`` is audited as failed.

    Before *call_tool* runs, the call is refused with an ``Error:`` answer when it names
    a tool the server does not list, or when its arguments fail the tool's
    ``inputSchema`` under the gateway's fail-closed subset (a tool with no schema
    accepts only empty arguments, and an unknown key is refused unless the schema
    allows it). A string-typed argument a client re-typed as a number is turned back
    into its string first. An exception from *call_tool*, or an answer that is not
    text, becomes an ``Error:`` answer naming the tool.

    Every call, refused or run, writes one row to the gateway's security event log with
    caller ``app:<name>``, the tool's name, the outcome and the shape of its arguments
    with each string value withheld. *app_name* is the app the rows name, the app's own
    name as its manifest gives it; the server's process carries no name of its own to
    fall back on. Attribution is cooperative, as it is for ``audit_log``: it says which
    app wrote the rows, not proof of it.

    Raises ``LookupError`` when *app_name* is not a valid app name, ``TypeError`` or
    ``ValueError`` for a server name, version, tool list or handler it cannot serve,
    all before anything is read from stdin. Blocks; run it as the process's main loop.
    """
    name = _served_app_name(app_name)
    if not isinstance(server_name, str) or not server_name.strip():
        raise ValueError("server_name must be a non-empty string")
    if not isinstance(version, str):
        raise TypeError("version must be a string")
    if not callable(call_tool):
        raise TypeError("call_tool must be callable")
    listed = _listed_tools(tools)
    schemas = {tool["name"]: tool.get("inputSchema") for tool in listed}

    # The rows are redacted under the platform context, which a process the gateway
    # did not boot resolves here (seam level 21).
    _platform.ensure_context()

    from kiro_crew.mcp_shared import ToolCancelled, call_tool_with_logging, run_mcp_stdio_loop
    from kiro_crew.session_directive import neutralize_markers
    from kiro_crew.validation import (
        ValidationError,
        coerce_mcp_tool_args_json_schema,
        validate_mcp_tool_arguments,
    )

    session_key = f"app:{name}"
    downstream_service = f"{name}:{server_name}"

    def _list_tools() -> list[dict[str, Any]]:
        return [dict(tool) for tool in listed]

    def _validate(tool: str, raw_args: Any) -> dict[str, Any]:
        if tool not in schemas:
            raise ValidationError("name", "not a tool this server lists")
        schema = schemas[tool]
        args = {} if raw_args is None else raw_args
        try:
            args = coerce_mcp_tool_args_json_schema(args, schema)
            validate_mcp_tool_arguments(args, schema)
        except ValidationError as exc:
            raise ValidationError(f"{tool} failed", str(exc)) from exc
        return args

    def _run(tool: str, args: dict[str, Any]) -> str:
        try:
            answer = call_tool(tool, args)
        except ToolCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - one failed call must not end the server
            return f"Error: {neutralize_markers(f'{tool} failed: {exc}')}"
        if not isinstance(answer, str):
            return f"Error: {tool} failed: the tool answered with no text"
        return answer

    def _call(tool: str, raw_args: dict[str, Any]) -> str:
        return call_tool_with_logging(
            tool,
            raw_args,
            _validate,
            _run,
            session_key=session_key,
            downstream_service=downstream_service,
        )

    run_mcp_stdio_loop(server_name, version, _list_tools, _call, tools_owner=call_tool)
