"""``DELETE /api/apps/{name}/artifacts/{slug}``: an app deletes an artifact it created.

An artifact is an app's own when its record carries ``created_by_app`` naming that app.
``POST /api/artifacts`` writes the mark from the app claim of the app token that made
the artifact (``handlers.artifacts.creating_app``), never from the request body, and
nothing else writes it. The route deletes an artifact so marked through the same delete
``DELETE /api/artifacts/{slug}`` runs (``handlers.artifacts.delete_artifact``: the
published copy withdrawn first, the removal pinned to the generation), held to the
record the mark was read from. It never reaches any other artifact: another app's, the
person's, one made before the mark existed, or one whose mark or record cannot be read.

One caller is admitted: an app token whose verified claim is exactly ``{name}``, while
the owner's enable for ``{name}`` stands (``host_exec_grants.host_exec_granted``). The
internal secret is no app's, and the owner deletes through the library's own route.
The path sits in the app's own namespace (``token_auth_app_scope._app_owns_path``), so
the app declares no ``permissions.api`` entry for it; ``artifacts`` is a core segment of
that namespace (``manifest.CORE_APP_ROUTE_SEGMENTS``).

Every decision writes one SEL row, operation :data:`OPERATION`: ``allowed`` before the
delete (which then writes the library delete's own row), or the refusal with its
reason. An artifact the app may not delete answers the same 404 as a slug no artifact
has, so the route tells an app nothing about artifacts that are not its own; the row
names the real reason (``not_owned``, ``unreadable``).
"""

from __future__ import annotations

import asyncio
import logging

from aiohttp import web

from kiro_crew.apps.host_exec_grants import host_exec_granted

logger = logging.getLogger(__name__)

#: The SEL operation of every decision this route records.
OPERATION = "artifacts.delete_own"

#: What a refusal answers for a slug that holds no artifact this app may delete.
_NOT_FOUND = "No artifact of this app has that name."


def _caller_label(request: web.Request, app: str) -> str:
    """Who the row names: the app whose token called, else the transport or the user."""
    if app:
        return f"app:{app}"
    if request.get("internal_auth") is True:
        return "internal"
    user = request.get("user")
    return user if isinstance(user, str) and user else "unknown"


def _audit(caller: str, outcome: str, slug: str, error: str = "") -> None:
    """One SEL row for a decision; the slug only when it is one, never caller text.

    ``log_api_access`` redacts and clips ``resources`` itself, so a slug that happens to
    read like a credential is masked there.
    """
    try:
        from kiro_crew.artifacts import slug_is_well_formed  # noqa: PLC0415
        from kiro_crew.sel import sel  # noqa: PLC0415

        shown = slug if slug_is_well_formed(slug) else "<invalid>"
        sel().log_api_access(
            caller=caller,
            operation=OPERATION,
            outcome=outcome,
            source="apps",
            resources=f"slug={shown}",
            error=error,
        )
    except Exception:  # noqa: BLE001 - the audit never changes the outcome
        logger.debug("own-artifact delete audit failed", exc_info=True)


def _refused(code: str, error: str, status: int) -> web.Response:
    return web.json_response({"code": code, "error": error}, status=status)


async def handle_own_artifact_delete(request: web.Request) -> web.Response:
    """Delete one artifact the app the path names created, for that app's own token."""
    # Function-local, as the artifact routes are: this module loads with the app routes
    # on the gateway boot path, and the artifact store and its handlers need not.
    from kiro_crew.artifacts import (  # noqa: PLC0415
        ArtifactNotFoundError,
        ArtifactValidationError,
        get_default_store,
        slug_is_well_formed,
    )
    from kiro_crew.dashboard.handlers import artifacts as handlers  # noqa: PLC0415

    name = request.match_info["name"]
    slug = request.match_info["slug"]
    app = handlers.creating_app(request)
    caller = _caller_label(request, app)
    if not app or app != name:
        _audit(caller, "denied", slug, "forbidden")
        return _refused(
            "forbidden", "Only this app's own token may delete the artifacts it created.", 403
        )
    if not await asyncio.to_thread(host_exec_granted, name):
        _audit(caller, "denied", slug, "not_enabled")
        return _refused("not_enabled", "The owner has not enabled this app.", 403)
    state = request.app.get("state")
    if state is None or handlers._is_restricted_session(state, request):
        _audit(caller, "denied", slug, "restricted_session")
        return _refused("restricted_session", "A restricted session cannot delete artifacts.", 403)
    if not slug_is_well_formed(slug):
        _audit(caller, "denied", slug, "invalid_slug")
        return _refused("invalid_slug", "That is not an artifact name.", 400)
    try:
        # The record alone: no body, no linked file, and nothing written. The store is
        # looked up in the worker too, since its first use builds it on disk.
        record = await asyncio.to_thread(lambda: get_default_store().get_meta(slug))
    except ArtifactNotFoundError:
        _audit(caller, "not_found", slug)
        return _refused("not_found", _NOT_FOUND, 404)
    except ArtifactValidationError:
        _audit(caller, "denied", slug, "invalid_slug")
        return _refused("invalid_slug", "That is not an artifact name.", 400)
    except Exception:  # noqa: BLE001 - every other failure to read it is a refusal
        # A record that cannot be read or decoded (a store error, an OS error, a
        # `meta.json` that is not JSON or holds a field of the wrong type) names no
        # owner, so it is no app's.
        _audit(caller, "denied", slug, "unreadable")
        return _refused("not_found", _NOT_FOUND, 404)
    if record.created_by_app != name:
        _audit(caller, "denied", slug, "not_owned")
        return _refused("not_found", _NOT_FOUND, 404)
    _audit(caller, "allowed", slug)
    return await handlers.delete_artifact(request, state, slug, judged_created_at=record.created_at)


def register_own_artifact_routes(app: web.Application) -> None:
    """Mount the route; called before the app route registry's catch-all."""
    app.router.add_delete("/api/apps/{name}/artifacts/{slug}", handle_own_artifact_delete)


__all__ = ["OPERATION", "handle_own_artifact_delete", "register_own_artifact_routes"]
