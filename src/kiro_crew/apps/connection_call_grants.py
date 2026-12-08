"""Connection calls: the Connection tools an app may have Crew call with the owner's sign-in.

An app names them in ``permissions.connectionCalls``, an object from a Connection's
slug to the exact MCP tool names it needs on that Connection's server
(``{"atlassian": ["getJiraIssue"]}``). Each pair is one ``<slug>/<tool>`` entry of
the :data:`GRANT_FAMILY` family in the app's approved-grants set. An install never
approves it (``manager_records._OWNER_APPROVED_FAMILIES``): the trust prompt lists
the entries, and the owner approves them on the app's page. An update that adds an
entry holds it there too, and an update that drops one needs nothing. The family is
explicit-only, so a set stored before this host knew the key approves none.

The owner's approval of a tool is standing: once approved, the app may call it, write
tools included (RFC ``rfc-app-connection-calls.md``, open question 1), until the app is
turned off or uninstalled, an update drops the tool, or the owner disconnects the
Connection (:func:`revoke_connection` withdraws every app's entries for it).

:func:`app_connection_calls` is the one reader the call path uses
(``apps/connection_calls.py``), read fresh on every call so a disable, an uninstall
or an update that drops an entry ends it at the next call. The decision is exact set
membership: a slug and a tool name are checked character by character when parsed,
and never matched against a pattern.

Nothing here names an app.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

#: The manifest key under ``permissions``, and the grant family that stores it.
GRANT_FAMILY = "connectionCalls"
#: Most Connections one manifest may name.
MAX_CONNECTIONS = 8
#: Most tools one manifest may name on one Connection.
MAX_TOOLS_PER_CONNECTION = 32
#: Longest tool name (the set the MCP specification recommends).
MAX_TOOL_NAME = 128

_TOOL_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-.")


def _supported_slugs() -> frozenset[str]:
    # Deferred: crew_oauth is heavy, and this module is on the manifest parse path.
    from kiro_crew.connections.crew_oauth import SUPPORTED_SLUGS  # noqa: PLC0415

    return SUPPORTED_SLUGS


def is_tool_name(value: Any) -> bool:
    """Whether *value* can name an MCP tool: 1 to 128 of ``A-Z a-z 0-9 _ - .``."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_TOOL_NAME
        and all(ch in _TOOL_CHARS for ch in value)
    )


def is_connection_slug(value: Any) -> bool:
    """Whether *value* is a Connection Crew can hold a sign-in for."""
    return isinstance(value, str) and value in _supported_slugs()


def entry(slug: str, tool: str) -> str:
    """The grant entry for *tool* on *slug*. A tool name cannot hold ``/``."""
    return f"{slug}/{tool}"


def declared_entries(value: Any) -> list[str]:
    """The valid ``<slug>/<tool>`` entries of a raw ``permissions.connectionCalls``, in order.

    Invalid slugs and tool names are dropped, each entry appears once, and the
    per-manifest limits are applied, so a malformed manifest grants nothing extra.
    """
    if not isinstance(value, dict):
        return []
    out: list[str] = []
    slugs = [s for s in value if is_connection_slug(s)][:MAX_CONNECTIONS]
    for slug in slugs:
        tools = value.get(slug)
        if not isinstance(tools, list):
            continue
        names = list(dict.fromkeys(t for t in tools if is_tool_name(t)))
        out.extend(entry(slug, t) for t in names[:MAX_TOOLS_PER_CONNECTION])
    return out


def connection_call_errors(value: Any) -> list[str]:
    """Validation errors of ``permissions.connectionCalls``; empty when valid or absent."""
    if value is None:
        return []
    if not isinstance(value, dict):
        return ["permissions.connectionCalls must be an object of Connection to tool names"]
    errors: list[str] = []
    if len(value) > MAX_CONNECTIONS:
        errors.append(
            f"permissions.connectionCalls: {len(value)} Connections exceeds the limit of "
            f"{MAX_CONNECTIONS}"
        )
    for slug, tools in value.items():
        if not is_connection_slug(slug):
            errors.append(
                "permissions.connectionCalls names a Connection Crew cannot sign in to: "
                f"{slug!r}"
            )
            continue
        if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
            errors.append(f"permissions.connectionCalls.{slug} must be an array of strings")
            continue
        if len(tools) > MAX_TOOLS_PER_CONNECTION:
            errors.append(
                f"permissions.connectionCalls.{slug}: {len(tools)} tools exceeds the limit "
                f"of {MAX_TOOLS_PER_CONNECTION}"
            )
        for tool in tools:
            if not is_tool_name(tool):
                errors.append(
                    f"permissions.connectionCalls.{slug} entry is not a tool name (1 to "
                    f"{MAX_TOOL_NAME} of A-Z a-z 0-9 _ - .): {tool!r}"
                )
        if len(set(tools)) != len(tools):
            errors.append(f"permissions.connectionCalls.{slug} repeats a tool")
    return errors


def _declared(permissions: Any) -> list[str]:
    """The entries a manifest's ``permissions`` (parsed or a raw dict) declare."""
    if isinstance(permissions, dict):
        return declared_entries(permissions.get(GRANT_FAMILY))
    return declared_entries(getattr(permissions, GRANT_FAMILY, None))


def connection_call_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest's ``permissions`` declare."""
    return {GRANT_FAMILY: _declared(permissions)}


def _approved(app: str, declared: list[str]) -> list[str]:
    """The *declared* entries in *app*'s approved-grants set, read fresh."""
    if not declared:
        return []
    # Deferred: the facade's family imports ``point_grants``, which imports this module.
    from kiro_crew.apps.manager import staged_app_grants  # noqa: PLC0415

    approved = set(staged_app_grants(app, GRANT_FAMILY, lambda: declared))
    return [e for e in declared if e in approved]


def declared_connection_calls(app: str) -> frozenset[str]:
    """The entries *app*'s live manifest declares. Empty on any failure."""
    if not isinstance(app, str) or not app:
        return frozenset()
    try:
        from kiro_crew.apps.manager import get_app_manifest  # noqa: PLC0415

        manifest = get_app_manifest(app)
        return frozenset(_declared(manifest.permissions)) if manifest is not None else frozenset()
    except Exception:  # noqa: BLE001 - an unreadable manifest declares nothing
        logger.warning("could not read the Connection calls an app declares", exc_info=True)
        return frozenset()


def app_connection_calls(app: str) -> frozenset[str]:
    """The ``<slug>/<tool>`` entries *app* may call right now. Blocking; fails closed.

    The entries the live manifest declares that the owner's approved set holds,
    while the app is enabled and trusted to execute. Empty when the app is not
    installed, not enabled, not trusted, or anything is unreadable.
    """
    if not isinstance(app, str) or not app:
        return frozenset()
    try:
        from kiro_crew.apps.execution import third_party_ceiling_closed  # noqa: PLC0415
        from kiro_crew.apps.manager import get_app_manifest, is_app_enabled  # noqa: PLC0415

        if not is_app_enabled(app):
            return frozenset()
        manifest = get_app_manifest(app)
        if manifest is None:
            return frozenset()
        approved = frozenset(_approved(app, _declared(manifest.permissions)))
        if approved and third_party_ceiling_closed(app) is not None:
            return frozenset()
        return approved
    except Exception:  # noqa: BLE001 - an unreadable grant grants nothing
        logger.warning("could not resolve the Connection calls of an app", exc_info=True)
        return frozenset()


def _drop_connection_entries(name: str, slug: str) -> bool:
    """Take every approved ``<slug>/...`` entry out of *name*'s set; whether one was there."""
    from kiro_crew.apps.manager import (  # noqa: PLC0415
        _read_approved_grants,
        _write_approved_grants,
        hold_app_record_lock,
        holds_app_record_locks,
    )

    @holds_app_record_locks
    def drop() -> bool:
        hold_app_record_lock(name)
        current = _read_approved_grants(name)
        approved = (current or {}).get(GRANT_FAMILY, [])
        kept = [e for e in approved if not e.startswith(f"{slug}/")]
        if current is None or kept == approved:
            return False
        _write_approved_grants(name, {**current, GRANT_FAMILY: kept})
        return True

    return bool(drop())


class ApprovalWithdrawalFailed(Exception):
    """Some apps' approvals of a Connection could not be withdrawn; ``apps`` names them."""

    def __init__(self, apps: list[str]) -> None:
        super().__init__(f"could not withdraw the Connection approvals of {len(apps)} app(s)")
        self.apps = apps


def revoke_connection(slug: str) -> list[str]:
    """Withdraw every app's approval of *slug*'s tools: a Disconnect ends them. Blocking.

    The names of the apps that held one. A later Connect does not bring them back:
    the app's entries wait for the owner on its page again. Every app is tried; when
    any app's set cannot be rewritten, :class:`ApprovalWithdrawalFailed` names those
    apps after the rest are withdrawn, and the Disconnect that called this refuses to
    go on, so no approval outlives the sign-in it was given against.
    """
    if not is_connection_slug(slug):
        return []
    from kiro_crew.apps.manager import _recorded_app_names, apps_dir  # noqa: PLC0415

    revoked: list[str] = []
    failed: list[str] = []
    for name in _recorded_app_names(apps_dir()):
        try:
            if _drop_connection_entries(name, slug):
                revoked.append(name)
        except (OSError, ValueError):
            logger.warning("could not withdraw an app's Connection approvals", exc_info=True)
            failed.append(name)
    if failed:
        raise ApprovalWithdrawalFailed(failed)
    return revoked


def connection_calls_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``connectionCallsGrant`` key of an app row, absent when nothing is declared.

    ``approved`` lists the declared entries the owner's approved set holds; ``staged``
    the declared ones it does not, which the detail page offers for approval.
    """
    permissions = (
        manifest.get("permissions")
        if isinstance(manifest, dict)
        else getattr(manifest, "permissions", None)
    )
    declared = _declared(permissions)
    if not declared:
        return {}
    approved = _approved(name, declared)
    staged = [e for e in declared if e not in approved]
    return {"connectionCallsGrant": {"approved": approved, "staged": staged}}


__all__ = [
    "ApprovalWithdrawalFailed",
    "GRANT_FAMILY",
    "MAX_CONNECTIONS",
    "MAX_TOOLS_PER_CONNECTION",
    "MAX_TOOL_NAME",
    "app_connection_calls",
    "connection_call_errors",
    "connection_call_grant_entries",
    "connection_calls_grant_row",
    "declared_connection_calls",
    "declared_entries",
    "entry",
    "is_connection_slug",
    "is_tool_name",
]
