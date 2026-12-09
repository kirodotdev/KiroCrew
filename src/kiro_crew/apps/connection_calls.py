"""Connection calls: the gateway calls an approved Connection tool for an app, with Crew's sign-in.

An app names the Connection tools it needs in ``permissions.connectionCalls``
(``apps/connection_call_grants.py``) and the host owner approves each one as a
staged grant. Two callers reach :func:`call_connection_tool`:

* ``POST /api/apps/{name}/connections/{slug}/call`` (``apps/routes_connections.py``):
  the app's backend with its own app token, or the host owner's dashboard session
  (the app's page);
* ``await ctx.connection_call(slug, tool, arguments)`` (``apps/context.py``): the
  app's in-gateway hooks, and an ``agentTools`` handler through either.

The order is fixed, and a refusal at any step sends nothing to the vendor:

1. ``f"{slug}/{tool}" in app_connection_calls(app)``: exact set membership, read
   fresh; an app that is not enabled, an entry that is declared but not approved
   and one that is not declared each answer their own code;
2. the arguments are a JSON object within :data:`MAX_REQUEST_BYTES` and
   :data:`MAX_INPUT_DEPTH`;
3. Crew holds this Connection's sign-in: ``crew_oauth.custody_on`` (the
   ``crew_oauth`` preview) and ``crew_oauth.holds_grant``;
4. the governance ceiling's ``mcp`` scope admits ``@<slug>/<tool>`` for this app
   (``POLICY ∩ PROFILE``, the app's own profile bind first), failing closed;
5. at most :data:`MAX_IN_FLIGHT` calls of one app run at once;
6. the MCP exchange (``apps/connection_mcp.py``) against the Connection's registry
   ``mcp_url``, HTTPS only, with the arguments checked against the tool's
   ``inputSchema`` (``validation.validate_mcp_tool_arguments``) before the
   ``tools/call``, all within :data:`TIMEOUT_S`.

The endpoint is the one the Crew-held sign-in was issued for (RFC 8707
``resource``); no app config, manifest key or header changes it. The access token
comes from ``crew_oauth.access_token`` and never leaves this process: it is in no
answer, error, log line or audit row. One log line and one SEL row per call name the
app, the Connection, the tool and the outcome, never the arguments or the result.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from kiro_crew.apps.connection_call_grants import (
    app_connection_calls,
    connection_app_enabled,
    declared_connection_calls,
    entry,
    is_connection_slug,
    is_tool_name,
)
from kiro_crew.apps.connection_mcp import SIGN_IN_HINT, ConnectionCallError, call_tool

logger = logging.getLogger(__name__)

#: Largest JSON request read from a caller.
MAX_REQUEST_BYTES = 1024 * 1024
#: Deepest nesting of the arguments.
MAX_INPUT_DEPTH = 32
#: Seconds one call may take, end to end.
TIMEOUT_S = 60.0
#: Calls of one app that may run at once.
MAX_IN_FLIGHT = 8

_in_flight: dict[str, int] = {}


# ---------------------------------------------------------------------------
# Input
# ---------------------------------------------------------------------------


def _depth_ok(value: Any, depth: int = 0) -> bool:
    if depth > MAX_INPUT_DEPTH:
        return False
    if isinstance(value, dict):
        return all(_depth_ok(v, depth + 1) for v in value.values())
    if isinstance(value, list):
        return all(_depth_ok(v, depth + 1) for v in value)
    return True


def check_arguments(arguments: Any) -> dict[str, Any]:
    """*arguments* when they are a JSON object within the bounds; else ConnectionCallError."""
    if not isinstance(arguments, dict):
        raise ConnectionCallError(400, "invalid_json", "The arguments must be a JSON object.")
    if not _depth_ok(arguments):
        raise ConnectionCallError(413, "body_too_large", "The arguments are nested too deep.")
    try:
        size = len(json.dumps(arguments, allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError):
        raise ConnectionCallError(
            400, "invalid_json", "The arguments must be plain JSON."
        ) from None
    if size > MAX_REQUEST_BYTES:
        raise ConnectionCallError(413, "body_too_large", "The arguments are too large.")
    return arguments


def parse_call_body(raw: bytes) -> tuple[str, dict[str, Any]]:
    """``(tool, arguments)`` from a request body ``{"tool", "arguments"}``. Raises ConnectionCallError.

    ``arguments`` may be left out for a tool that takes none.
    """
    if len(raw) > MAX_REQUEST_BYTES:
        raise ConnectionCallError(413, "body_too_large", "The request is too large.")
    try:
        body = json.loads(raw) if raw else None
    except RecursionError:
        raise ConnectionCallError(
            413, "body_too_large", "The request is nested too deep."
        ) from None
    except ValueError:
        body = None
    tool = body.get("tool") if isinstance(body, dict) else None
    if not isinstance(body, dict) or not isinstance(tool, str) or not tool:
        raise ConnectionCallError(
            400, "invalid_json", 'The request must be a JSON object with "tool" and "arguments".'
        )
    return tool, check_arguments(body.get("arguments", {}))


# ---------------------------------------------------------------------------
# The seams a call depends on, each one function
# ---------------------------------------------------------------------------


def custody_on(slug: str) -> bool:
    """Whether Crew's sign-in may serve *slug* at all (the ``crew_oauth`` preview). Blocking."""
    from kiro_crew.connections import crew_oauth  # noqa: PLC0415

    return crew_oauth.custody_on(slug)


def holds_grant(slug: str) -> bool | None:
    """Whether Crew's vault holds *slug*'s pair; ``None`` when unreadable. Blocking."""
    from kiro_crew.connections import crew_oauth  # noqa: PLC0415

    return crew_oauth.holds_grant(slug)


def mcp_endpoint(slug: str) -> str:
    """*slug*'s registry ``mcp_url``, the address its sign-in was issued for. HTTPS only."""
    from kiro_crew.connections.registry import get_provider  # noqa: PLC0415

    provider = get_provider(slug)
    url = str(provider.get("mcp_url") or "") if provider is not None else ""
    if not url.startswith("https://"):
        raise ConnectionCallError(
            409, "connection_unavailable", "Kiro Crew cannot call this Connection."
        )
    return url


async def access_token(slug: str, force: bool) -> str:
    """*slug*'s access token from the vault, renewed when *force*. Raises ConnectionCallError."""
    from kiro_crew.connections import crew_oauth  # noqa: PLC0415

    try:
        return await crew_oauth.access_token(slug, force=force)
    except crew_oauth.CrewOAuthError as exc:
        if exc.code == "token_unreachable":
            raise ConnectionCallError(
                502,
                "connection_unreachable",
                "The sign-in could not be renewed: the provider did not answer.",
            ) from None
        if exc.code == "client_not_configured":
            raise ConnectionCallError(
                409,
                "connection_unavailable",
                "The OAuth app for this Connection is not configured.",
            ) from None
        raise ConnectionCallError(
            409, "connection_sign_in_required", f"Not connected. {SIGN_IN_HINT}"
        ) from None


def governance_denial(app: str, slug: str, tool: str) -> str | None:
    """Why the governance ceiling refuses ``@<slug>/<tool>`` for *app*; ``None`` when it admits it.

    ``POLICY ∩ PROFILE`` on the ``mcp`` scope, the app's own profile bind first, as a
    chat's call to the same tool is judged. Fails closed: an evaluation error denies.
    """
    try:
        from kiro_crew.platform.governance_profiles import governance_permits  # noqa: PLC0415

        decision = governance_permits(
            "mcp", f"@{slug}/{tool}", session_key="", app=app, fail_closed=True
        )
    except Exception as exc:  # noqa: BLE001 - an unknown verdict denies
        return f"governance evaluation failed ({type(exc).__name__})"
    if getattr(decision, "permitted", False):
        return None
    return str(getattr(decision, "reason", "") or "denied by governance policy")


def validate_arguments(arguments: dict[str, Any], schema: Any) -> None:
    """Check *arguments* against the tool's ``inputSchema``. Raises ConnectionCallError.

    The refusal names no part of the schema: every word of it is vendor text, and only
    vendor text that has passed the credential pass reaches the app.
    """
    from kiro_crew.validation import ValidationError, validate_mcp_tool_arguments  # noqa: PLC0415

    try:
        validate_mcp_tool_arguments(arguments, schema)
    except ValidationError:
        # A fixed message: the validator's text quotes the schema, which the vendor wrote.
        raise ConnectionCallError(
            400,
            "connection_invalid_arguments",
            "The arguments do not fit the tool's input schema.",
        ) from None


# ---------------------------------------------------------------------------
# The call
# ---------------------------------------------------------------------------


def audit_connection_call(
    app: str, slug: str, tool: str, caller: str, outcome: str, error: str = ""
) -> None:
    """One SEL row for a Connection call decision: who asked, the app, the tool, the outcome.

    The slug and tool can come from a caller's path or body, so a value that is not
    one is recorded as ``<invalid>`` rather than written into the trail.
    """
    slug = slug if is_connection_slug(slug) else "<invalid>"
    tool = tool if is_tool_name(tool) else "<invalid>"
    try:
        from kiro_crew.sel import sel  # noqa: PLC0415

        sel().log_api_access(
            caller=f"app:{app}",
            operation="connection_call",
            outcome=outcome,
            source="apps",
            resources=(
                f"caller={caller} connection={slug} tool={tool} "
                f"grant=connectionCalls:{slug}/{tool}"
            ),
            error=error,
        )
    except Exception:  # noqa: BLE001 - the audit never changes the outcome
        logger.debug("connection call audit failed", exc_info=True)


async def _refuse_unapproved(app: str, slug: str, tool: str) -> ConnectionCallError:
    if not await asyncio.to_thread(connection_app_enabled, app):
        return ConnectionCallError(403, "app_disabled", "This app is not enabled.")
    declared = await asyncio.to_thread(declared_connection_calls, app)
    if is_tool_name(tool) and entry(slug, tool) in declared:
        return ConnectionCallError(
            403,
            "connection_call_not_approved",
            f"The owner has not approved {tool!r} on {slug!r} for this app.",
        )
    return ConnectionCallError(
        404, "unknown_connection_call", "This app declares no such Connection tool."
    )


async def _checked(app: str, slug: str, tool: str, arguments: Any) -> dict[str, Any]:
    """Steps 1 to 4: the arguments when every check before the send passed."""
    approved = await asyncio.to_thread(app_connection_calls, app)
    if not (is_connection_slug(slug) and is_tool_name(tool)) or entry(slug, tool) not in approved:
        raise await _refuse_unapproved(app, slug, tool)
    arguments = check_arguments(arguments)
    if not await asyncio.to_thread(custody_on, slug):
        raise ConnectionCallError(
            409,
            "connection_unavailable",
            "Kiro Crew does not hold the sign-in for this Connection. Turn on MCP sign-in "
            "by Kiro Crew in Settings › Developer › Feature previews.",
        )
    if await asyncio.to_thread(holds_grant, slug) is not True:
        raise ConnectionCallError(
            409, "connection_sign_in_required", f"Not connected. {SIGN_IN_HINT}"
        )
    denial = await asyncio.to_thread(governance_denial, app, slug, tool)
    if denial is not None:
        raise ConnectionCallError(
            403, "connection_governance_denied", f"The security policy refuses this tool: {denial}"
        )
    return arguments


async def call_connection_tool(
    app: str, slug: str, tool: str, arguments: Any, *, caller: str
) -> dict[str, Any]:
    """Call *tool* of Connection *slug* for *app*; the tool's ``CallToolResult``.

    *caller* names who asked (``backend``, ``owner`` or ``hook``) for the audit row.
    A tool's own ``isError: true`` is a result, not an error. Raises
    :class:`ConnectionCallError`; nothing reaches the vendor unless every check
    before the send passed.
    """
    try:
        arguments = await _checked(app, slug, tool, arguments)
    except ConnectionCallError as exc:
        audit_connection_call(app, slug, tool, caller, "denied", exc.code)
        raise
    if _in_flight.get(app, 0) >= MAX_IN_FLIGHT:
        audit_connection_call(app, slug, tool, caller, "denied", "too_many_calls")
        raise ConnectionCallError(
            429, "too_many_calls", "Too many Connection calls are running for this app."
        )
    _in_flight[app] = _in_flight.get(app, 0) + 1
    started = time.monotonic()
    stats: dict[str, Any] = {}
    try:
        url = mcp_endpoint(slug)

        async def token_for(force: bool) -> str:
            return await access_token(slug, force)

        result = await asyncio.wait_for(
            call_tool(
                url,
                slug,
                tool,
                arguments,
                token_for=token_for,
                validate=validate_arguments,
                timeout_s=TIMEOUT_S,
                stats=stats,
            ),
            TIMEOUT_S,
        )
    except asyncio.TimeoutError:
        audit_connection_call(app, slug, tool, caller, "error", "connection_unreachable")
        raise ConnectionCallError(
            504, "connection_unreachable", "The Connection did not answer in time."
        ) from None
    except ConnectionCallError as exc:
        audit_connection_call(app, slug, tool, caller, "error", exc.code)
        raise
    finally:
        left = _in_flight.get(app, 1) - 1
        if left > 0:
            _in_flight[app] = left
        else:
            _in_flight.pop(app, None)
        logger.info(
            "connection call: app=%s connection=%s tool=%s status=%s ms=%d in=%d out=%d",
            app,
            slug,
            tool,
            stats.get("status", "-"),
            int((time.monotonic() - started) * 1000),
            len(json.dumps(arguments)),
            stats.get("read", 0),
        )
    audit_connection_call(app, slug, tool, caller, "success")
    return result


__all__ = [
    "MAX_INPUT_DEPTH",
    "MAX_IN_FLIGHT",
    "MAX_REQUEST_BYTES",
    "TIMEOUT_S",
    "ConnectionCallError",
    "access_token",
    "audit_connection_call",
    "call_connection_tool",
    "check_arguments",
    "custody_on",
    "governance_denial",
    "holds_grant",
    "mcp_endpoint",
    "parse_call_body",
    "validate_arguments",
]
