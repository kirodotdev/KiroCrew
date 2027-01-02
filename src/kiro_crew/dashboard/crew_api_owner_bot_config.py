"""The Owner routes of one Bot's configuration: ``/v1/crew/owner/bots/{slug}``.

Each route wraps the handler of the dashboard route the Bot's profile already calls,
as ``GET /v1/crew/owner/bots`` wraps ``GET /api/members``:

- ``GET`` answers the Bot's row of ``GET /api/members``, from that handler: the
  roster ``GET /v1/crew/owner/bots`` serves, which the profile reads its fields from.
- ``PATCH`` is ``PUT /api/agents/{name}``: the same fields, checks and compare
  fields (``expected_approval_mode``, ``expected_kiro_agent``), and its body.
- ``DELETE`` is ``DELETE /api/agents/{name}``: the Bot's memory store stays.
- ``POST .../avatar`` is ``POST /api/agents/{name}/avatar``: it stages a picture
  that a ``PATCH`` with ``avatar: {"kind": "image", "promote": true, "token": ...}``,
  the token the upload answered, then puts in place.

The path names the Bot by its slug, the ``slug`` field of its row in
``GET /v1/crew/owner/bots``. Slugs are lossy, so where two Bots share one the
optional ``member`` query parameter (the row's exact ``name``) picks the Bot.

Who may call: the machine owner. :func:`owner_route` refuses an app credential
``403 owner_only`` and :func:`_host_owner_refusal` refuses a Shared Crew teammate
and a loopback internal caller, both before the body is read. The owner's
``owner_remote`` credential with ``bots:manage`` reads any Bot, and changes or deletes
only the Bots it made (:func:`_not_its_bot`), in the fields of
``crew_api_owner_remote.BOT_FIELDS`` alone.

Where the profile's ``PUT`` ignores a field it does not know, ``PATCH`` answers
``400 invalid_request`` naming it in ``param``: a client that misspells a field
would otherwise get ``200`` and no change. The same holds for a value that still
holds the read's mask but is not the value the read showed, and a ``starters`` list
for a Bot whose read leaves out a masked starter is ``409 starters_masked``.

A ``PATCH`` that can give the Bot more trust (``approval_mode`` ``trust_reads`` or
``trust``, ``worker_conducts`` turned on) has its audit row written before the twin
runs, and the row must land: a change that widens trust is never made unrecorded.

These routes write ``config.json`` alone, and ``config.local.json`` merges over it. So
a ``PATCH``, ``DELETE`` or avatar ``POST`` of a Bot that overlay sets at all is
``409 config_overlay_owned`` before anything is written; the ``GET`` still reads it.

Every write files one SEL row per changed field, with the real caller, the Bot,
the field and its value before and after. The ``/api`` audit middleware records only
the path, and a ``/v1`` request never reaches it.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final

from aiohttp import web
from multidict import CIMultiDict

from kiro_crew.config.unparsed import read_as_defaults
from kiro_crew.dashboard import crew_api_owner_remote
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import Handler, owner_route
from kiro_crew.dashboard.handlers.update_request_keys import (
    REQ_CAPTURE_CHANGES,
    REQ_CHANGES,
    REQ_REFUSE_MASKED_STARTERS,
)
from kiro_crew.dashboard.slot_ownership import bot_rows_unreadable

logger = logging.getLogger(__name__)

#: The fields ``PUT /api/agents/{name}`` reads (``agent_admin/crew_update.py``),
#: less ``memory_store`` and ``provision_memory``, which it always refuses.
PATCH_FIELDS: Final = frozenset(
    {
        "display_name",
        "description",
        "starters",
        "triggers",
        "source",
        "avatar",
        "model",
        "reasoning_effort",
        "worker_model",
        "worker_reasoning_effort",
        "max_workers",
        "worker_conducts",
        "acp_backend",
        "autocompact_pct",
        "workspace",
        "kiro_agent",
        "expected_kiro_agent",
        "approval_mode",
        "expected_approval_mode",
        "session_color",
        "starred",
        "star_order",
        "dashboard_card_send",
        "show_sessions_in_list",
    }
)
#: Each compare field and the field it guards.
_COMPARE_TARGETS: Final = {
    "expected_approval_mode": "approval_mode",
    "expected_kiro_agent": "kiro_agent",
}
#: Compare fields: read by the twin, never stored, so never audited as a change.
_COMPARE_FIELDS: Final = frozenset({"expected_kiro_agent", "expected_approval_mode"})
#: Settings ``PATCH`` writes that the ``GET /api/members`` row leaves out; the read adds them.
_READ_EXTRA_FIELDS: Final = ("acp_backend", "session_color")
#: The ``PATCH`` fields whose roster value is ``_roster_mask`` of the stored one. A
#: masked value in any other field is never one the read showed.
_ROSTER_MASKED_FIELDS: Final = frozenset(
    {
        "display_name",
        "description",
        "triggers",
        "model",
        "reasoning_effort",
        "worker_model",
        "workspace",
        "kiro_agent",
    }
)
#: The request headers that would make the roster answer 304 or gzip its body.
_CONDITIONAL_HEADERS: Final = frozenset({"accept-encoding", "if-none-match", "if-modified-since"})
#: How much of a row's ``resources`` the log keeps (``sel._MAX_ARG_LEN``, with room).
_RESOURCES_CHARS: Final = 480
#: How much of one value an audit row keeps.
_AUDIT_VALUE_CHARS: Final = 160


def _error(
    request: web.Request, status: int, code: str, message: str, param: str | None = None
) -> web.Response:
    response = contract_error(status, code, message, request_id_for(request))
    if param is not None and isinstance(response.body, (bytes, bytearray)):
        body = json.loads(response.body)
        body["error"]["param"] = param
        response.body = json.dumps(body).encode()
    return response


def _load_config() -> Any:
    from kiro_crew.config.loader import KiroCrewConfig

    return KiroCrewConfig.load()


def _unavailable(
    request: web.Request, why: str = "the settings files that name the Bots cannot be read"
) -> web.Response:
    return _error(request, 503, "instance_unavailable", why)


async def _resolve_bot(request: web.Request, cfg: Any = None) -> tuple[str, Any] | web.Response:
    """``(config name, config)`` of the Bot the path names in *cfg* or a new load, or the refusal."""
    from kiro_crew.dashboard.handlers.members import _member_names_for_slug

    slug = request.match_info.get("slug", "")
    try:
        cfg = cfg or await asyncio.to_thread(_load_config)
    except Exception:  # noqa: BLE001 - no Bot is known to be gone
        logger.warning("owner Bot: the settings files were not read", exc_info=True)
        return _unavailable(request)
    # A file that cannot be read loads as defaults: a Bot may be missing, or not be the user's.
    if read_as_defaults(cfg):
        return _unavailable(request)
    names = _member_names_for_slug(cfg, slug)
    member = request.query.get("member")
    if member is not None:
        names = [member] if member in names else []
    # A row that cannot be read is dropped alone: the Bots still listed are answered.
    if not names and bot_rows_unreadable(cfg):
        return _unavailable(request)
    if not names:
        return _error(request, 404, "not_found", "no Bot has this slug", "slug")
    if len(names) > 1:
        return _error(
            request,
            409,
            "ambiguous_slug",
            "several Bots share this slug; name one in the member query parameter",
            "member",
        )
    return names[0], cfg


def remote_fields_error(
    request: web.Request, body: Mapping[str, Any], *, creating: bool
) -> web.Response | None:
    """The refusal of a field the ``owner_remote`` credential may not set, or ``None``."""
    found = crew_api_owner_remote.bot_fields_refusal(body, creating=creating)
    if found is None:
        return None
    status, message, field = found
    code = "insufficient_scope" if status == 403 else "invalid_request"
    return _error(request, status, code, message, field)


async def _not_its_bot(
    request: web.Request, agent: Any, operation: str = "crew_api.owner_bots.write"
) -> web.Response | None:
    """403 when an ``owner_remote`` credential would change a Bot it did not make.

    The twin then holds the Bot to the one read here (:func:`_expect_identity`)."""
    remote = crew_api_owner_remote.admitted(request)
    if remote is None or getattr(agent, "source", "") == crew_api_owner_remote.source_of(remote):
        return None
    await _audit_soon(
        request,
        operation,
        "denied",
        {"bot": request.match_info.get("name") or request.match_info["slug"]},
        error="not-made-by-this-credential",
    )
    return _error(
        request,
        403,
        "insufficient_scope",
        "this credential may do this only with the Bots it made",
        "slug",
    )


def _overlay_record(name: str) -> tuple[bool, Any]:
    """``(sets, entry)``: whether ``config.local.json`` defines the Bot *name*, and how.

    The load merges that overlay over ``config.json``, and the routes here write the
    base file alone: a field the overlay sets keeps the overlay's value after a save,
    a Bot the overlay defines comes back after a delete, and one it alone defines is
    not in the base file to write.
    """
    from kiro_crew.config.loader_locations import overlay_entry

    return overlay_entry("agents", name)


async def _overlay_refusal(request: web.Request, name: str) -> web.Response | None:
    """``409 config_overlay_owned`` when ``config.local.json`` sets the Bot *name* at all."""
    if not (await asyncio.to_thread(_overlay_record, name))[0]:
        return None
    return _error(
        request,
        409,
        "config_overlay_owned",
        "this Bot is set in config.local.json, which overrides what this route writes;"
        " change or remove it there",
    )


def trust_fields(body: Mapping[str, Any]) -> list[str]:
    """The fields of *body* that can give the Bot more trust than it has.

    ``approval_mode`` counts when it names any mode above ``normal``, and
    ``worker_conducts`` when it turns the switch on. Judged from the request alone,
    not from the Bot's current values: another save may land between this check and
    the twin's write, and the record must cover whatever the write then replaces. A
    value the twin will refuse as invalid counts for neither: the twin answers ``400``.
    """
    from kiro_crew.config.sections_agent_fields import MEMBER_APPROVAL_MODES

    out: list[str] = []
    if body.get("approval_mode") in MEMBER_APPROVAL_MODES[1:]:
        out.append("approval_mode")
    if body.get("worker_conducts") is True:
        out.append("worker_conducts")
    return out


def _shown(value: Any) -> str:
    """*value* as one audit string, whole, or its length when it is too long to keep.

    Never cut: a cut through a credential leaves a fragment the log's own redaction
    does not recognize, while a whole value is redacted when the log writes it.
    """
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)
    return text if len(text) <= _AUDIT_VALUE_CHARS else _length_of(text)


def _same_json(left: Any, right: Any) -> bool:
    """Whether *left* and *right* are one JSON value: ``1`` and ``true`` are not."""
    return json.dumps(left, sort_keys=True, default=str) == json.dumps(
        right, sort_keys=True, default=str
    )


def _length_of(text: str) -> str:
    return f"<{len(text)} characters>"


def _audit(
    request: web.Request,
    operation: str,
    outcome: str,
    resources: Mapping[str, Any],
    *,
    error: str = "",
    critical: bool = False,
) -> None:
    from kiro_crew.dashboard.origin import is_proxied_request
    from kiro_crew.sel import sel

    sel().log_api_access(
        caller=str(request.get("user") or "unknown"),
        forwarded=is_proxied_request(request),
        operation=operation,
        outcome=outcome,
        resources=_encoded(resources),
        error=error,
        critical=critical,
    )


async def _audit_soon(
    request: web.Request,
    operation: str,
    outcome: str,
    resources: Mapping[str, Any],
    *,
    error: str = "",
) -> None:
    """:func:`_audit` from the event loop: a direct enqueue while the log is warm.

    A log whose start failed retries it, with file reads, on the first write, so
    that write goes through a thread.
    """
    from kiro_crew.sel import sel_is_warm

    if sel_is_warm():
        _audit(request, operation, outcome, resources, error=error)
        return
    try:
        await asyncio.to_thread(
            functools.partial(_audit, request, operation, outcome, resources, error=error)
        )
    except (OSError, RuntimeError) as exc:
        # The row tells what has happened already, so its loss must not change the answer.
        logger.warning("%s was not recorded: %s", operation, type(exc).__name__)


def _encoded(resources: Mapping[str, Any]) -> str:
    """*resources* as one JSON object that fits the log's line whole.

    ``bot`` and ``field`` come first. While the encoded object is too long, the
    longest strings are replaced by their length, the values before ``bot`` and
    ``field``: escaping can make a short value long, and the log cuts a line at
    :data:`_RESOURCES_CHARS`, which would leave the object unreadable.
    """
    first = {k: resources[k] for k in ("bot", "field") if k in resources}
    record = {**first, **{k: v for k, v in resources.items() if k not in first}}
    limit = _AUDIT_VALUE_CHARS
    while True:
        text = json.dumps(record, ensure_ascii=False)
        if len(text) <= _RESOURCES_CHARS or limit < 1:
            return text
        limit //= 2
        # A legacy name can be hundreds of characters, so ``bot`` and ``field`` give
        # way too once the values alone cannot make room.
        keep = first if limit >= 8 else {}
        record = {k: v if k in keep else _shortened(v, limit) for k, v in record.items()}


def _shortened(value: Any, limit: int) -> Any:
    if isinstance(value, str) and len(value) > limit:
        return _length_of(value)
    if isinstance(value, dict):
        return {k: _shortened(v, limit) for k, v in value.items()}
    return value


async def remote_refusal(
    request: web.Request, name: str, cfg: Any, operation: str
) -> web.Response | None:
    """Why the ``owner_remote`` credential of *request* may not use the Bot *name* of *cfg*
    now: it did not make that Bot (403), or its grant has stopped (401). Both are in the
    security log. ``None`` for the machine owner. No await follows a grant that works, so a
    caller that acts at once acts while it does."""
    remote = crew_api_owner_remote.admitted(request)
    if remote is None:
        return None
    foreign = await _not_its_bot(request, cfg.agents.get(name), operation)
    if foreign is not None:
        return foreign
    if await crew_api_owner_remote.stopped_meanwhile(request):
        await _audit_soon(request, operation, "denied", {"bot": name}, error="token-revoked")
        return _error(request, 401, "token_revoked", "the credential no longer works")
    return None


def _expect_identity(request: web.Request, agent: Any) -> None:
    """Make the twin's write refuse a Bot re-made under the name since it was resolved.

    The twin checks the expectation against the record it holds under its lock and
    answers 409 ``changed_since_apply``. A legacy Bot with no ``member_id`` is armed
    to expect none: every create path gives a new Bot an id, so a Bot re-made under
    the name since the read is refused. For an ``owner_remote`` credential the twin also
    refuses a Bot whose ``source`` is another's by then (:func:`_not_its_bot`).
    """
    from kiro_crew.dashboard.handlers.undo_identity_guard import (
        EXPECT_NO_MEMBER_ID,
        REQ_CARD_UNDO_CREWMATE_EXPECT,
        REQ_CREWMATE_EXPECT_SOURCE,
    )

    member_id = str(getattr(agent, "member_id", "") or "")
    request[REQ_CARD_UNDO_CREWMATE_EXPECT] = member_id or EXPECT_NO_MEMBER_ID
    if (remote := crew_api_owner_remote.admitted(request)) is not None:
        request[REQ_CREWMATE_EXPECT_SOURCE] = crew_api_owner_remote.source_of(remote)


class _GrantStopped(Exception):
    """The grant of the ``owner_remote`` credential ended before its write was made."""


async def run_twin(twin: Handler, request: web.Request) -> web.StreamResponse:
    """*twin*'s answer to a write of a Bot. An ``owner_remote`` credential's write is made
    only while its grant still works: the caller decides how long the body takes, so the
    twin asks again under the lock on the config file, right before it changes it. A grant
    stopped or ended by then is 401 ``token_revoked`` and nothing is saved."""
    remote = crew_api_owner_remote.admitted(request)
    if remote is None:
        return await twin(request)
    from kiro_crew.dashboard import local_authorization as la
    from kiro_crew.dashboard.handlers.undo_identity_guard import REQ_CREWMATE_BEFORE_WRITE

    # Made here, off the loop and before the lock: it reads files, and the check none.
    grants = await asyncio.to_thread(la.gateway_local_authorization)

    def _still_works() -> None:
        if crew_api_owner_remote.stopped(remote, grants):
            raise _GrantStopped

    request[REQ_CREWMATE_BEFORE_WRITE] = _still_works
    try:
        return await twin(request)
    except _GrantStopped:
        return _error(request, 401, "token_revoked", "the credential no longer works")


def _code_of(response: web.StreamResponse) -> Any:
    body = getattr(response, "body", None)
    try:
        return json.loads(body).get("code") if isinstance(body, (bytes, bytearray)) else None
    except (ValueError, AttributeError):
        return None


def _values(agent: Any, fields: list[str]) -> dict[str, Any]:
    return {f: getattr(agent, f, None) for f in fields}


#: How the Global memory line of a change made here names where it came from.
_VIA: Final = "via the Crew API"
#: The /api routes whose memory line a PATCH and a DELETE here write.
_PUT_ROUTE: Final = ("PUT", "/api/agents/{name}")
_DELETE_ROUTE: Final = ("DELETE", "/api/agents/{name}")


async def _memory_before(route: tuple[str, str], name: str, body: Any) -> Any:
    from kiro_crew.dashboard.handlers import change_cards

    return await change_cards._before_value(route, body, {"name": name})


def _memory_line(route: tuple[str, str], name: str, body: Any, before: Any) -> None:
    """The Global memory line the change-card hook writes for the same save on /api.

    The hook reads a route by its method and template, and this route's method and
    path parameter differ from its twin's, so the line is written here.
    """
    from kiro_crew.dashboard.handlers import change_cards

    change_cards._record_memory(route, {"name": name}, body, before, _VIA)


#: One route's own work, run after the Bot is resolved: (request, twin, name, config).
Step = Callable[[web.Request, Handler, str, Any], Awaitable[web.StreamResponse]]


def _bot_twin(twin: Handler, operation: str, step: Step, *, audit_required: bool = True) -> Handler:
    """The Owner twin of *twin*, for the Bot the path names, run through *step*.

    The machine owner alone; the Bot's config name goes in ``match_info["name"]``,
    where *twin* reads it. *audit_required*: see :func:`audit_gated`.
    """

    async def _served(request: web.Request) -> web.StreamResponse:
        if (denied := await _host_owner_refusal(request, operation)) is not None:
            return denied
        from kiro_crew.dashboard.origin import mark_audit_claimed

        mark_audit_claimed(request)
        resolved = await _resolve_bot(request)
        if isinstance(resolved, web.Response):
            return resolved
        name, cfg = resolved
        request.match_info["name"] = name
        return await step(request, twin, name, cfg)

    return audit_gated(owner_route(_served, operation), twin, required=audit_required)


def audit_gated(gated: Handler, twin: Handler, *, required: bool = True) -> Handler:
    """*gated*, answered ``503 audit_unavailable`` while the audit log cannot start.

    With *required* false it is served all the same, unrecorded: only for a route that
    takes something away, which the owner must always be able to do, or for the read that
    removal needs first. Who may call it is still *gated*'s to judge.
    """

    async def _logged(request: web.Request) -> web.StreamResponse:
        from kiro_crew.sel import sel, sel_is_warm

        if not sel_is_warm():
            # The owner gate audits a refusal, and the twin its writes, from the event
            # loop, and a log whose start failed retries it, with file reads, on that
            # write; start it here off the loop.
            try:
                await asyncio.to_thread(sel)
            except (OSError, RuntimeError):
                pass
        if required and not sel_is_warm():
            # Still cold: the gate and the twin would retry the start on the loop, and
            # neither a refusal nor an Owner change may go unrecorded. So every caller,
            # one the gate would refuse included, gets 503.
            return _error(request, 503, "audit_unavailable", "the audit log is not available")
        return await gated(request)

    # Names its twin without taking the twin's name and module, which belong to the
    # dashboard route alone.
    _logged.__wrapped__ = twin  # type: ignore[attr-defined]
    return _logged


# ── the four routes ───────────────────────────────────────────────────────────

READ_OPERATION: Final = "crew_api.owner_bots.resolve"
UPDATE_OPERATION: Final = "crew_api.owner_bots.update"
DELETE_OPERATION: Final = "crew_api.owner_bots.delete"
AVATAR_OPERATION: Final = "crew_api.owner_bots.avatar"


async def _read(request: web.Request, twin: Handler, name: str, cfg: Any) -> web.StreamResponse:
    """The Bot's row of the ``GET /api/members`` roster, with ``acp_backend`` and
    ``session_color``, which the roster row leaves out."""
    # The roster answers 304 to a matching If-None-Match and gzips a large body; this
    # route reads the rows itself, so it asks for neither.
    headers = CIMultiDict(
        (k, v) for k, v in request.headers.items() if k.lower() not in _CONDITIONAL_HEADERS
    )
    from kiro_crew.dashboard.origin import trusted_front_peer

    response = await twin(request.clone(headers=headers, **trusted_front_peer(request)))
    if response.status >= 400 or not isinstance(response, web.Response):
        return response
    roster = json.loads(response.body) if isinstance(response.body, (bytes, bytearray)) else {}
    slug = request.match_info["slug"]
    row = next(
        (r for r in roster.get("members", []) if r.get("slug") == slug and r.get("name") == name),
        None,
    )
    if row is None:
        return _error(request, 404, "not_found", "no Bot has this slug", "slug")
    # The roster row leaves out two settings PATCH writes; masked as the roster
    # masks its other record values.
    agent = cfg.agents[name]
    for field in _READ_EXTRA_FIELDS:
        row[field] = _read_value(agent, field)
    # The roster bounds ``source`` to a display category; PATCH stores what it is
    # sent, so a read-modify-write must get the stored value back or it would
    # rewrite an app Bot's source to the category.
    row["source"] = _read_value(agent, "source")
    if _starters_hidden(agent):
        # The roster leaves a masked starter out, and PATCH replaces the whole list,
        # so the shown list is not the stored one: a client that sent it back would
        # delete the starter it never saw.
        row.pop("starters", None)
        row["starters_masked"] = True
    return web.json_response(row)


def _starters_hidden(agent: Any) -> bool:
    """Does the Bot store a starter the roster leaves out, as ``members_roster`` does?"""
    from kiro_crew.dashboard.handlers.agents import _roster_mask

    return any(_roster_mask(s) != s for s in getattr(agent, "starters", None) or [])


def _read_value(agent: Any, field: str) -> Any:
    """*field* of the Bot as the read shows it, or ``None`` where the read shows no mask."""
    from kiro_crew.dashboard.handlers.agents import _roster_avatar, _roster_mask

    if field == "avatar":
        return _roster_avatar(getattr(agent, "avatar", {}))
    if field in _READ_EXTRA_FIELDS or field == "source":
        return _roster_mask(str(getattr(agent, field, "") or ""))
    if field in _ROSTER_MASKED_FIELDS:
        return _roster_mask(getattr(agent, field, None))
    return None


async def _update(request: web.Request, twin: Handler, name: str, cfg: Any) -> web.StreamResponse:
    """``PUT /api/agents/{name}``, after the field and trust checks, audited per field."""
    if (foreign := await _not_its_bot(request, cfg.agents[name])) is not None:
        return foreign
    if (owned := await _overlay_refusal(request, name)) is not None:
        return owned
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError, LookupError, RecursionError):
        # LookupError: a charset in Content-Type that Python does not know.
        # RecursionError: JSON nested deeper than the decoder can go.
        return _error(request, 400, "invalid_request", "the body is not JSON")
    if not isinstance(body, dict):
        return _error(request, 400, "invalid_request", "the body must be a JSON object")
    if (
        crew_api_owner_remote.admitted(request) is not None
        and (refused := remote_fields_error(request, body, creating=False)) is not None
    ):
        return refused
    unknown = sorted(k for k in body if k not in PATCH_FIELDS)
    if unknown:
        return _error(
            request, 400, "invalid_request", f"unknown field {unknown[0]!r}", str(unknown[0])
        )
    from kiro_crew.dashboard.handlers.agents import _carries_mask

    try:
        # The C recursion limit bounds the decoder and the Python one bounds the mask
        # walks, so a body that decoded can still overflow them; the checks keep order.
        for compare, target in _COMPARE_TARGETS.items():
            # The twin drops a masked value and reads a null compare as none, so either
            # would turn a compare-and-set into a plain write.
            if compare in body and (
                not isinstance(body[compare], str)
                or _carries_mask(body[compare])
                or _carries_mask(body.get(target))
            ):
                return _error(
                    request,
                    400,
                    "invalid_request",
                    f"{compare} and {target} must be plain strings, not masked values",
                    compare,
                )
        if isinstance(body.get("workspace"), str) and not body["workspace"].strip():
            # The twin keeps the current workspace for a blank one.
            return _error(
                request, 400, "invalid_request", "workspace must name a workspace", "workspace"
            )
        if "expected_approval_mode" in body and "approval_mode" not in body:
            # The twin compares the mode only on a save that sets one.
            return _error(
                request,
                400,
                "invalid_request",
                "expected_approval_mode is compared only beside approval_mode",
                "expected_approval_mode",
            )
        if "expected_kiro_agent" in body and set(body) != {"kiro_agent", "expected_kiro_agent"}:
            # The twin compares the template only on a save that moves the template alone.
            return _error(
                request,
                400,
                "invalid_request",
                "expected_kiro_agent is compared only when kiro_agent is the one field changed",
                "expected_kiro_agent",
            )
        if "model" in body and not isinstance(body["model"], str):
            # The twin stores any model that is not a string, null included, as "follow
            # the default", which would clear a pin with 200.
            return _error(request, 400, "invalid_request", "model must be a string", "model")
        if "starters" in body and not isinstance(body["starters"], list):
            # The twin keeps the saved list for any other value and answers 200.
            return _error(request, 400, "invalid_request", "starters must be a list", "starters")
        if "avatar" in body and body["avatar"] is None:
            # The reset is {}: a typed client leaves a null avatar out, so a null here
            # must not be read as a reset the client cannot also send.
            return _error(request, 400, "invalid_request", "avatar must not be null", "avatar")
        agent = cfg.agents[name]
        for field in sorted(body):
            # The twin drops a value that still holds the mask and answers 200. That is
            # right for the value the read showed, sent back unchanged; an edit of it
            # would be lost without a word.
            if _carries_mask(body[field]) and body[field] != _read_value(agent, field):
                return _error(
                    request,
                    400,
                    "invalid_request",
                    f"{field} still holds the mask the read shows in place of its value;"
                    " send the new value whole",
                    field,
                )
    except RecursionError:
        return _error(request, 400, "invalid_request", "the body is nested too deeply")
    # Only the machine owner reaches a trust change: an ``owner_remote`` credential may
    # set approval_mode to normal alone (:func:`remote_fields_error`).
    widened = trust_fields(body)
    fields = sorted(k for k in body if k not in _COMPARE_FIELDS)
    if widened:
        before = _values(agent, widened)
        # Fail closed: a change that gives the Bot more trust is recorded before it
        # is made, and is not made when the record cannot be written.
        record = functools.partial(
            _audit,
            request,
            UPDATE_OPERATION,
            "requested",
            {
                "bot": name,
                "trust": widened,
                "before": {f: _shown(before[f]) for f in widened},
                "after": {f: _shown(body[f]) for f in widened},
            },
            critical=True,
        )
        try:
            await asyncio.to_thread(record)
        except (OSError, RuntimeError):
            # RuntimeError: the log cannot sign a row (a damaged key, SelHmacKeyTooShort).
            return _error(request, 503, "audit_unavailable", "the change could not be recorded")
    _expect_identity(request, agent)
    request[REQ_REFUSE_MASKED_STARTERS] = True
    request[REQ_CAPTURE_CHANGES] = True
    memory_before = await _memory_before(_PUT_ROUTE, name, body)
    response = await run_twin(twin, request)
    if response.status == 409 and _code_of(response) == "starters_masked":
        # The twin's flat error drops param; answer with it.
        response = _error(
            request,
            409,
            "starters_masked",
            "the saved starters include one this API cannot show; a list sent here would delete it",
            "starters",
        )
    if response.status >= 400:
        await _audit_soon(
            request,
            UPDATE_OPERATION,
            "error",
            {"bot": name, "fields": fields},
            error=f"status={response.status}",
        )
        return response
    _memory_line(_PUT_ROUTE, name, body, memory_before)
    # What the save replaced and stored, as the twin read them under the lock that
    # committed it: a write landing before that lock or after it changes neither.
    changes = request.get(REQ_CHANGES) or {}
    for field in sorted(changes):
        replaced, stored = changes[field]
        if _same_json(replaced, stored):
            continue
        await _audit_soon(
            request,
            UPDATE_OPERATION,
            "ok",
            {
                "bot": name,
                "field": field,
                "before": _shown(replaced),
                "after": _shown(stored),
            },
        )
    return response


async def _delete(request: web.Request, twin: Handler, name: str, cfg: Any) -> web.StreamResponse:
    """``DELETE /api/agents/{name}``, audited with the name the Bot was shown under."""
    if (foreign := await _not_its_bot(request, cfg.agents[name])) is not None:
        return foreign
    if (owned := await _overlay_refusal(request, name)) is not None:
        return owned
    agent = cfg.agents[name]
    shown = str(getattr(agent, "display_name", "") or "")
    _expect_identity(request, agent)
    memory_before = await _memory_before(_DELETE_ROUTE, name, None)
    response = await run_twin(twin, request)
    ok = response.status < 400
    if ok:
        _memory_line(_DELETE_ROUTE, name, None, memory_before)
    await _audit_soon(
        request,
        DELETE_OPERATION,
        "ok" if ok else "error",
        {"bot": name, "field": "bot", "before": _shown(shown or name), "after": ""},
        error="" if ok else f"status={response.status}",
    )
    return response


async def _avatar(request: web.Request, twin: Handler, name: str, cfg: Any) -> web.StreamResponse:
    """``POST /api/agents/{name}/avatar``: stages the picture, audited as staged."""
    if (owned := await _overlay_refusal(request, name)) is not None:
        return owned
    _expect_identity(request, cfg.agents[name])
    response = await twin(request)
    ok = response.status < 400
    await _audit_soon(
        request,
        AVATAR_OPERATION,
        "ok" if ok else "error",
        {"bot": name, "field": "avatar", "before": "", "after": "staged"},
        error="" if ok else f"status={response.status}",
    )
    return response


def read_route(twin: Handler) -> Handler:
    """``GET /v1/crew/owner/bots/{slug}``, the twin of ``GET /api/members``."""
    return _bot_twin(twin, READ_OPERATION, _read)


def update_route(twin: Handler) -> Handler:
    """``PATCH /v1/crew/owner/bots/{slug}``, the twin of ``PUT /api/agents/{name}``."""
    return _bot_twin(twin, UPDATE_OPERATION, _update)


def delete_route(twin: Handler) -> Handler:
    """``DELETE /v1/crew/owner/bots/{slug}``, the twin of ``DELETE /api/agents/{name}``."""
    return _bot_twin(twin, DELETE_OPERATION, _delete)


def avatar_route(twin: Handler) -> Handler:
    """``POST /v1/crew/owner/bots/{slug}/avatar``, the twin of ``POST /api/agents/{name}/avatar``."""
    return _bot_twin(twin, AVATAR_OPERATION, _avatar)
