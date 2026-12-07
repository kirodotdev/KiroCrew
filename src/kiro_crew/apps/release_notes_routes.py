"""The owner's routes for app release notes (``contributes.releaseNotes``).

``GET /api/release-notes/apps``
    The unseen sections of each enabled, unmuted app that declares the point
    (``release_notes.unseen_listing``), and ``baselinePending``: the apps the
    dashboard must baseline. Reads only.

``GET /api/release-notes/apps/{name}``
    One app's ``{declared, baselined, introduced, muted}``, for the switch on its
    Permissions card. Never on the app's own row, which its token can read.

``POST /api/release-notes/apps/{name}/seen``
    ``{"keys": [...]}`` marks those keys seen, sets ``introduced`` and prunes the
    seen set to the file's current sections. ``{"baseline": true}`` records every
    current key if the app is not baselined yet, and otherwise changes nothing.

``POST /api/release-notes/apps/{name}/mute``
    ``{"muted": bool}``. Muting or unmuting also sets ``introduced``.

The routes sit outside ``/api/apps/{name}/`` on purpose: ``_app_owns_path`` gives an
app's token every path under its own namespace, which would let an app mark its own
notes seen or unmute itself. All three, the read included, are the owner's dashboard
only, because the seen state and the mute are the owner's: 403 for any app token
(whatever its ``permissions.api`` patterns say), for an internal caller (an agent's
MCP tools, kiro-cli) and for any session the owner gate does not admit. Every
refusal leaves one Security Event Log row.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from aiohttp import web

from kiro_crew.apps.execution import APP_NAME_RE
from kiro_crew.apps.release_notes_parse import MAX_SECTIONS
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: A seen post names at most every parsed section, each a capped heading plus a hash.
MAX_BODY_BYTES = 128 * 1024
_MAX_KEY_CHARS = 1024

_READ_OPERATION = "apps.release_notes.read"
_STATE_OPERATION = "apps.release_notes.read_state"
_SEEN_OPERATION = "apps.release_notes.mark_seen"
_MUTE_OPERATION = "apps.release_notes.mute"


def _audit(
    request: web.Request, operation: str, outcome: str, resources: str, error: str = ""
) -> None:
    try:
        sel().log_api_access(
            caller=str(request.get("app") or request.get("user") or "unknown"),
            operation=operation,
            outcome=outcome,
            source="app_routes",
            resources=resources,
            error=error,
        )
    except Exception:  # pragma: no cover - audit must never change the outcome
        logger.debug("SEL audit for app release notes failed", exc_info=True)


def _refused(code: str, error: str, status: int) -> web.Response:
    return web.json_response({"code": code, "error": error}, status=status)


async def _owner_refusal(request: web.Request, operation: str) -> web.Response | None:
    """A 403 unless the caller is the owner's own dashboard session."""
    if request.get("app"):
        _audit(request, operation, "denied", request.path, "app token")
        return _refused("app_token_forbidden", "only the owner may see or change this", 403)
    if request.get("internal_auth") is True:
        _audit(request, operation, "denied", request.path, "internal caller")
        return _refused("dashboard_session_required", "only the owner may see or change this", 403)
    from kiro_crew.dashboard.handlers._shared import (  # noqa: PLC0415
        require_owner_dashboard_request,
    )

    return await require_owner_dashboard_request(request, operation)


async def _json_object(request: web.Request) -> dict[str, Any] | None:
    if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
        return None
    try:
        # The whole body, bounded by the server's ``client_max_size``; a chunked body
        # carries no length to refuse it by up front.
        raw = await request.read()
        if len(raw) > MAX_BODY_BYTES:
            return None
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, web.HTTPRequestEntityTooLarge):
        return None
    return payload if isinstance(payload, dict) else None


def _current_keys(name: str) -> tuple[bool, list[str] | None]:
    """``(declares the point, the file's current keys or None)`` for installed *name*.

    ``(False, None)`` when the app is not installed or declares no notes.
    """
    from kiro_crew.apps.manager import get_app_manifest  # noqa: PLC0415
    from kiro_crew.apps.release_notes import declared_file  # noqa: PLC0415
    from kiro_crew.apps.release_notes_read import read_sections  # noqa: PLC0415

    rel_file = declared_file(get_app_manifest(name))
    if not rel_file:
        return False, None
    sections = read_sections(name, rel_file)
    return True, None if sections is None else [s.key for s in sections]


async def handle_list_release_notes(request: web.Request) -> web.Response:
    """``GET /api/release-notes/apps``: every app's unseen notes."""
    denied = await _owner_refusal(request, _READ_OPERATION)
    if denied is not None:
        return denied
    from kiro_crew.apps.release_notes import unseen_listing  # noqa: PLC0415

    return web.json_response(await asyncio.to_thread(unseen_listing))


async def handle_app_state(request: web.Request) -> web.Response:
    """``GET /api/release-notes/apps/{name}``: one app's switch and seen flags."""
    denied = await _owner_refusal(request, _STATE_OPERATION)
    if denied is not None:
        return denied
    from kiro_crew.apps import release_notes_state  # noqa: PLC0415
    from kiro_crew.apps.manager import get_app_manifest  # noqa: PLC0415
    from kiro_crew.apps.release_notes import declared_file  # noqa: PLC0415

    name = request.match_info["name"]
    if not APP_NAME_RE.fullmatch(name):
        return _refused("app_not_installed", "app is not installed", 404)
    if not await asyncio.to_thread(lambda: bool(declared_file(get_app_manifest(name)))):
        return _refused("release_notes_not_declared", "the app declares no release notes", 404)
    entry = await asyncio.to_thread(release_notes_state.read_app, name)
    return web.json_response(
        {"declared": True, **(entry or release_notes_state.AppNotesState()).to_dict()}
    )


def _parse_seen(payload: dict[str, Any]) -> tuple[str, list[str]] | str:
    """``("baseline", [])`` or ``("keys", keys)``, or the refusal message."""
    if set(payload) == {"baseline"}:
        return ("baseline", []) if payload["baseline"] is True else "baseline must be true"
    if set(payload) != {"keys"}:
        return 'the body is {"keys": [...]} or {"baseline": true}'
    keys = payload["keys"]
    if not isinstance(keys, list) or len(keys) > MAX_SECTIONS:
        return f"keys must be an array of at most {MAX_SECTIONS} strings"
    if not all(isinstance(k, str) and 0 < len(k) <= _MAX_KEY_CHARS for k in keys):
        return f"each key must be a non-empty string of at most {_MAX_KEY_CHARS} characters"
    return "keys", keys


async def handle_mark_seen(request: web.Request) -> web.Response:
    """``POST /api/release-notes/apps/{name}/seen``: keys seen, or the first-sight baseline."""
    denied = await _owner_refusal(request, _SEEN_OPERATION)
    if denied is not None:
        return denied
    from kiro_crew.apps import release_notes_state  # noqa: PLC0415

    name = request.match_info["name"]
    resources = f"name={name!r}"
    if not APP_NAME_RE.fullmatch(name):
        return _refused("app_not_installed", "app is not installed", 404)
    payload = await _json_object(request)
    parsed = _parse_seen(payload) if payload is not None else "the body must be a JSON object"
    if isinstance(parsed, str):
        _audit(request, _SEEN_OPERATION, "denied", resources, "bad_request")
        return _refused("bad_request", parsed, 400)
    kind, keys = parsed
    declared, current = await asyncio.to_thread(_current_keys, name)
    if not declared:
        return _refused("release_notes_not_declared", "the app declares no release notes", 404)
    try:
        if kind == "baseline":
            if current is None:
                # No readable file yet: nothing to baseline, and its first readable
                # file is its first sight.
                entry = await asyncio.to_thread(release_notes_state.read_app, name)
            else:
                entry = await asyncio.to_thread(release_notes_state.baseline, name, current)
        else:
            entry = await asyncio.to_thread(release_notes_state.mark_seen, name, keys, current)
    except (OSError, ValueError):
        logger.warning("could not record seen release notes for %s", name, exc_info=True)
        return _refused("release_notes_not_saved", "the seen state was not saved", 500)
    body = (entry or release_notes_state.AppNotesState()).to_dict()
    return web.json_response(body)


async def handle_mute(request: web.Request) -> web.Response:
    """``POST /api/release-notes/apps/{name}/mute``: the owner's per-app switch."""
    denied = await _owner_refusal(request, _MUTE_OPERATION)
    if denied is not None:
        return denied
    from kiro_crew.apps import release_notes_state  # noqa: PLC0415

    name = request.match_info["name"]
    resources = f"name={name!r}"
    if not APP_NAME_RE.fullmatch(name):
        return _refused("app_not_installed", "app is not installed", 404)
    payload = await _json_object(request)
    if payload is None or set(payload) != {"muted"} or not isinstance(payload["muted"], bool):
        _audit(request, _MUTE_OPERATION, "denied", resources, "bad_request")
        return _refused("bad_request", 'the body is {"muted": true|false}', 400)
    declared, current = await asyncio.to_thread(_current_keys, name)
    if not declared:
        return _refused("release_notes_not_declared", "the app declares no release notes", 404)
    try:
        entry = await asyncio.to_thread(
            release_notes_state.set_muted, name, payload["muted"], current
        )
    except (OSError, ValueError):
        logger.warning("could not record the release-notes switch for %s", name, exc_info=True)
        return _refused("release_notes_not_saved", "the switch was not saved", 500)
    return web.json_response(entry.to_dict())


def register_release_notes_routes(app: web.Application) -> None:
    app.router.add_get("/api/release-notes/apps", handle_list_release_notes)
    app.router.add_get("/api/release-notes/apps/{name}", handle_app_state)
    app.router.add_post("/api/release-notes/apps/{name}/seen", handle_mark_seen)
    app.router.add_post("/api/release-notes/apps/{name}/mute", handle_mute)


__all__ = [
    "handle_app_state",
    "handle_list_release_notes",
    "handle_mark_seen",
    "handle_mute",
    "register_release_notes_routes",
]
