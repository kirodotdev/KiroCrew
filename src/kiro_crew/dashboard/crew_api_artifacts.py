"""``POST /v1/crew/artifacts``, ``GET /v1/crew/artifacts`` and ``GET .../{artifact_id}``.

The artifacts are the user's own library (:class:`kiro_crew.artifacts.ArtifactStore`):
what the Crew API creates is one more artifact there, which the dashboard lists like
any other.

Who created one is :attr:`Artifact.created_by_grant`. This module writes it on create,
from the grant of the credential token auth verified
(:data:`crew_api_scopes.CREDENTIAL_KEY`), and no request field can choose it. An app
credential lists and reads only the artifacts that carry its own grant: any other
artifact, the owner's included, answers the 404 of an id no artifact has, and its
record is the only part of it read (``ArtifactStore.get_meta``). An artifact an app
creates gets an id the gateway draws at random, never one made from its name, so a
name the user already used is not shown to the app by a ``-2`` suffix.

The machine owner creates, lists and reads every artifact of the contract's kinds. An
app whose grant already keeps :data:`GRANT_ARTIFACTS_MAX` artifacts is ``403
artifact_limit_reached`` on create; the owner has no such limit.

The content is stored as the caller sent it: nothing here renders, runs or sniffs it.
An app may create only the kinds in :data:`APP_KINDS`, which the dashboard shows as
code or as a JSON tree. ``html`` and ``widget`` open in a frame that runs scripts,
``svg`` is drawn into the page, and the markdown renderer runs a ``<mcwidget>`` block
in such a frame, so those are 400 for an app.

Each answer is audited without the content, the name or the tags.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from datetime import datetime
from typing import Any, Final

from aiohttp import web

from kiro_crew.artifact_store.model import (
    Artifact,
    ArtifactAlreadyExistsError,
    ArtifactError,
    ArtifactNotFoundError,
    ArtifactValidationError,
)
from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_bots import _Invalid, _limit, _page
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.handlers.artifacts import (
    _notify_artifact_update,
)
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

PATH: Final = "/v1/crew/artifacts"
ITEM_PATH: Final = "/v1/crew/artifacts/{artifact_id}"
LIST_KEY: Final = ("GET", PATH)
CREATE_KEY: Final = ("POST", PATH)
READ_KEY: Final = ("GET", ITEM_PATH)

CREATE_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[PATH]
READ_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[ITEM_PATH]
#: ``OWNER_ONLY_PUBLIC_ROUTES`` names a path once, so the list has its own name.
LIST_OPERATION: Final = "crew_api.artifacts.list"

#: The contract's ``ArtifactKind``: the kinds this API creates and serves.
CONTRACT_KINDS: Final = frozenset({"markdown", "html", "widget", "svg", "json", "text"})
#: The kinds an app credential may create.
APP_KINDS: Final = frozenset({"text", "json"})
#: The kind of an artifact whose request names none: the owner's, and an app's.
DEFAULT_KIND: Final = "markdown"
APP_DEFAULT_KIND: Final = "text"
#: The fields a create request may carry.
CREATE_FIELDS: Final = frozenset({"name", "content", "kind", "description", "tags"})

#: What a create body may hold beyond the store's content limit: the other fields and
#: the JSON around them.
BODY_OVERHEAD: Final = 1024 * 1024
APP_ID_PREFIX: Final = "app-"
_ID_ATTEMPTS: Final = 4
#: The most artifacts ``POST /v1/crew/artifacts`` lets an app's grant keep at once. A
#: delete makes room; the machine owner has no such limit.
GRANT_ARTIFACTS_MAX: Final = 1000


def _content_max() -> int:
    from kiro_crew.artifacts_disk import MAX_CONTENT_BYTES

    return int(MAX_CONTENT_BYTES)


def body_max() -> int:
    """The largest create body read, in bytes."""
    return _content_max() + BODY_OVERHEAD


class _TooLarge(Exception):
    """The body or its content is over the limit."""


class _LimitReached(Exception):
    """The app's grant already keeps :data:`GRANT_ARTIFACTS_MAX` artifacts."""


class _NoSuchArtifact(Exception):
    """No artifact of that id that this caller may read."""


def _store() -> Any:
    from kiro_crew.artifacts import get_default_store

    return get_default_store()


def _unix(stamp: str) -> int:
    """An ISO timestamp of the store as Unix seconds; ``0`` for one that does not parse."""
    try:
        return int(datetime.fromisoformat(stamp).timestamp())
    except (TypeError, ValueError):
        return 0


def served(art: Artifact, with_content: bool) -> dict[str, Any]:
    """The contract's ``Artifact`` for *art*; the body only when *with_content*.

    The ``content_token`` only when *art* carries the content it names, which is a read
    of the current content and a write of content. A list or a change of metadata gives
    none: its caller has not seen the content, and the token would let it overwrite it.
    """
    row: dict[str, Any] = {
        "id": art.slug,
        "object": "artifact",
        "name": art.name,
        "kind": art.kind,
        "description": art.description,
        "tags": list(art.tags),
        "version": art.version,
        "created_at": _unix(art.created_at),
        "updated_at": _unix(art.updated_at),
    }
    if with_content:
        row["content"] = art.content or ""
    if art.content is not None and art.content_token:
        row["content_token"] = art.content_token
    return row


def _visible(art: Artifact, grant_id: str | None) -> bool:
    """Whether the caller of *grant_id* (``None``: the machine owner) may see *art*."""
    if art.kind not in CONTRACT_KINDS:
        return False
    return grant_id is None or art.created_by_grant == grant_id


async def _audit(request: web.Request, operation: str, resources: str, error: str = "") -> None:
    """One audit row: ``denied`` with *error*, else ``allowed``. Never the content."""
    caller = str(request.get("user") or "unknown")

    def write() -> None:
        sel().log_api_access(
            caller=caller,
            operation=operation,
            outcome="denied" if error else "allowed",
            source="crew_api",
            resources=resources,
            error=error,
        )

    try:
        await asyncio.to_thread(write)
    except Exception:  # the audit row must never change the outcome
        logger.warning("No audit row written for %s", operation)


async def _refused(
    request: web.Request, operation: str, status: int, code: str, message: str
) -> web.Response:
    await _audit(request, operation, f"status={status}", code)
    return contract_error(status, code, message, request_id_for(request))


async def _caller(request: web.Request, operation: str) -> str | None | web.Response:
    """The verified app credential's grant, ``None`` for the machine owner, or the refusal."""
    credential = request.get(CREDENTIAL_KEY)
    if credential is not None:
        return str(credential.grant_id)
    # Not a verified app credential: the caller must be the machine owner.
    return await _host_owner_refusal(request, operation)


def _fields(raw: bytes, grant_id: str | None) -> dict[str, Any]:
    """The create arguments the body *raw* asks for. Parses off the loop.

    Raises :class:`_Invalid` for a body the contract does not allow and
    :class:`_TooLarge` for content over the store's limit.
    """
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise _Invalid("the body must be JSON") from exc
    if not isinstance(body, dict):
        raise _Invalid("the body must be a JSON object")
    extra = set(body) - CREATE_FIELDS
    if extra:
        raise _Invalid("the body takes name, content, kind, description and tags only")
    name, content = body.get("name"), body.get("content")
    if not isinstance(name, str) or not name.strip():
        raise _Invalid("name must be a non-empty string")
    if not isinstance(content, str):
        raise _Invalid("content must be a string")
    if len(content.encode("utf-8", "surrogatepass")) > _content_max():
        raise _TooLarge
    kind = body.get("kind", DEFAULT_KIND if grant_id is None else APP_DEFAULT_KIND)
    allowed = CONTRACT_KINDS if grant_id is None else APP_KINDS
    if not isinstance(kind, str) or kind not in allowed:
        raise _Invalid(f"kind must be one of {', '.join(sorted(allowed))}")
    description = body.get("description", "")
    if not isinstance(description, str):
        raise _Invalid("description must be a string")
    tags = body.get("tags", [])
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        raise _Invalid("tags must be a list of strings")
    return {
        "name": name,
        "content": content,
        "kind": kind,
        "description": description,
        "tags": tags,
    }


def _create_artifact(fields: dict[str, Any], grant_id: str | None) -> Artifact:
    """Create the artifact. File IO.

    An app's artifact takes a random id; a draw that is taken is drawn again. Raises
    :class:`_LimitReached`, with nothing written, when the app's grant already keeps
    :data:`GRANT_ARTIFACTS_MAX` artifacts. Counted before the write and not under the
    store's lock: requests made at the same moment can each take the last place.
    """
    store = _store()
    if grant_id is None:
        return store.create(source="unknown", **fields)
    kept = sum(1 for art in store.list() if art.created_by_grant == grant_id)
    if kept >= GRANT_ARTIFACTS_MAX:
        raise _LimitReached
    for _ in range(_ID_ATTEMPTS):
        slug = f"{APP_ID_PREFIX}{secrets.token_hex(8)}"
        try:
            return store.create(source="unknown", slug=slug, created_by_grant=grant_id, **fields)
        except ArtifactAlreadyExistsError:
            continue
    raise OSError("no free artifact id")


async def _create(request: web.Request) -> web.StreamResponse:
    op = CREATE_OPERATION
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
    try:
        fields = await asyncio.to_thread(_fields, raw, grant_id)
    except _Invalid as invalid:
        return await _refused(request, op, 400, "invalid_request", str(invalid))
    except _TooLarge:
        return await _refused(request, op, 413, "payload_too_large", "the content is too large")
    # After the checks above, so they answer a retry as they answer any request.
    return await idempotency.run_once(request, fields, lambda: _created(request, fields, grant_id))


async def _created(
    request: web.Request, fields: dict[str, Any], grant_id: str | None
) -> web.Response:
    op = CREATE_OPERATION
    try:
        art = await asyncio.to_thread(_create_artifact, fields, grant_id)
    except _LimitReached:
        # 403 and not 429, as ``comment_limit_reached``: only a delete makes room, so
        # waiting does not help, and SDKs retry 429 by themselves.
        return await _refused(
            request,
            op,
            403,
            "artifact_limit_reached",
            f"this app keeps {GRANT_ARTIFACTS_MAX} artifacts, the most it can; delete one",
        )
    except ArtifactValidationError as invalid:
        # The store's own rule on a field the caller sent (name, description, tags).
        return await _refused(request, op, 400, "invalid_request", str(invalid))
    except Exception as exc:
        logger.warning("Crew API artifact was not created: %s", type(exc).__name__)
        return await _refused(
            request, op, 503, "instance_unavailable", "the artifacts are unavailable"
        )
    await _audit(request, op, f"artifact={art.slug}")
    _notify_artifact_update(request.app.get("state"), art.slug, art.version)
    return web.json_response(served(art, False), status=201)


def _ordered(arts: list[Artifact], order: str) -> list[Artifact]:
    """*arts* by creation time and then id, newest first for ``desc``."""
    return sorted(arts, key=lambda a: (a.created_at, a.slug), reverse=order == "desc")


def _list_page(
    grant_id: str | None, tag: str | None, after: str | None, limit: int, order: str
) -> tuple[list[dict[str, Any]], bool]:
    """The page of artifacts this caller may see, and whether more follow. File IO."""
    arts = [art for art in _store().list(tag=tag) if _visible(art, grant_id)]
    by_id = {art.slug: art for art in _ordered(arts, order)}
    page, has_more = _page(list(by_id), after, limit)
    return [served(by_id[slug], False) for slug in page], has_more


async def _list(request: web.Request) -> web.Response:
    op = LIST_OPERATION
    grant_id = await _caller(request, op)
    if isinstance(grant_id, web.Response):
        return grant_id
    order = request.query.get("order", "desc")
    try:
        if order not in ("asc", "desc"):
            raise _Invalid("order must be asc or desc")
        limit = _limit(request)
        rows, has_more = await asyncio.to_thread(
            _list_page,
            grant_id,
            request.query.get("tag") or None,
            request.query.get("after"),
            limit,
            order,
        )
    except _Invalid as invalid:
        return await _refused(request, op, 400, "invalid_request", str(invalid))
    except Exception as exc:
        logger.warning("Crew API artifact list failed: %s", type(exc).__name__)
        return await _refused(
            request, op, 503, "instance_unavailable", "the artifacts are unavailable"
        )
    await _audit(request, op, f"artifacts={len(rows)}")
    return web.json_response(
        {
            "object": "list",
            "data": rows,
            "first_id": rows[0]["id"] if rows else None,
            "last_id": rows[-1]["id"] if rows else None,
            "has_more": has_more,
        }
    )


def _version(request: web.Request) -> int | None:
    raw = request.query.get("version")
    if raw is None:
        return None
    # At most nine digits: ``int`` of a longer run is out of any range a store keeps.
    if not (raw.isascii() and raw.isdigit() and len(raw) <= 9) or int(raw) < 1:
        raise _Invalid("version must be a whole number from 1")
    return int(raw)


def judged(store: Any, grant_id: str | None, artifact_id: str) -> Artifact:
    """The record of *artifact_id* when this caller may see it, else :class:`_NoSuchArtifact`.

    Every route on one artifact asks this first, so an id that is malformed, missing,
    unreadable, of another grant or of the owner gets one and the same 404 before any
    other check of that route runs. Reads the record alone. File IO.
    """
    from kiro_crew.artifacts import slug_is_well_formed

    if not slug_is_well_formed(artifact_id):
        raise _NoSuchArtifact
    try:
        meta = store.get_meta(artifact_id)
    except (ArtifactError, ValueError, TypeError) as exc:
        # A record that is missing or cannot be read is not listed either
        # (``ArtifactStore.list`` skips it), so it is the same 404 to every caller.
        raise _NoSuchArtifact from exc
    if not _visible(meta, grant_id):
        raise _NoSuchArtifact
    return meta


def _read_one(grant_id: str | None, artifact_id: str, version: int | None) -> Artifact:
    """The artifact with its body, when this caller may see it. File IO.

    The record is judged before the body is read; the read is judged again, so an id
    reused between the two is not served.
    """
    store = _store()
    judged(store, grant_id, artifact_id)
    try:
        art = store.get(artifact_id, version=version, assign_token=True)
    except ArtifactNotFoundError as exc:
        raise _NoSuchArtifact from exc
    if not _visible(art, grant_id):
        raise _NoSuchArtifact
    if version is not None:
        # ``get`` loads that version's body and keeps the record's latest number.
        art.version = version
    return art


async def _read(request: web.Request) -> web.Response:
    op = READ_OPERATION
    grant_id = await _caller(request, op)
    if isinstance(grant_id, web.Response):
        return grant_id
    artifact_id = request.match_info.get("artifact_id", "")
    try:
        version = _version(request)
        art = await asyncio.to_thread(_read_one, grant_id, artifact_id, version)
    except _Invalid as invalid:
        return await _refused(request, op, 400, "invalid_request", str(invalid))
    except _NoSuchArtifact:
        return await _refused(request, op, 404, "not_found", "no such artifact")
    except Exception as exc:
        logger.warning("Crew API artifact read failed: %s", type(exc).__name__)
        return await _refused(
            request, op, 503, "instance_unavailable", "the artifacts are unavailable"
        )
    await _audit(request, op, f"artifact={art.slug}")
    return web.json_response(served(art, True))


#: Each route is registered with its own key as ``app_route``, as ``GET /v1/crew/bots`` is.
api_artifact_create = owner_route(_create, CREATE_OPERATION, app_route=CREATE_KEY)
api_artifact_list = owner_route(_list, LIST_OPERATION, app_route=LIST_KEY)
api_artifact_read = owner_route(_read, READ_OPERATION, app_route=READ_KEY)
