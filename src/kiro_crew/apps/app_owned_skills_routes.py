"""``/api/apps/{name}/skills``: an app manages the skills it writes for the person.

Mounted for every app, since ``skills`` is a core segment of each app's namespace; only
an app that declares ``permissions.skills: "own"`` gets past the grant check. The store
and its rules are :mod:`kiro_crew.apps.app_owned_skills`.

* ``GET    /api/apps/{name}/skills`` lists the app's skills.
* ``POST   /api/apps/{name}/skills`` ``{slug, content}`` stages a new skill.
* ``PUT    /api/apps/{name}/skills/{slug}`` ``{content, base_hash}`` stages a changed
  body (409 ``hash_mismatch`` when ``base_hash`` is not the current head).
* ``POST   /api/apps/{name}/skills/{slug}/enabled`` ``{enabled}`` turns an approved
  skill on or off.
* ``DELETE /api/apps/{name}/skills/{slug}`` removes it.

One caller is admitted: an app token whose verified claim is exactly ``{name}``. A
dashboard session, the internal secret, and another app's token that declared the path
in ``permissions.api`` get 404, so the route names nothing to them; another app's token
that did not declare it is refused 403 ``app_permission_not_declared`` by the scope gate
before it gets here. The owner manages these skills through the skills page and its
pending queue. The app is then refused 403 ``skills_permission_required``
unless its live manifest declares the permission and the owner's enable stands.

The path sits in the app's own namespace (``token_auth_app_scope._app_owns_path``), so
the app declares no ``permissions.api`` entry; ``skills`` is a core segment of that
namespace (``manifest.CORE_APP_ROUTE_SEGMENTS``). Every decision writes one SEL row.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable

from aiohttp import web

from kiro_crew.apps import app_owned_skills as store_mod

logger = logging.getLogger(__name__)

#: The request key a handler sets once it knows a slug the path does not carry.
_AUDIT_SLUG_KEY = "app_owned_skill_slug"

#: The SEL operation prefix of every decision these routes record.
OPERATION_PREFIX = "apps.skills"

#: The largest request body accepted. JSON may spell any one-byte character as the
#: 6 bytes of ``\\uXXXX`` (an HTML-safe encoder does for ``<``, ``>`` and ``&``), so an
#: in-cap body may arrive six times its UTF-8 size; the content cap itself is :func:`store_mod.validate_content`'s.
_MAX_BODY_BYTES = store_mod.MAX_CONTENT_BYTES * 6 + 4096

_GRANT_REFUSED_MESSAGE = 'This app needs permissions.skills: "own" and the owner\'s approval.'


def _app_claim(request: web.Request) -> str:
    from kiro_crew.dashboard.handlers.artifacts import creating_app  # noqa: PLC0415

    return creating_app(request)


def _audit(app: str, operation: str, outcome: str, slug: str = "", error: str = "") -> None:
    """One SEL row; the slug only when it is one, never other caller text."""
    try:
        from kiro_crew.sel import sel  # noqa: PLC0415

        shown = slug if store_mod.SLUG_RE.fullmatch(slug or "") else ("<invalid>" if slug else "")
        sel().log_api_access(
            caller=f"app:{app}" if app else "unknown",
            operation=f"{OPERATION_PREFIX}.{operation}",
            outcome=outcome,
            source="apps",
            resources=f"slug={shown}" if shown else "",
            error=error,
        )
    except Exception:  # noqa: BLE001 - the audit never changes the outcome
        logger.debug("app skill audit failed", exc_info=True)


def _refused(code: str, error: str, status: int) -> web.Response:
    return web.json_response({"code": code, "error": error}, status=status)


async def _read_json(request: web.Request) -> dict[str, Any]:
    from kiro_crew.dashboard.handlers._shared import read_capped_body  # noqa: PLC0415

    raw = await read_capped_body(request, _MAX_BODY_BYTES)
    if raw is None:
        raise store_mod.AppSkillError("content_too_large", 413, "the request body is too large")
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        raise store_mod.AppSkillError("invalid_json", 400, "the body is not JSON") from None
    if not isinstance(data, dict):
        raise store_mod.AppSkillError("invalid_json", 400, "the body must be a JSON object")
    return data


def _run_locked(request: web.Request, app: str, fn: Callable[[Any], Any]) -> Any:
    """Run *fn(store)* under the app's record lock and the skill write lock.

    The grant is read again under the app's record lock, which every enable, disable,
    update and uninstall takes, so a write that passed the first check cannot land
    after the owner withdrew the grant. Every SKILL.md writer takes the skill lock.
    """
    from kiro_crew.apps.manager import app_record_lock  # noqa: PLC0415
    from kiro_crew.dashboard.handlers._shared import _get_skills  # noqa: PLC0415
    from kiro_crew.dashboard.handlers.prompts_skill_edits import (  # noqa: PLC0415
        _SKILL_WRITE_LOCK,
    )

    loader = _get_skills(request.app["state"])
    with app_record_lock(app):
        if store_mod.grant_refusal(app):
            raise store_mod.AppSkillError("skills_permission_required", 403, _GRANT_REFUSED_MESSAGE)
        with _SKILL_WRITE_LOCK:
            return fn(store_mod.AppSkillStore(loader, app))


async def _handle(
    request: web.Request,
    operation: str,
    action: Callable[[web.Request, str, str], Any],
) -> web.Response:
    name = request.match_info["name"]
    slug = request.match_info.get("slug", "")
    app = _app_claim(request)
    if not app or app != name or request.app.get("state") is None:
        _audit(app, operation, "denied", slug, "not_app_caller")
        raise web.HTTPNotFound()
    refusal = await asyncio.to_thread(store_mod.grant_refusal, name)
    if refusal:
        _audit(app, operation, "denied", slug, refusal)
        return _refused("skills_permission_required", _GRANT_REFUSED_MESSAGE, 403)
    try:
        status, payload = await action(request, app, slug)
    except store_mod.AppSkillError as exc:
        _audit(app, operation, "denied", request.get(_AUDIT_SLUG_KEY, slug), exc.code)
        return _refused(exc.code, exc.message, exc.status)
    except Exception:  # noqa: BLE001 - an unexpected failure is a refusal, logged
        logger.exception("app %s: skill %s failed", app, operation)
        _audit(app, operation, "error", request.get(_AUDIT_SLUG_KEY, slug), "internal_error")
        return _refused("internal_error", "The skill could not be changed.", 500)
    _audit(app, operation, "allowed", request.get(_AUDIT_SLUG_KEY, slug))
    # Each action answers 200 or 201 (a create); a literal status keeps the success
    # path out of the error-code contract's computed-status bucket.
    if status == 201:
        return web.json_response(payload, status=201)
    return web.json_response(payload)


async def _list(request: web.Request, app: str, _slug: str) -> tuple[int, Any]:
    skills = await asyncio.to_thread(_run_locked, request, app, lambda s: s.list())
    return 200, {"skills": skills}


async def _create(request: web.Request, app: str, _slug: str) -> tuple[int, Any]:
    body = await _read_json(request)
    slug = store_mod.validate_slug(body.get("slug"))
    request[_AUDIT_SLUG_KEY] = slug
    content = body.get("content")
    entry = await asyncio.to_thread(_run_locked, request, app, lambda s: s.create(slug, content))
    return 201, entry


async def _update(request: web.Request, app: str, slug: str) -> tuple[int, Any]:
    body = await _read_json(request)
    content, base = body.get("content"), body.get("base_hash")
    entry = await asyncio.to_thread(
        _run_locked, request, app, lambda s: s.update(slug, content, base)
    )
    return 200, entry


async def _set_enabled(request: web.Request, app: str, slug: str) -> tuple[int, Any]:
    body = await _read_json(request)
    enabled = body.get("enabled")
    entry = await asyncio.to_thread(
        _run_locked, request, app, lambda s: s.set_enabled(slug, enabled)
    )
    return 200, entry


async def _delete(request: web.Request, app: str, slug: str) -> tuple[int, Any]:
    store_mod.validate_slug(slug)
    removed = await asyncio.to_thread(_run_locked, request, app, lambda s: s.delete(slug))
    if not removed:
        raise store_mod.AppSkillError(
            "app_skill_not_found", 404, "no skill of this app has that slug"
        )
    return 200, {"deleted": True, "slug": slug}


async def handle_list(request: web.Request) -> web.Response:
    return await _handle(request, "list", _list)


async def handle_create(request: web.Request) -> web.Response:
    return await _handle(request, "create", _create)


async def handle_update(request: web.Request) -> web.Response:
    return await _handle(request, "update", _update)


async def handle_set_enabled(request: web.Request) -> web.Response:
    return await _handle(request, "set_enabled", _set_enabled)


async def handle_delete(request: web.Request) -> web.Response:
    return await _handle(request, "delete", _delete)


def register_app_owned_skill_routes(app: web.Application) -> None:
    """Mount the routes; called before the app route registry's catch-all."""
    app.router.add_get("/api/apps/{name}/skills", handle_list)
    app.router.add_post("/api/apps/{name}/skills", handle_create)
    app.router.add_put("/api/apps/{name}/skills/{slug}", handle_update)
    app.router.add_delete("/api/apps/{name}/skills/{slug}", handle_delete)
    app.router.add_post("/api/apps/{name}/skills/{slug}/enabled", handle_set_enabled)


__all__ = [
    "OPERATION_PREFIX",
    "handle_create",
    "handle_delete",
    "handle_list",
    "handle_set_enabled",
    "handle_update",
    "register_app_owned_skill_routes",
]
