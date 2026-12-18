"""HTTP routes for the per-session work ledger.

Thin mapping over :mod:`kiro_crew.session_ledger`. The security contract is
the Issue Radar crew-route one: the ledger a request touches is derived from
the CALLING SESSION's identity (``X-Session-Key``, vetted by
``_recognize_session``), never from the request body — so a session can only
ever read or write its own ledger. A caller token auth did not admit as
internal (a browser cookie, an app token) is refused before the key is used,
and raw HTTP with no recognized session
identity is refused. So is an internal-secret request over loopback TCP whose
declared key no ``X-Session-Token`` attests (the requests ``token_auth`` logs as
"would refuse"), with ``session_unattested`` and before recognition; the
Unix-socket and agent-socket transports keep their own checks. Restricted
(incognito/temporary/guest) sessions are refused too: a ledger is durable
on-disk state, which is exactly what those modes promise not to leave behind.

Both routes are MCP-only (no browser caller) and listed in
``server._STRICT_INTERNAL_API_PATHS`` — without that entry the internal-secret
call falls through to cookie auth and every tool call fails with 403.
"""

from __future__ import annotations

import asyncio
import logging

from aiohttp import web

from kiro_crew import session_ledger
from kiro_crew.dashboard.handlers._shared import _is_restricted_session

# Module-scope like memory.py's identical imports: the recognition gate and
# incognito classifier are this module's own load-bearing dependencies.
from kiro_crew.dashboard.handlers.cron import _recognize_session
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.history import is_incognito_transcript
from kiro_crew.sel import sel
from kiro_crew.validation import (
    SESSION_LEDGER_RECORD_SCHEMA,
    ValidationError,
    validate_tool_args,
)

logger = logging.getLogger(__name__)


async def _resolve_ledger_key(
    request: web.Request, operation: str
) -> tuple[str, None] | tuple[None, web.Response]:
    """Vet the calling session and fold its key to the ledger spelling.

    Returns ``(key, None)`` on success or ``(None, refusal_response)``. The
    fold is :func:`session_ledger.ledger_key` — a LOSSLESS dashboard-prefix
    strip, so the spelling here matches what the nudge composer derives from a
    loop's slot key, while distinct channel session keys can never collide.
    """
    state: DashboardState = request.app["state"]
    sk = request.headers.get("X-Session-Key", "")
    claim = request.get("app")
    app_claim = claim if isinstance(claim, str) else ""
    if request.get("internal_auth") is not True:
        # On loopback a strict path with no secret header falls through to cookie
        # or app-token auth, and the session key is then only the caller's word
        # for whose ledger it is. An agent's MCP tools come in with the secret or
        # the agent-socket capability, which token auth marks internal.
        sel().log_api_access(
            caller=str(request.get("user") or "unknown"),
            operation=operation,
            outcome="denied",
            source="dashboard",
            resources="cookie_caller_block",
            error="internal_auth_required",
            app=app_claim,
        )
        return None, web.json_response(
            {
                "error": "The work ledger is reachable only by an agent's own tools.",
                "code": "internal_auth_required",
            },
            status=403,
        )
    if request.get("unattested_session_key") is True:
        # An internal-secret TCP caller whose declared key no transport attests:
        # the set ``token_auth`` logs as "would refuse", refused here in either
        # ``dashboard.unattested_session_keys`` mode, and before recognition, so the
        # answer says nothing about whether the key names a live session.
        sel().log_api_access(
            caller=sk,
            operation=operation,
            outcome="denied",
            source="dashboard",
            resources="unattested_session_block",
            error="caller session is not attested",
            app=app_claim,
        )
        return None, web.json_response(
            {"error": "caller session is not attested", "code": "session_unattested"},
            status=403,
        )
    refusal = await _recognize_session(
        state, sk, operation, blocks_persisted_mode=is_incognito_transcript
    )
    if refusal is not None:
        return None, refusal
    if _is_restricted_session(state, request):
        sel().log_api_access(
            caller=sk,
            operation=operation,
            outcome="denied",
            source="dashboard",
            resources="restricted_session_block",
            error="Ledger writes are not allowed in this session mode.",
            app=app_claim,
        )
        return None, web.json_response(
            {
                "error": "The work ledger is not available in this session mode.",
                "code": "restricted_session",
            },
            status=403,
        )
    return session_ledger.ledger_key(sk), None


async def api_session_ledger_get(request: web.Request) -> web.Response:
    """GET /api/session-ledger — the calling session's state record + event tail.

    One fold: the event tail is part of the record the ledger's crew log entries
    fold to, so state and events always come from the same read of the same
    entries and can never be a torn pairing. The route does not size the reply:
    the MCP tool that carries it to a model fits it (``mcp_tools.ledger._fit_read``).
    For a caller on KAS the answer carries ``read_budget``, a bound under that
    engine's cut.
    """
    key, refusal = await _resolve_ledger_key(request, "session_ledger_read")
    if refusal is not None:
        return refusal
    assert key is not None
    state: DashboardState = request.app["state"]
    # The calling session's unit, for the same two reasons the record path needs it:
    # it resolves the caller's key to the slot identity the unit headers record, and
    # it pins the unit being written last. A read without it is not wrong, only less
    # informed -- a session with no live unit still reads its slot by key.
    state_record = await asyncio.to_thread(
        session_ledger.read_state,
        key,
        _session_unit(state, request.headers.get("X-Session-Key", "")),
    )
    # The tail is the one copy of the events this read returns. The record keeps up
    # to ``_MAX_EVENTS`` of them, and sending those too would repeat the tail and
    # more than double what every resumed cycle reads.
    record = {field: value for field, value in state_record.items() if field != "events"}
    events = state_record.get("events", [])[-session_ledger._MAX_EVENT_TAIL :]
    # KAS saves a tool result at or past its cut to a file and shows the model only
    # its first and last 500 characters, so a caller on KAS is told that engine's
    # smaller bound (``KAS_SKILL_READ_CAPACITY``), and the MCP tool fits the reply to it.
    from kiro_crew.agent_discovery import served_provider_label
    from kiro_crew.agent_sdk.kas_tool_names import is_kas_provider_label
    from kiro_crew.skills_body_reads import KAS_SKILL_READ_CAPACITY

    sessions = getattr(state, "sessions", None)
    served = (
        sessions.get_provider(request.headers.get("X-Session-Key", ""))
        if sessions is not None
        else None
    )
    budget = (
        {"read_budget": KAS_SKILL_READ_CAPACITY}
        if is_kas_provider_label(served_provider_label(served))
        else {}
    )
    return web.json_response({"state": record, "events": events, **budget})


async def api_session_ledger_record(request: web.Request) -> web.Response:
    """POST /api/session-ledger/record — one update, one appended crew log entry."""
    key, refusal = await _resolve_ledger_key(request, "session_ledger_record")
    if refusal is not None:
        return refusal
    assert key is not None
    state: DashboardState = request.app["state"]
    sk = request.headers.get("X-Session-Key", "")
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "request body must be a JSON object", "code": "invalid_body"},
            status=400,
        )
    known = {f.name for f in SESSION_LEDGER_RECORD_SCHEMA.fields}
    try:
        cleaned = validate_tool_args(
            {k: v for k, v in body.items() if k in known},
            SESSION_LEDGER_RECORD_SCHEMA,
        )
    except ValidationError as exc:
        return web.json_response({"error": str(exc), "code": "validation_error"}, status=400)
    artifacts = cleaned.get("artifacts")
    if artifacts is not None and not all(
        isinstance(k, str) and isinstance(v, str) for k, v in artifacts.items()
    ):
        return web.json_response(
            {
                "error": "artifacts must map strings to strings",
                "code": "artifacts_not_string_map",
            },
            status=400,
        )
    # Imported HERE, not at module scope, and the placement is load-bearing rather
    # than stylistic. This module is on the gateway's boot path, and the crew log's
    # storage package is optional behind its own flag, so AUTOSDE's
    # ``no-new-work-on-gateway-boot-path`` rule asks for the IMPORT to be gated and
    # not merely the calls -- a flag-off launch must not load the subsystem at all.
    # It sits above the ``try`` because the ``except`` clause below needs the name
    # bound by the time an exception is raised, and the sibling crew log routes
    # import it per function for the same reason.
    from kiro_crew.crew_log.errors import CrewLogError

    try:
        # record() appends through the crew log's writer and folds the result
        # (bounded file reads); off-loop so a slow filesystem cannot freeze
        # chat/WS/heartbeat.
        state_record, durable = await asyncio.to_thread(
            session_ledger.record_update,
            key,
            session_id=_session_unit(state, sk),
            goal=cleaned.get("goal"),
            phase=cleaned.get("phase"),
            next_step=cleaned.get("next"),
            tried_approach=cleaned.get("tried_approach"),
            tried_rejected_because=cleaned.get("tried_rejected_because"),
            artifacts=artifacts,
            event=cleaned.get("event"),
            event_kind=cleaned.get("event_kind"),
        )
    except session_ledger.LedgerUnavailable as exc:
        # The request is well formed; what blocks it is the state of the record's
        # home. 409, the same answer the crew log's own reads give for a log this
        # build cannot serve.
        return web.json_response({"error": str(exc), "code": "crew_log_unavailable"}, status=409)
    except session_ledger.LedgerEntryTooLarge as exc:
        # BEFORE the ValueError branch below, which this subclasses: the caller's remedy
        # differs. A discipline refusal is fixed by supplying a field; this one is fixed
        # by sending less, and 413 is the answer that says so. Non-success is the point
        # -- the append can never land, so the record this reported would not exist.
        return web.json_response({"error": str(exc), "code": "ledger_entry_too_large"}, status=413)
    except ValueError as exc:
        # The phase-requires-event discipline (and key validation) surface here.
        return web.json_response({"error": str(exc), "code": "ledger_discipline"}, status=400)
    except CrewLogError as exc:
        # The record is a PROJECTION of this session's crew log, so every write folds
        # that log before appending to it, and the fold's own refusal type is
        # ``CrewLogError``. It subclasses neither ``ValueError`` nor ``OSError``, so
        # none of the branches above name it -- and an unnamed exception out of an
        # aiohttp handler is answered as a bare ``500 Internal Server Error / Server
        # got itself in trouble``, a body carrying no code at all. That is the one
        # answer this route must never give: the caller cannot tell what failed, nor
        # whether a retry could ever clear it.
        #
        # 409 with the crew log's own code, which is what the sibling work-ledger
        # route already answers for the same refusal on the same store
        # (``crew_log_unreadable``): the request is well formed and the state of the
        # record's home is what blocks it. Not 503 -- a refused fold is not a busy
        # filesystem, so "try again" would be false.
        logger.warning("session ledger: the crew log fold refused for %s (%s)", key, exc.code)
        return web.json_response(
            {
                "error": f"the crew log could not be read ({exc.code}): {exc}",
                "code": "crew_log_unreadable",
            },
            status=409,
        )
    except OSError:
        logger.warning("session ledger write failed for %s", key, exc_info=True)
        return web.json_response(
            {"error": "ledger write failed; try again", "code": "ledger_write_failed"},
            status=503,
        )
    # ``durable`` comes back FROM the write, so it describes this append rather than
    # the newest one on the slot. False means the append had not reached disk by the
    # time this answered: the writer was still busy, or it refused an append while
    # this one was in flight. The update is recorded either way and the next one
    # supersedes it, but a 200 that implied otherwise would overstate the write.
    return web.json_response({"ok": True, "durable": durable, "state": state_record})


def _session_unit(state: DashboardState, session_key: str) -> str:
    """The crew log unit *session_key* is serving on now, or ``""``.

    A ledger entry is appended to the session's OWN crew log, so the write needs
    the ACP session id the slot is running under at this moment. The resolver is an
    exact registry read plus an attribute read -- no disk, no mutation of session
    state as a side effect of describing it.

    ``""`` when the slot has no live ACP session: it has never run a turn, or its
    session was torn down and not yet re-created. The ledger refuses on that rather
    than guessing a unit, because an update filed under the wrong session is worse
    than one the caller is told did not land.
    """
    from kiro_crew.crew_log.resolve import unit_for_session_key

    try:
        return unit_for_session_key(state.sessions, session_key)
    except Exception:
        logger.debug("session ledger: resolving the calling session's unit failed", exc_info=True)
        return ""
