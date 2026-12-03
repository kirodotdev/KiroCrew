"""``PATCH`` and ``DELETE /v1/crew/artifacts/{artifact_id}`` and ``GET .../versions``.

The same library and the same visibility rule as :mod:`crew_api_artifacts`: an app
credential reaches only the artifacts its own grant created, and any other artifact (the
owner's, another grant's, one the store cannot read, an id no artifact has) is the one
404 ``not_found``, on every method. The machine owner reaches every artifact of the
contract's kinds. The scope each route needs (``artifacts:write`` for the first two,
``artifacts:read`` for the third) is judged by token auth and by :func:`owner_route`
before a handler runs.

A write is judged as strictly as a read: the record is read and judged before anything
is changed, and a delete passes the generation it judged to the store, so a slug
deleted and made again in between is not removed. A published artifact is not deleted
(409 ``artifact_published``) and nothing is withdrawn; the owner unpublishes it first.
A delete removes the artifact with its versions and comments.

A PATCH never changes the kind, so an app cannot turn its ``text`` or ``json`` artifact
into a kind the dashboard runs in a frame. A change of content is a new version.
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
    ArtifactError,
    ArtifactNotFoundError,
    ArtifactReplacedError,
    ArtifactStillPublishedError,
    ArtifactValidationError,
)
from kiro_crew.artifacts import slug_is_well_formed
from kiro_crew.dashboard.crew_api_artifacts import (
    ITEM_PATH,
    _audit,
    _caller,
    _content_max,
    _NoSuchArtifact,
    _refused,
    _store,
    _TooLarge,
    _unix,
    _visible,
    body_max,
    served,
)
from kiro_crew.dashboard.crew_api_bots import _Invalid, _limit, _page
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.publish_governance import publish_denied_reason

logger = logging.getLogger(__name__)

VERSIONS_PATH: Final = f"{ITEM_PATH}/versions"
UPDATE_KEY: Final = ("PATCH", ITEM_PATH)
DELETE_KEY: Final = ("DELETE", ITEM_PATH)
VERSIONS_KEY: Final = ("GET", VERSIONS_PATH)
UPDATE_OPERATION: Final = "crew_api.artifacts.update"
DELETE_OPERATION: Final = "crew_api.artifacts.delete"
VERSIONS_OPERATION: Final = "crew_api.artifacts.versions.read"
#: The fields a PATCH body may carry. The kind is not one of them.
UPDATE_FIELDS: Final = frozenset({"name", "content", "description", "tags"})


#: The lifecycle events that make a version of an artifact.
_VERSION_EVENTS: Final = frozenset({"created", "edited", "iterated", "reverted"})


class _Published(Exception):
    """The artifact is published, so it is not deleted."""


def _judged(grant_id: str | None, artifact_id: str) -> Artifact:
    """The record of *artifact_id* when this caller may see it. File IO.

    Raises :class:`_NoSuchArtifact` for a malformed id, a record that is missing or
    unreadable, and an artifact this caller may not see: all one answer.
    """
    if not slug_is_well_formed(artifact_id):
        raise _NoSuchArtifact
    try:
        meta = _store().get_meta(artifact_id)
    except (ArtifactError, ValueError, TypeError) as exc:
        raise _NoSuchArtifact from exc
    if not _visible(meta, grant_id):
        raise _NoSuchArtifact
    return meta


def _changes(raw: bytes) -> dict[str, Any]:
    """The update arguments the body *raw* asks for. Parses off the loop.

    Raises :class:`_Invalid` for a body the contract does not allow and
    :class:`_TooLarge` for content over the store's limit.
    """
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise _Invalid("the body must be JSON") from exc
    if not isinstance(body, dict):
        raise _Invalid("the body must be a JSON object")
    if set(body) - UPDATE_FIELDS:
        raise _Invalid("the body takes name, content, description and tags only")
    if not body:
        raise _Invalid("the body must change at least one field")
    name, content = body.get("name"), body.get("content")
    if "name" in body and (not isinstance(name, str) or not name.strip()):
        raise _Invalid("name must be a non-empty string")
    if "content" in body:
        if not isinstance(content, str):
            raise _Invalid("content must be a string")
        if len(content.encode("utf-8", "surrogatepass")) > _content_max():
            raise _TooLarge
    if "description" in body and not isinstance(body["description"], str):
        raise _Invalid("description must be a string")
    tags = body.get("tags")
    if "tags" in body and (
        not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags)
    ):
        raise _Invalid("tags must be a list of strings")
    return body


def _apply(grant_id: str | None, artifact_id: str, changes: dict[str, Any]) -> Artifact:
    """Judge the record, then update it. File IO."""
    meta = _judged(grant_id, artifact_id)
    try:
        # The judged kind is passed for every caller: it also stops the store re-detecting
        # a kind from new content. The judged generation is checked under the store's lock.
        return _store().update(
            artifact_id,
            snapshot="content" in changes,
            actor="agent",
            kind=meta.kind,
            expect_created_at=meta.created_at,
            **changes,
        )
    except ArtifactReplacedError as exc:
        # Made again under the same id since the record was judged.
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
        changes = await asyncio.to_thread(_changes, raw)
        art = await asyncio.to_thread(_apply, grant_id, artifact_id, changes)
    except _Invalid as invalid:
        return await _refused(request, op, 400, "invalid_request", str(invalid))
    except _TooLarge:
        return await _refused(request, op, 413, "payload_too_large", "the content is too large")
    except ArtifactValidationError as invalid:
        # The store's own rule on a field the caller sent (name, description, tags).
        return await _refused(request, op, 400, "invalid_request", str(invalid))
    except (_NoSuchArtifact, ArtifactNotFoundError):
        return await _refused(request, op, 404, "not_found", "no such artifact")
    except Exception as exc:
        logger.warning("Crew API artifact update failed: %s", type(exc).__name__)
        return await _refused(
            request, op, 503, "instance_unavailable", "the artifacts are unavailable"
        )
    await _audit(request, op, f"artifact={art.slug}")
    if "content" in changes:
        await _after_content_change(request, art)
    return web.json_response(served(art, False))


def _notify_artifact_update(state: Any, slug: str, version: int, *, deleted: bool = False) -> None:
    """Best-effort ``artifact_update`` broadcast, as the dashboard's own routes send it."""
    try:
        if state is not None:
            state.push_artifact_update(slug, version, deleted=deleted)
    except Exception:  # fire-and-forget: a missed broadcast is picked up on the next fetch
        logger.debug("artifact_update broadcast failed", exc_info=True)


async def _after_content_change(request: web.Request, art: Artifact) -> None:
    """Tell the open views, and push the new version to a published copy that syncs.

    As the dashboard's own update does: the push goes through the same publish
    governance ceiling and is best-effort, since the version is already saved.
    """
    _notify_artifact_update(request.app.get("state"), art.slug, art.version)
    if art.publication is None or not art.publication.auto_sync:
        return
    provider = art.publication.provider
    if await asyncio.to_thread(publish_denied_reason, request, provider) is not None:
        return
    try:
        await publish_sync.push_version_by_slug(art.slug)
    except Exception as exc:  # noqa: BLE001 - best-effort egress
        logger.info("auto-sync push after a Crew API change failed: %s", type(exc).__name__)


def _remove(grant_id: str | None, artifact_id: str) -> int:
    """Judge the record, then delete exactly the generation judged. File IO.

    Returns the version the artifact had, for the live-refresh notice.
    """
    meta = _judged(grant_id, artifact_id)
    try:
        _store().delete(artifact_id, refuse_if_published=True, expect_created_at=meta.created_at)
    except ArtifactStillPublishedError as exc:
        raise _Published from exc
    except (ArtifactNotFoundError, ArtifactReplacedError) as exc:
        # Gone, or made again under the same id since the record was judged.
        raise _NoSuchArtifact from exc
    return meta.version


async def _delete(request: web.Request) -> web.Response:
    op = DELETE_OPERATION
    grant_id = await _caller(request, op)
    if isinstance(grant_id, web.Response):
        return grant_id
    artifact_id = request.match_info.get("artifact_id", "")
    try:
        # A first publish uploads before its record exists, so a delete in that window
        # would see "not published" and strand a public copy: hold the publication guard.
        async with AsyncExitStack() as guard:
            if slug_is_well_formed(artifact_id):
                await guard.enter_async_context(publish_sync.publication_guard(artifact_id))
            version = await asyncio.to_thread(_remove, grant_id, artifact_id)
    except _NoSuchArtifact:
        return await _refused(request, op, 404, "not_found", "no such artifact")
    except _Published:
        await _audit(request, op, "status=409", "artifact_published")
        return contract_error(
            409,
            "artifact_published",
            "the artifact is published; unpublish it before it is deleted",
            request_id_for(request),
        )
    except Exception as exc:
        logger.warning("Crew API artifact delete failed: %s", type(exc).__name__)
        return await _refused(
            request, op, 503, "instance_unavailable", "the artifacts are unavailable"
        )
    await _audit(request, op, f"artifact={artifact_id}")
    _notify_artifact_update(request.app.get("state"), artifact_id, version, deleted=True)
    return web.json_response({"id": artifact_id, "object": "artifact.deleted", "deleted": True})


def _version_rows(meta: Artifact, numbers: list[int]) -> dict[str, dict[str, Any]]:
    """Each stored version of *meta* as the contract's ``ArtifactVersion``, by its number."""
    # Only an event that makes a version dates it: a comment or an impression carries
    # the number of the version it was made on.
    stamps = {
        int(event["version"]): str(event.get("ts", ""))
        for event in meta.events
        if isinstance(event, dict)
        and event.get("type") in _VERSION_EVENTS
        and isinstance(event.get("version"), int)
    }
    return {
        str(number): {
            "version": number,
            # Version 1 is the creation; a later one, the event that made it.
            "created_at": _unix(stamps.get(number) or meta.created_at),
        }
        for number in numbers
    }


def _versions_page(
    grant_id: str | None, artifact_id: str, after: str | None, limit: int
) -> tuple[list[dict[str, Any]], bool]:
    """The page of versions, newest first, and whether more follow. File IO."""
    meta = _judged(grant_id, artifact_id)
    try:
        numbers = _store().list_versions(artifact_id)
    except ArtifactNotFoundError as exc:
        raise _NoSuchArtifact from exc
    rows = _version_rows(meta, sorted(numbers, reverse=True))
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
    except _Invalid as invalid:
        return await _refused(request, op, 400, "invalid_request", str(invalid))
    except _NoSuchArtifact:
        return await _refused(request, op, 404, "not_found", "no such artifact")
    except Exception as exc:
        logger.warning("Crew API artifact versions failed: %s", type(exc).__name__)
        return await _refused(
            request, op, 503, "instance_unavailable", "the artifacts are unavailable"
        )
    await _audit(request, op, f"versions={len(rows)}")
    return web.json_response(
        {
            "object": "list",
            "data": rows,
            "first_id": str(rows[0]["version"]) if rows else None,
            "last_id": str(rows[-1]["version"]) if rows else None,
            "has_more": has_more,
        }
    )


api_artifact_update = owner_route(_update, UPDATE_OPERATION, app_route=UPDATE_KEY)
api_artifact_delete = owner_route(_delete, DELETE_OPERATION, app_route=DELETE_KEY)
api_artifact_versions = owner_route(_versions, VERSIONS_OPERATION, app_route=VERSIONS_KEY)
