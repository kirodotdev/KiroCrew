"""``PATCH`` and ``DELETE /v1/crew/artifacts/{artifact_id}`` and ``GET .../versions``.

The rules of :mod:`kiro_crew.dashboard.crew_api_artifacts` hold here unchanged: an
app credential reaches only the artifacts its own grant created, and every other id
is the same 404 as one no artifact has. Each route asks
:func:`crew_api_artifacts.judged` first, so that 404 comes before any other check:
no later answer (a 400 for a kind, a 409 for a published artifact) can tell an app
that an artifact of another grant or of the owner exists.

An app writes only the kinds in ``APP_KINDS``. A change names no kind, and an app's
change keeps the kind its artifact has: one whose kind the owner changed to another
is 400 to the app. A change of content is a new version, as the contract says. The
content may name the ``content_token`` of the read it was made from (``expected_token``);
when the content changed since, the answer is 409 and nothing is written. The
lifecycle event of an app's change names its actor ``app``, never ``user``: an event
by ``user`` stands for the person (``member_dashboard`` reads it so).

A delete removes the artifact with its versions and comments, through the store's
own delete. A published artifact is 409 and stays: its publication record is the
only handle that can withdraw the published copy, and an app cannot withdraw it.
A change and a delete name the generation they judged, so an artifact made again
under the same id meanwhile is neither written nor removed. A create, a change of
content and a delete tell open dashboard views, as the dashboard's own routes do.

Each answer and each refusal is audited without the content, the name or the tags.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import AsyncExitStack
from typing import Any, Final

from aiohttp import web

from kiro_crew import publish_sync
from kiro_crew.artifact_store.model import (
    Artifact,
    ArtifactConflictError,
    ArtifactError,
    ArtifactNotFoundError,
    ArtifactReplacedError,
    ArtifactStillPublishedError,
    ArtifactValidationError,
)
from kiro_crew.artifacts import slug_is_well_formed
from kiro_crew.dashboard.crew_api_artifacts import (
    APP_KINDS,
    ITEM_PATH,
    _audit,
    _caller,
    _content_max,
    _NoSuchArtifact,
    _refused,
    _store,
    _TooLarge,
    _unix,
    body_max,
    judged,
    served,
)
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES, route_refusal_now
from kiro_crew.dashboard.crew_api_bots import _Invalid, _limit, _page
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.handlers.artifacts import _notify_artifact_update

logger = logging.getLogger(__name__)

VERSIONS_PATH: Final = "/v1/crew/artifacts/{artifact_id}/versions"
UPDATE_KEY: Final = ("PATCH", ITEM_PATH)
DELETE_KEY: Final = ("DELETE", ITEM_PATH)
VERSIONS_KEY: Final = ("GET", VERSIONS_PATH)

#: ``OWNER_ONLY_PUBLIC_ROUTES`` names a path once, so the other methods of the item
#: path have their own names.
UPDATE_OPERATION: Final = "crew_api.artifacts.update"
DELETE_OPERATION: Final = "crew_api.artifacts.delete"
VERSIONS_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[VERSIONS_PATH]

#: The fields a change may carry: the contract's ``UpdateArtifactRequest``.
UPDATE_FIELDS: Final = frozenset({"name", "content", "description", "tags", "expected_token"})
#: The actor an app's change is recorded under in the artifact's lifecycle events.
APP_ACTOR: Final = "app"
#: The lifecycle events that record a version, and so its time.
_VERSION_EVENTS: Final = frozenset({"created", "edited", "iterated", "reverted"})


class _Published(Exception):
    """The artifact holds a publication record."""


def _update_fields(raw: bytes) -> dict[str, Any]:
    """The change the body *raw* asks for. Parses off the loop.

    Raises :class:`_Invalid` for a body the contract does not allow and
    :class:`_TooLarge` for content over the store's limit.
    """
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise _Invalid("the body must be JSON") from exc
    if not isinstance(body, dict) or not body:
        raise _Invalid("the body must be a JSON object with at least one field")
    if set(body) - UPDATE_FIELDS:
        raise _Invalid("the body takes name, content, description, tags and expected_token only")
    name = body.get("name")
    if "name" in body and (not isinstance(name, str) or not name.strip()):
        raise _Invalid("name must be a non-empty string")
    content = body.get("content")
    if "content" in body:
        if not isinstance(content, str):
            raise _Invalid("content must be a string")
        if len(content.encode("utf-8", "surrogatepass")) > _content_max():
            raise _TooLarge
    if "expected_token" in body:
        if not isinstance(body["expected_token"], str):
            raise _Invalid("expected_token must be a string")
        # The store compares it on a write of content alone.
        if "content" not in body:
            raise _Invalid("expected_token goes with content")
    if "description" in body and not isinstance(body["description"], str):
        raise _Invalid("description must be a string")
    tags = body.get("tags")
    if "tags" in body and not (
        isinstance(tags, list) and all(isinstance(tag, str) for tag in tags)
    ):
        raise _Invalid("tags must be a list of strings")
    return dict(body)


def _update_one(grant_id: str | None, artifact_id: str, fields: dict[str, Any]) -> Artifact:
    """Apply the change when this caller may make it. File IO."""
    store = _store()
    meta = judged(store, grant_id, artifact_id)
    extra: dict[str, Any] = {"actor": "user"}
    if grant_id is not None:
        if meta.kind not in APP_KINDS:
            raise _Invalid("this artifact's kind is not one an app may write")
        # The kind judged above, named again: a change of kind that lands between the
        # judgement and the write is put back rather than written into.
        extra = {"actor": APP_ACTOR, "kind": meta.kind}
    try:
        return store.update(
            artifact_id,
            snapshot="content" in fields,
            expect_created_at=meta.created_at,
            # The store compares no token for an artifact linked to a file, whose
            # content is the file's.
            refuse_if_linked="expected_token" in fields,
            **extra,
            **fields,
        )
    except (ArtifactNotFoundError, ArtifactReplacedError) as exc:
        # Gone meanwhile, or another artifact under the id: not the one judged.
        raise _NoSuchArtifact from exc


async def _update(request: web.Request) -> web.Response:
    op = UPDATE_OPERATION
    grant_id = await _caller(request, op)
    if isinstance(grant_id, web.Response):
        return grant_id
    length = request.content_length
    if length is None:
        return await _refused(request, op, 400, "invalid_request", "the body must carry its length")
    if length > body_max():
        return await _refused(request, op, 413, "payload_too_large", "the body is too large")
    raw = await request.read()
    if len(raw) > body_max():
        return await _refused(request, op, 413, "payload_too_large", "the body is too large")
    artifact_id = request.match_info.get("artifact_id", "")
    try:
        fields = await asyncio.to_thread(_update_fields, raw)
        art = await asyncio.to_thread(_update_one, grant_id, artifact_id, fields)
    except _NoSuchArtifact:
        return await _refused(request, op, 404, "not_found", "no such artifact")
    except _Invalid as invalid:
        return await _refused(request, op, 400, "invalid_request", str(invalid))
    except _TooLarge:
        return await _refused(request, op, 413, "payload_too_large", "the content is too large")
    except ArtifactValidationError as invalid:
        # The store's own rule on a field the caller sent (name, description, tags).
        return await _refused(request, op, 400, "invalid_request", str(invalid))
    except ArtifactConflictError:
        return await _refused(
            request,
            op,
            409,
            "artifact_conflict",
            "the content changed since it was read; read the artifact again",
        )
    except Exception as exc:
        logger.warning("Crew API artifact was not changed: %s", type(exc).__name__)
        return await _refused(
            request, op, 503, "instance_unavailable", "the artifacts are unavailable"
        )
    await _audit(request, op, f"artifact={art.slug} version={art.version}")
    if "content" in fields:
        # As the dashboard's own PATCH: a change of metadata leaves open views nothing to redraw.
        _notify_artifact_update(request.app.get("state"), art.slug, art.version)
    return web.json_response(served(art, False))


def _delete_one(grant_id: str | None, artifact_id: str) -> int:
    """Delete the artifact when this caller may, and return the version it had. File IO."""
    store = _store()
    meta = judged(store, grant_id, artifact_id)
    try:
        store.delete(artifact_id, refuse_if_published=True, expect_created_at=meta.created_at)
    except ArtifactStillPublishedError as exc:
        raise _Published from exc
    except (ArtifactNotFoundError, ArtifactReplacedError) as exc:
        # Gone meanwhile, or another artifact under the id: not the one judged.
        raise _NoSuchArtifact from exc
    return meta.version


async def _delete(request: web.Request) -> web.Response:
    op = DELETE_OPERATION
    grant_id = await _caller(request, op)
    if isinstance(grant_id, web.Response):
        return grant_id
    artifact_id = request.match_info.get("artifact_id", "")
    try:
        # Held across the removal, as the dashboard's delete holds it: a first publish
        # uploads before its record exists, so a delete in that window would see "not
        # published" and leave a public copy nothing can withdraw.
        async with AsyncExitStack() as guard:
            if slug_is_well_formed(artifact_id):
                await guard.enter_async_context(publish_sync.publication_guard(artifact_id))
            # A publish holds the guard for its whole upload, and the owner may take the
            # app's access away meanwhile.
            denied = await route_refusal_now(request, DELETE_KEY)
            if denied is not None:
                return denied
            version = await asyncio.to_thread(_delete_one, grant_id, artifact_id)
    except _NoSuchArtifact:
        return await _refused(request, op, 404, "not_found", "no such artifact")
    except _Published:
        return await _refused(
            request,
            op,
            409,
            "artifact_published",
            "the artifact is published; the owner withdraws the published copy first",
        )
    except Exception as exc:
        logger.warning("Crew API artifact was not deleted: %s", type(exc).__name__)
        return await _refused(
            request, op, 503, "instance_unavailable", "the artifacts are unavailable"
        )
    await _audit(request, op, f"artifact={artifact_id}")
    _notify_artifact_update(request.app.get("state"), artifact_id, version, deleted=True)
    return web.json_response({"id": artifact_id, "object": "artifact.deleted", "deleted": True})


def _version_rows(meta: Artifact, kept: list[int]) -> list[dict[str, Any]]:
    """One ``ArtifactVersion`` per kept version, oldest first.

    The time and source are those of the version's own lifecycle event; a version
    whose event the store has dropped reads ``created_at`` 0 and no source.
    """
    stamps: dict[int, tuple[str, str]] = {}
    for event in meta.events:
        if not isinstance(event, dict) or event.get("type") not in _VERSION_EVENTS:
            continue
        number = event.get("version")
        if isinstance(number, int) and not isinstance(number, bool):
            stamps[number] = (str(event.get("ts") or ""), str(event.get("by") or ""))
    rows = []
    for number in kept:
        stamp, source = stamps.get(number, ("", ""))
        row: dict[str, Any] = {"version": number, "created_at": _unix(stamp)}
        if source:
            row["source"] = source
        rows.append(row)
    return rows


def _versions_page(
    grant_id: str | None, artifact_id: str, after: str | None, limit: int
) -> tuple[list[dict[str, Any]], bool]:
    """The page of kept versions, oldest first, and whether more follow. File IO."""
    store = _store()
    meta = judged(store, grant_id, artifact_id)
    try:
        kept = store.list_versions(artifact_id)
        # Judged again after the listing, as the read is: an artifact made again under
        # the id meanwhile has another ``created_at``, so its versions are not served.
        again = store.get_meta(artifact_id)
    except (ArtifactError, ValueError, TypeError) as exc:
        raise _NoSuchArtifact from exc
    if again.created_at != meta.created_at:
        raise _NoSuchArtifact
    rows = {str(row["version"]): row for row in _version_rows(again, kept)}
    page, has_more = _page(list(rows), after, limit)
    return [rows[number] for number in page], has_more


async def _versions(request: web.Request) -> web.Response:
    op = VERSIONS_OPERATION
    grant_id = await _caller(request, op)
    if isinstance(grant_id, web.Response):
        return grant_id
    artifact_id = request.match_info.get("artifact_id", "")
    try:
        limit = _limit(request)
        rows, has_more = await asyncio.to_thread(
            _versions_page, grant_id, artifact_id, request.query.get("after"), limit
        )
    except _NoSuchArtifact:
        return await _refused(request, op, 404, "not_found", "no such artifact")
    except _Invalid as invalid:
        return await _refused(request, op, 400, "invalid_request", str(invalid))
    except Exception as exc:
        logger.warning("Crew API artifact versions read failed: %s", type(exc).__name__)
        return await _refused(
            request, op, 503, "instance_unavailable", "the artifacts are unavailable"
        )
    await _audit(request, op, f"artifact={artifact_id} versions={len(rows)}")
    return web.json_response(
        {
            "object": "list",
            "data": rows,
            "first_id": str(rows[0]["version"]) if rows else None,
            "last_id": str(rows[-1]["version"]) if rows else None,
            "has_more": has_more,
        }
    )


#: Each route is registered with its own key as ``app_route``, as ``GET /v1/crew/bots`` is.
api_artifact_update = owner_route(_update, UPDATE_OPERATION, app_route=UPDATE_KEY)
api_artifact_delete = owner_route(_delete, DELETE_OPERATION, app_route=DELETE_KEY)
api_artifact_versions = owner_route(_versions, VERSIONS_OPERATION, app_route=VERSIONS_KEY)
