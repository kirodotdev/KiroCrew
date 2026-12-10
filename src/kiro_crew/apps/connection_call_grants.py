"""Connection calls: the Connection tools an app may have the gateway call for it.

An app names them in ``permissions.connectionCalls``, an object from a Connection
slug to the exact MCP tool names it needs::

    "connectionCalls": {"atlassian": ["getJiraIssue", "searchJiraIssuesUsingJql"]}

A slug is one Kiro Crew can hold the sign-in for (``crew_oauth.SUPPORTED_SLUGS``);
a tool name is 1 to :data:`MAX_TOOL_NAME` characters from ``A-Z a-z 0-9 _ - .``
(the set the MCP spec recommends for tool names), compared case-sensitively and never
rewritten. Each ``<slug>/<tool>`` pair is one entry of the :data:`GRANT_FAMILY`
family in the app's approved-grants set. An install never approves one
(``manager_records._OWNER_APPROVED_FAMILIES``): the trust prompt lists them and the
host owner approves them on the app's page. An update that adds one holds it there,
and an update that drops one needs nothing. The family is explicit-only, so a set
stored before this host knew the key approves none.

:func:`app_connection_calls` is the one reader the call path uses
(``apps/connection_calls.py``), read fresh on every call. The decision is exact set
membership of ``f"{slug}/{tool}"``; a tool name cannot hold ``/``, so an entry
splits one way only.

Nothing here names an app.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.apps.owner_approved_grants import (
    app_enabled,
    approved_and_staged,
    declared_entries,
    live_approved,
)

#: The manifest key under ``permissions``, and the grant family that stores it.
GRANT_FAMILY = "connectionCalls"
#: Most Connections one manifest may name.
MAX_CONNECTIONS = 8
#: Most tools one Connection may list.
MAX_TOOLS_PER_CONNECTION = 32
#: Longest tool name.
MAX_TOOL_NAME = 128
#: Most entries one manifest may declare.
MAX_ENTRIES = MAX_CONNECTIONS * MAX_TOOLS_PER_CONNECTION

_TOOL_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-.")
_KEY = f"permissions.{GRANT_FAMILY}"
#: The error of a value that is not an object of tool-name arrays.
SHAPE_ERROR = f"{_KEY} must be an object whose values are arrays of tool names"


def supported_slugs() -> frozenset[str]:
    """The Connection slugs Kiro Crew can hold the sign-in for, so an app may call."""
    # Deferred: ``crew_oauth`` stays off an MCP server's pre-list import budget.
    from kiro_crew.connections.crew_oauth import SUPPORTED_SLUGS  # noqa: PLC0415

    return SUPPORTED_SLUGS


def is_connection_slug(value: Any) -> bool:
    """Whether *value* names a Connection an app may call."""
    return isinstance(value, str) and value in supported_slugs()


def is_tool_name(value: Any) -> bool:
    """Whether *value* can name an MCP tool: 1 to 128 of ``A-Z a-z 0-9 _ - .``."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_TOOL_NAME
        and all(ch in _TOOL_CHARS for ch in value)
    )


def entry(slug: str, tool: str) -> str:
    """The grant entry of one tool of one Connection."""
    return f"{slug}/{tool}"


def declared_calls(value: Any) -> list[str]:
    """The valid ``<slug>/<tool>`` entries of a raw ``permissions.connectionCalls``, in order.

    An unknown slug, a name that is not a tool name and anything past the limits is
    dropped; each entry appears once.
    """
    if not isinstance(value, dict):
        return []
    out: list[str] = []
    for slug, tools in list(value.items())[:MAX_CONNECTIONS]:
        if not is_connection_slug(slug) or not isinstance(tools, list):
            continue
        valid = [t for t in tools if is_tool_name(t)]
        out.extend(entry(slug, t) for t in list(dict.fromkeys(valid))[:MAX_TOOLS_PER_CONNECTION])
    return out


def well_formed(value: Any) -> bool:
    """Whether *value* is an object from strings to arrays of strings."""
    return isinstance(value, dict) and all(
        isinstance(k, str) and isinstance(v, list) and all(isinstance(t, str) for t in v)
        for k, v in value.items()
    )


def connection_call_errors(value: Any) -> list[str]:
    """Validation errors of ``permissions.connectionCalls``; empty when valid or absent."""
    if value is None:
        return []
    if not well_formed(value):
        return [SHAPE_ERROR]
    errors: list[str] = []
    if len(value) > MAX_CONNECTIONS:
        errors.append(f"{_KEY}: {len(value)} Connections exceeds the limit of {MAX_CONNECTIONS}")
    supported = supported_slugs()
    for slug, tools in value.items():
        if slug not in supported:
            errors.append(
                f"{_KEY}: {slug!r} is not a Connection Kiro Crew can call "
                f"(one of {', '.join(sorted(supported))})"
            )
        if len(tools) > MAX_TOOLS_PER_CONNECTION:
            errors.append(
                f"{_KEY}.{slug}: {len(tools)} tools exceeds the limit of "
                f"{MAX_TOOLS_PER_CONNECTION}"
            )
        for tool in tools:
            if not is_tool_name(tool):
                errors.append(
                    f"{_KEY}.{slug} entry is not a tool name (1 to {MAX_TOOL_NAME} of "
                    f"A-Z a-z 0-9 _ - .): {tool!r}"
                )
        if len(set(tools)) != len(tools):
            errors.append(f"{_KEY}.{slug} repeats a tool")
    return errors


def _declared(permissions: Any) -> list[str]:
    """The entries a manifest's ``permissions`` (parsed or a raw dict) declare."""
    if isinstance(permissions, dict):
        return declared_calls(permissions.get(GRANT_FAMILY))
    return declared_calls(getattr(permissions, GRANT_FAMILY, None))


def connection_call_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest's ``permissions`` declare."""
    return {GRANT_FAMILY: _declared(permissions)}


def disclosed_connection_calls(value: Any) -> dict[str, list[str]]:
    """The valid part of a raw ``permissions.connectionCalls``, as the trust prompt shows it."""
    out: dict[str, list[str]] = {}
    for item in declared_calls(value):
        slug, tool = item.split("/", 1)
        out.setdefault(slug, []).append(tool)
    return out


def declared_connection_calls(app: str) -> frozenset[str]:
    """The entries *app*'s live manifest declares. Empty on any failure."""
    return declared_entries(app, _declared)


def connection_app_enabled(app: str) -> bool:
    """Whether *app* is installed and enabled right now. False on any failure."""
    return app_enabled(app)


def app_connection_calls(app: str) -> frozenset[str]:
    """The ``<slug>/<tool>`` entries *app* may call right now. Blocking; fails closed.

    The entries the live manifest declares that the owner's approved set holds,
    while the app is enabled and trusted to execute.
    """
    return live_approved(app, GRANT_FAMILY, _declared)


def connection_calls_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``connectionCallsGrant`` key of an app row, absent when nothing is declared."""
    pair = approved_and_staged(name, GRANT_FAMILY, manifest, _declared)
    if pair is None:
        return {}
    return {"connectionCallsGrant": pair}


__all__ = [
    "GRANT_FAMILY",
    "MAX_CONNECTIONS",
    "MAX_ENTRIES",
    "MAX_TOOLS_PER_CONNECTION",
    "MAX_TOOL_NAME",
    "SHAPE_ERROR",
    "app_connection_calls",
    "connection_app_enabled",
    "connection_call_errors",
    "connection_call_grant_entries",
    "connection_calls_grant_row",
    "declared_calls",
    "declared_connection_calls",
    "disclosed_connection_calls",
    "entry",
    "is_connection_slug",
    "is_tool_name",
    "supported_slugs",
    "well_formed",
]
