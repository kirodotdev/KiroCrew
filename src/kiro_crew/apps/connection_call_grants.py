"""Connection calls: the Connection tools an app may have Crew call with the owner's sign-in.

An app names them in ``permissions.connectionCalls``, an object from a Connection's
slug to the exact MCP tool names it needs on that Connection's server
(``{"atlassian": ["getJiraIssue"]}``). Each pair is one ``<slug>/<tool>`` entry of
the :data:`GRANT_FAMILY` family in the app's approved-grants set. An install never
approves it (``manager_records._OWNER_APPROVED_FAMILIES``): the trust prompt lists
the entries, and the owner approves them on the app's page. An update that adds an
entry holds it there too, and an update that drops one needs nothing. The family is
explicit-only, so a set stored before this host knew the key approves none.

An approval is for one sign-in. The owner approves only while Crew holds a grant
for the Connection, and the page sends back the id of the grant it showed
(:func:`connection_consent_bindings`); the id is stored beside the approved set
(:func:`connection_call_bindings`). Once approved, the app may call the tool, write
tools included (RFC ``rfc-app-connection-calls.md``, open question 1), while that
same grant is held, until the app is turned off or uninstalled or an update drops
the tool. A new sign-in or a Disconnect ends it with nothing to withdraw: no
approval names the new grant.

:func:`app_connection_calls` and :func:`connection_call_bindings` are what the call
path reads (``apps/connection_calls.py``), fresh at every token read, so a disable,
an uninstall or an update that drops an entry ends it at the next call. The
decision is exact set membership plus an exact id match: a slug and a tool name are
checked character by character when parsed, and never matched against a pattern.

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


def _crew_sign_in_on() -> bool:
    """Whether the preview that lets Crew hold sign-ins (``crew_oauth``) is on. Blocking.

    Off, Crew holds no sign-in for any Connection, and Connect cannot give it one.
    """
    from kiro_crew.connections import crew_oauth  # noqa: PLC0415

    return crew_oauth.enabled()


#: What the owner is told while Crew cannot hold any sign-in: the step is the preview.
SIGN_IN_OFF = (
    "MCP sign-in by Kiro Crew is off. "
    "Turn it on in Settings → Developer → Feature previews, then connect and approve these tools."
)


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


def connection_call_bindings(app: str) -> dict[str, str]:
    """``{"<slug>/<tool>": "<grant id>"}``: the sign-in each approval was given under.

    Blocking. Empty on any fault, so an unreadable record makes no approval valid.
    """
    try:
        from kiro_crew.apps.protected_app_state import read_connection_grants  # noqa: PLC0415

        return read_connection_grants(app)
    except Exception:  # noqa: BLE001 - an unreadable binding approves nothing
        logger.warning("could not read an app's Connection grant bindings", exc_info=True)
        return {}


class HeldGrantUnreadable(Exception):
    """The sign-in is stored but its grant id could not be read or written; retry."""


def held_grant_id(slug: str) -> str | None:
    """The id of the grant Crew holds for *slug*, minted once if it has none. Blocking.

    ``None`` when Crew confirms it holds no grant for *slug* (or does not hold
    sign-ins for it at all), or holds one a call found dead (``grant_needs_auth``).
    Raises :class:`HeldGrantUnreadable` when a stored pair cannot be read or given an
    id: that is not "not connected".
    """
    from kiro_crew.connections import crew_oauth  # noqa: PLC0415

    if not is_connection_slug(slug) or crew_oauth.is_custom_key(slug):
        return None
    if not crew_oauth.custody_on(slug):
        return None
    try:
        held = crew_oauth.ensure_grant_id(slug)
    except Exception as exc:  # noqa: BLE001 - any fault is "try again", never "absent"
        raise HeldGrantUnreadable(slug) from exc
    if held is None:
        return None
    from kiro_crew.dashboard.connect_card_raise import grant_needs_auth  # noqa: PLC0415

    # A grant a call found dead is held but unusable: not connected, so Connect is offered.
    return None if grant_needs_auth(slug) else held[0].grant


def _grant_refused(slug: str) -> bool:
    """Whether Crew holds a sign-in for *slug* that the vendor refused. Blocking."""
    from kiro_crew.dashboard.connect_card_raise import grant_needs_auth  # noqa: PLC0415

    try:
        return grant_needs_auth(slug)
    except Exception:  # noqa: BLE001 - the row then says Connect, which leads to the same card
        logger.warning("could not tell whether a Connection sign-in was refused", exc_info=True)
        return False


#: The HTTP status of each refused approval of Connection tools: the page reloads (409)
#: or tries again (503).
CONSENT_REFUSAL_STATUS = {
    "connection_not_connected": 409,
    "connection_sign_in_off": 409,
    "connection_grant_changed": 409,
    "connection_grant_unreadable": 503,
}


class ConnectionConsentRefused(Exception):
    """An approval of Connection tools that cannot be stored; ``code`` names why."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def connection_consent_bindings(entries: list[str], shown: Any) -> dict[str, str]:
    """The bindings to store for approved *entries*, checked against the ids the page showed.

    *shown* is the page's ``{slug: grant id}``. Every slug of *entries* must have a
    held grant, and the page must have shown that same grant: otherwise
    :class:`ConnectionConsentRefused` (409 ``connection_not_connected`` or
    ``connection_grant_changed``, 503 ``connection_grant_unreadable``) and nothing is
    stored. The whole submission is checked before any write, and the ids returned
    are the ones checked, so nothing is looked up again when they are stored.
    """
    sent = shown if isinstance(shown, dict) else {}
    held: dict[str, str] = {}
    for value in entries:
        slug, _, _tool = value.partition("/")
        if slug in held:
            continue
        try:
            current = held_grant_id(slug)
        except HeldGrantUnreadable:
            raise ConnectionConsentRefused(
                503,
                "connection_grant_unreadable",
                "Could not read the sign-in for this Connection. Try again.",
            ) from None
        if current is None and not _crew_sign_in_on():
            raise ConnectionConsentRefused(409, "connection_sign_in_off", SIGN_IN_OFF)
        if current is None:
            raise ConnectionConsentRefused(
                409,
                "connection_not_connected",
                "This Connection is not connected. Connect it in Settings → Connections first.",
            )
        if sent.get(slug) != current:
            raise ConnectionConsentRefused(
                409,
                "connection_grant_changed",
                "The sign-in for this Connection changed. Reload the page and approve again.",
            )
        held[slug] = current
    return {value: held[value.partition("/")[0]] for value in entries}


def connection_calls_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``connectionCallsGrant`` key of an app row, absent when nothing is declared.

    ``approved`` lists the declared entries the owner approved for the sign-in Crew
    holds now; ``staged`` the declared ones that wait for approval. ``grants`` maps
    each declared Connection to the id of the held grant, ``null`` when none is
    held, and the page sends it back with an approval; ``refused`` names the Connections
    whose held sign-in the vendor refused, so the page says Reconnect; ``unreadable``
    names the ones whose sign-in could not be read this time.
    """
    permissions = (
        manifest.get("permissions")
        if isinstance(manifest, dict)
        else getattr(manifest, "permissions", None)
    )
    declared = _declared(permissions)
    if not declared:
        return {}
    grants: dict[str, str | None] = {}
    refused: list[str] = []
    unreadable: list[str] = []
    sign_in_on = _crew_sign_in_on()
    for value in declared:
        slug = value.partition("/")[0]
        if slug in grants or slug in unreadable:
            continue
        try:
            grants[slug] = held_grant_id(slug)
        except HeldGrantUnreadable:
            unreadable.append(slug)
            continue
        # While the preview is off, Reconnect gives Crew no sign-in either: the switch is the step.
        if grants[slug] is None and sign_in_on and _grant_refused(slug):
            refused.append(slug)
    bound = connection_call_bindings(name)
    approved = [
        e
        for e in _approved(name, declared)
        if grants.get(e.partition("/")[0]) is not None
        and bound.get(e) == grants[e.partition("/")[0]]
    ]
    staged = [e for e in declared if e not in approved]
    row: dict[str, Any] = {
        "approved": approved,
        "staged": staged,
        "grants": grants,
        "refused": refused,
        "unreadable": unreadable,
    }
    if None in grants.values() and not sign_in_on:
        # Connect gives Crew no sign-in while the preview is off: the page offers the switch.
        row["crewSignInOff"] = True
    return {"connectionCallsGrant": row}


def connection_calls_waiting(name: str, manifest: Any) -> list[str]:
    """The staged entries the app's page offers to approve now. Blocking.

    An entry is offered only while Crew holds a readable sign-in for its Connection,
    as on the page (``connectionCallSelectable``). So a new sign-in makes approved
    entries wait again, and a Connection that is not connected offers nothing.
    """
    row = connection_calls_grant_row(name, manifest).get("connectionCallsGrant", {})
    # An unreadable Connection has no key in ``grants``, one not connected has ``None``.
    grants = row.get("grants", {})
    return [e for e in row.get("staged", []) if grants.get(e.partition("/")[0]) is not None]


def update_step(name: str, manifest: Any, widening: dict[str, list[str]]) -> str | None:
    """The step an update's *widening* needs before the page can approve it. Blocking.

    ``"sign_in_off"`` while Crew holds no sign-in at all (the preview is off), ``"connect"``
    when each added entry belongs to a Connection that is not connected, else ``None``.
    Only Connection tools count: any other new permission is approved on the page now. One
    whose sign-in cannot be read is not counted: connecting is not known to be what it needs.
    """
    if any(entries for family, entries in widening.items() if family != GRANT_FAMILY):
        return None
    added = widening.get(GRANT_FAMILY) or []
    row = connection_calls_grant_row(name, manifest).get("connectionCallsGrant", {})
    grants = row.get("grants", {})
    if not added or not all(grants.get(e.partition("/")[0], "") is None for e in added):
        return None
    return "sign_in_off" if row.get("crewSignInOff") else "connect"


__all__ = [
    "CONSENT_REFUSAL_STATUS",
    "ConnectionConsentRefused",
    "GRANT_FAMILY",
    "MAX_CONNECTIONS",
    "MAX_TOOLS_PER_CONNECTION",
    "MAX_TOOL_NAME",
    "app_connection_calls",
    "connection_call_bindings",
    "connection_call_errors",
    "connection_call_grant_entries",
    "connection_calls_grant_row",
    "connection_calls_waiting",
    "connection_consent_bindings",
    "declared_connection_calls",
    "declared_entries",
    "held_grant_id",
    "entry",
    "is_connection_slug",
    "is_tool_name",
    "update_step",
]
