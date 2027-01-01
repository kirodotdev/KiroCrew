"""``PUT /v1/crew/owner/bots/{slug}``: the owner registers a Bot by name, idempotently.

An owner automating a headless gateway starts it with a script that makes sure each
Bot it needs is there. The script runs on every start, so the call must be safe to
repeat: it creates the Bot the first time and writes nothing after that.

- No Bot has the name: the route runs ``POST /api/agents``, the dashboard's own
  create, with ``name`` set to the path value, and answers ``201`` with
  ``created: true`` and the new Bot's ``slug``. Memory, workspace and identity are
  made exactly as a Bot made in the dashboard.
- A Bot has it: nothing is written. ``200`` with ``created: false``, ``name`` and
  ``slug``. A Bot the owner or the Bot itself changed since is never put back:
  ``PATCH`` is the explicit way to change it.

The path value names the Bot by its config name or by its slug, the ``slug`` field
of its row in ``GET /v1/crew/owner/bots``: a Bot whose slug took a suffix (a kept
memory store held the plain one) is still found by the name it was registered under.
A path value that names one Bot by slug and another by config name is ``409``.

Who may call: the machine owner, as on the other Owner Bot routes, and the owner's
``owner_remote`` credential with ``bots:manage``, which sets the fields of
``crew_api_owner_remote.BOT_FIELDS`` alone and is recorded as the Bot's ``source``. A request
that opens the Bot in a mode above ``normal`` (one it sets, or the mode an unset
``approval_mode`` resolves to) has its audit row written before the create runs, and
the create does not run when that row cannot be written.
"""

from __future__ import annotations

import asyncio
import functools
import json
from typing import Any, Final

from aiohttp import web

from kiro_crew.change_card_catalog_kinds import DEFAULT_CREWMATE_TEMPLATE
from kiro_crew.dashboard import crew_api_owner_remote
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import Handler, owner_route
from kiro_crew.dashboard.crew_api_owner_bot_config import (
    _audit,
    _audit_soon,
    _code_of,
    _error,
    _load_config,
    _memory_before,
    _memory_line,
    _shown,
    audit_gated,
    remote_fields_error,
    run_twin,
    trust_fields,
)

REGISTER_OPERATION: Final = "crew_api.owner_bots.register"

#: The ``POST /api/agents`` fields a register may set. ``kiro_agent`` is required,
#: as on that route. Left out: ``name`` (the path names the Bot), ``avatar`` (a
#: picture is staged after the Bot exists), the memory fields (a new Bot gets its
#: own) and ``imported`` / ``request_id`` (the path value is the idempotency key).
REGISTER_FIELDS: Final = frozenset(
    {
        "kiro_agent",
        "model",
        "reasoning_effort",
        "approval_mode",
        "display_name",
        "description",
        "triggers",
        "source",
        "workspace",
        "session_color",
    }
)
_BODY_MAX: Final = 64 * 1024
#: The /api route whose Global memory line a create here writes.
_CREATE_ROUTE: Final = ("POST", "/api/agents")


def _existing(cfg: Any, value: str) -> list[str]:
    """Config names of the Bots *value* names, by slug and by exact config name.

    A name the slug lookup skips as not addressable is skipped here too: the other
    Owner Bot routes answer ``404`` for it.
    """
    from kiro_crew.dashboard.handlers.members import (
        _member_name_is_addressable,
        _member_names_for_slug,
    )

    names = list(_member_names_for_slug(cfg, value))
    if value in cfg.agents and value not in names and _member_name_is_addressable(value):
        names.append(value)
    return names


def _unchanged(request: web.Request, cfg: Any, name: str) -> web.Response:
    from kiro_crew.members import member_slug

    try:
        slug = member_slug(name, cfg)
    except ValueError:
        # A hand-edited member_id that is not a slug: say so, and leave the record be.
        return _error(
            request,
            409,
            "invalid_member_id",
            "this Bot's stored member id is not a valid slug",
            "name",
        )
    return web.json_response({"created": False, "name": name, "slug": slug})


def _created(response: web.StreamResponse, value: str) -> web.StreamResponse:
    """The ``201`` built from the create handler's own answer, else that answer."""
    from kiro_crew.members import slug_for_name, validate_slug

    try:
        made = json.loads(getattr(response, "body", b"") or b"")
    except (TypeError, ValueError):
        return response
    if not isinstance(made, dict):
        return response
    name = made["name"] if isinstance(made.get("name"), str) else value
    member_id = made["member_id"] if isinstance(made.get("member_id"), str) else ""
    try:
        slug = validate_slug(member_id) if member_id else slug_for_name(name)
    except ValueError:
        # The Bot is made: a member id that is not a slug must not turn that into a 500.
        slug = slug_for_name(name)
    out: dict[str, Any] = {"created": True, "name": name, "slug": slug}
    if member_id:
        out["member_id"] = member_id
    if isinstance(made.get("warnings"), list):
        out["warnings"] = made["warnings"]
    return web.json_response(out, status=201)


async def _register(request: web.Request, twin: Handler) -> web.StreamResponse:
    from kiro_crew.config.sections_agent_fields import MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE
    from kiro_crew.dashboard.handlers._shared import read_capped_body
    from kiro_crew.dashboard.handlers.change_cards import _replay_payload
    from kiro_crew.dashboard.origin import trusted_front_peer
    from kiro_crew.members import is_crew_id

    value = request.match_info.get("slug", "")
    # Made before the body is read: aiohttp clones only a request whose body is unread.
    template = request.clone(**trusted_front_peer(request))
    # The cap holds whether or not the body declares a Content-Length.
    raw = await read_capped_body(request, _BODY_MAX)
    if raw is None:
        return _error(request, 400, "invalid_request", "the body is too large")
    try:
        body = json.loads(raw.decode(request.charset or "utf-8"))
    except (ValueError, UnicodeDecodeError, LookupError, RecursionError):
        return _error(request, 400, "invalid_request", "the body is not JSON")
    if not isinstance(body, dict):
        return _error(request, 400, "invalid_request", "the body must be a JSON object")
    if await crew_api_owner_remote.stopped_meanwhile(request):
        return _error(request, 401, "token_revoked", "the credential no longer works")
    remote = crew_api_owner_remote.admitted(request)
    if remote is not None:
        if (refused := remote_fields_error(request, body, creating=True)) is not None:
            return refused
        # What the credential may not choose: the standard template, and who made the Bot.
        body = {
            **body,
            "kiro_agent": DEFAULT_CREWMATE_TEMPLATE,
            "source": crew_api_owner_remote.source_of(remote),
        }
    unknown = sorted(k for k in body if k not in REGISTER_FIELDS)
    if unknown:
        return _error(
            request, 400, "invalid_request", f"unknown field {unknown[0]!r}", str(unknown[0])
        )
    if "model" in body and not isinstance(body["model"], str):
        return _error(request, 400, "invalid_request", "model must be a string", "model")

    cfg = await asyncio.to_thread(_load_config)
    names = _existing(cfg, value)
    if len(names) > 1:
        return _error(request, 409, "ambiguous_slug", "several Bots share this slug", "name")
    if names:
        return _unchanged(request, cfg, names[0])
    if not is_crew_id(value):
        # The create would key a free-form name under a derived id, so a repeat of
        # this call could never find the Bot it made by the same path.
        return _error(
            request,
            400,
            "invalid_request",
            "the name must be a Bot id: 1-64 letters, digits, '-' or '_'",
            "name",
        )

    # Judged on the mode the Bot opens in: an unset approval_mode resolves to the
    # effective default. What is sent to the create is left as the caller wrote it.
    effective = {
        **body,
        "approval_mode": body.get("approval_mode") or MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE,
    }
    widened = trust_fields(effective)
    if widened:
        record = functools.partial(
            _audit,
            request,
            REGISTER_OPERATION,
            "requested",
            {"bot": value, "trust": widened, "after": {f: _shown(effective[f]) for f in widened}},
            critical=True,
        )
        try:
            await asyncio.to_thread(record)
        except (OSError, RuntimeError):
            return _error(request, 503, "audit_unavailable", "the change could not be recorded")

    sent = {**body, "name": value}
    raw = json.dumps(sent).encode()
    sub = template.clone(
        method="POST",
        headers={
            **{k: v for k, v in template.headers.items() if k.lower() != "content-length"},
            "Content-Type": "application/json",
            "Content-Length": str(len(raw)),
        },
        **trusted_front_peer(template),
    )
    _replay_payload(sub, raw)
    memory_before = await _memory_before(_CREATE_ROUTE, value, sent)
    response = await run_twin(twin, sub)
    if response.status == 409 and _code_of(response) == "agent_exists":
        # Another register of the same name landed first: answer as its repeat would.
        cfg = await asyncio.to_thread(_load_config)
        if value in _existing(cfg, value):
            return _unchanged(request, cfg, value)
    ok = response.status < 400
    await _audit_soon(
        request,
        REGISTER_OPERATION,
        "ok" if ok else "error",
        {"bot": value, "field": "bot", "before": "", "after": value},
        error="" if ok else f"status={response.status}",
    )
    if not ok:
        return response
    _memory_line(_CREATE_ROUTE, value, sent, memory_before)
    return _created(response, value)


def register_route(twin: Handler) -> Handler:
    """``PUT /v1/crew/owner/bots/{slug}``, run through the twin ``POST /api/agents``."""

    async def _served(request: web.Request) -> web.StreamResponse:
        if (denied := await _host_owner_refusal(request, REGISTER_OPERATION)) is not None:
            return denied
        from kiro_crew.dashboard.origin import mark_audit_claimed

        mark_audit_claimed(request)
        return await _register(request, twin)

    return audit_gated(owner_route(_served, REGISTER_OPERATION), twin)
