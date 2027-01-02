"""``GET`` and ``POST /v1/crew/artifacts/{artifact_id}/comments``.

The rules of :mod:`kiro_crew.dashboard.crew_api_artifacts` hold here unchanged: an
app credential reaches only the artifacts its own grant created, and every other id
is the same 404 as one no artifact has. Each route asks
:func:`crew_api_artifacts.judged` first, so that 404 comes before any other check.

The comments are the artifact's own (``comments.json``, through the store's comment
methods and their lock, as the dashboard's comment routes write them). An app reads,
on its own artifact, its own comments and the ones the user and agents wrote there
and kept local. A comment on the published copy (one a publish provider mirrored in,
or one the user shared to it) is not the app's to read, and neither is a reply in a
thread whose root is such a one; the machine owner reads every one.
The owner is told who wrote each; an app is told only the kind, never a login.
A listed reply reads the status of the comment its ``thread_id`` names, when one does.

A comment an app adds carries its grant (:attr:`ArtifactComment.created_by_grant`)
and the fixed author ``app``, from the credential token auth verified; no request
field can set the author, the agent flag or the grant. The dashboard labels such a
comment as from an app and never sends it to a chat as the user's feedback, and the
agent's comment tool says it is data an app wrote. It stays local: it is never
pushed to a publish provider. It never pushes out a comment that is not the app's
own: on a full artifact the oldest of the app's own goes, and with none of its own
the request is 403 ``comment_limit_reached`` and nothing is written. A request names only ``text`` and ``parent_id``, so
it cannot resolve, review or reopen a thread.

A read and a write name the artifact generation they judged, and the store compares
it again under its lock, so an artifact made again under the same id meanwhile is
neither read nor written. A reply is written only while its parent is still there.

Each answer and each refusal is audited without the text.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Final

from aiohttp import web

from kiro_crew.artifact_store.comments import thread_root
from kiro_crew.artifact_store.model import (
    ArtifactComment,
    ArtifactNotFoundError,
    ArtifactReplacedError,
    CommentParentNotFoundError,
    CommentsFullError,
)
from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.dashboard.crew_api_artifacts import (
    _audit,
    _caller,
    _NoSuchArtifact,
    _refused,
    _store,
    _unix,
    body_max,
    judged,
)
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_bots import _Invalid, _limit, _page
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.openai_compat import _redact
from kiro_crew.validation import ARTIFACT_COMMENT_TEXT_MAX

logger = logging.getLogger(__name__)

PATH: Final = "/v1/crew/artifacts/{artifact_id}/comments"
LIST_KEY: Final = ("GET", PATH)
CREATE_KEY: Final = ("POST", PATH)
CREATE_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[PATH]
#: ``OWNER_ONLY_PUBLIC_ROUTES`` names a path once, so the list has its own name.
LIST_OPERATION: Final = "crew_api.artifacts.comments.list"

#: The fields a request may carry: the contract's ``CreateCommentRequest``.
CREATE_FIELDS: Final = frozenset({"text", "parent_id"})
#: ``CreateCommentRequest.text``'s ``maxLength``: the comment cap the store's tools
#: and the dashboard's own comment routes already hold.
TEXT_MAX: Final = ARTIFACT_COMMENT_TEXT_MAX
#: The author every comment an app adds is stored under.
APP_AUTHOR: Final = "app"


class _NoSuchParent(Exception):
    """No comment of that id that this caller may reply to."""


class _Full(Exception):
    """The artifact holds the most comments it can, and none of the app's own can go."""


def _readable(comment: ArtifactComment, grant_id: str | None) -> bool:
    """Whether the caller of *grant_id* (``None``: the machine owner) reads *comment*."""
    if grant_id is None:
        return True
    if comment.origin not in ("", "local"):
        # Mirrored in from a publish provider: written on the published copy.
        return False
    return comment.created_by_grant in ("", grant_id)


def _author(comment: ArtifactComment, grant_id: str | None) -> dict[str, str]:
    if comment.created_by_grant:
        kind = "app"
    elif comment.is_agent:
        kind = "agent"
    else:
        kind = "user"
    author = {"kind": kind}
    if grant_id is None and comment.author:
        author["name"] = _redact(comment.author)
    return author


def _served(
    comment: ArtifactComment, grant_id: str | None, status: str | None = None
) -> dict[str, Any]:
    """The contract's ``Comment`` for *comment*, as the caller of *grant_id* reads it.

    *status* is its thread's, when the caller looked the root up; else its own.
    """
    row: dict[str, Any] = {
        "id": comment.id,
        # Stored raw; redacted on the way out, as the dashboard's list does.
        "text": _redact(comment.body),
        "parent_id": comment.parent_id if isinstance(comment.parent_id, str) else None,
        "author": _author(comment, grant_id),
        "status": comment.status if status is None else status,
        "created_at": _unix(comment.created_at),
    }
    return row


def _list_page(
    grant_id: str | None, artifact_id: str, after: str | None, limit: int
) -> tuple[list[dict[str, Any]], bool]:
    """The page of comments this caller reads, oldest first, and whether more follow."""
    store = _store()
    meta = judged(store, grant_id, artifact_id)
    try:
        comments = store.list_comments(artifact_id, expect_created_at=meta.created_at)
    except (ArtifactNotFoundError, ArtifactReplacedError) as exc:
        raise _NoSuchArtifact from exc
    every = {c.id: c for c in comments}
    # A reply is read only with its thread root, so no listed comment names a parent
    # the caller cannot read: the rule ``_create_one`` holds a new reply to.
    by_id = {
        c.id: c
        for c in comments
        if _readable(c, grant_id) and _readable(thread_root(c, every), grant_id)
    }
    page, has_more = _page(list(by_id), after, limit)
    # Each comment is served the status of the comment its thread_id names.
    return [
        _served(c, grant_id, thread_root(c, every).status) for c in (by_id[cid] for cid in page)
    ], has_more


async def _list(request: web.Request) -> web.Response:
    op = LIST_OPERATION
    grant_id = await _caller(request, op)
    if isinstance(grant_id, web.Response):
        return grant_id
    artifact_id = request.match_info.get("artifact_id", "")
    try:
        limit = _limit(request)
        rows, has_more = await asyncio.to_thread(
            _list_page, grant_id, artifact_id, request.query.get("after"), limit
        )
    except _NoSuchArtifact:
        return await _refused(request, op, 404, "not_found", "no such artifact")
    except _Invalid as invalid:
        return await _refused(request, op, 400, "invalid_request", str(invalid))
    except Exception as exc:
        logger.warning("Crew API artifact comments read failed: %s", type(exc).__name__)
        return await _refused(
            request, op, 503, "instance_unavailable", "the artifacts are unavailable"
        )
    await _audit(request, op, f"artifact={artifact_id} comments={len(rows)}")
    return web.json_response(
        {
            "object": "list",
            "data": rows,
            "first_id": rows[0]["id"] if rows else None,
            "last_id": rows[-1]["id"] if rows else None,
            "has_more": has_more,
        }
    )


def _create_fields(raw: bytes) -> tuple[str, str | None]:
    """The text and parent the body *raw* names, the text redacted. Parses off the loop."""
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise _Invalid("the body must be JSON") from exc
    if not isinstance(body, dict):
        raise _Invalid("the body must be a JSON object")
    if set(body) - CREATE_FIELDS:
        raise _Invalid("the body takes text and parent_id only")
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise _Invalid("text must be a non-empty string")
    text = text.strip()
    if len(text) > TEXT_MAX:
        raise _Invalid(f"text is longer than {TEXT_MAX} characters")
    parent_id = body.get("parent_id")
    if parent_id is not None and (not isinstance(parent_id, str) or not parent_id):
        raise _Invalid("parent_id must be a comment id")
    # Redacted before it is stored, as the dashboard's own comment routes do.
    return _redact(text), parent_id


def _create_one(
    grant_id: str | None,
    artifact_id: str,
    text: str,
    parent_id: str | None,
    author: tuple[str, str],
) -> ArtifactComment:
    """Add the comment when this caller may, by *author* (label, id). File IO."""
    store = _store()
    meta = judged(store, grant_id, artifact_id)
    try:
        if parent_id is not None:
            comments = store.list_comments(artifact_id, expect_created_at=meta.created_at)
            by_id = {c.id: c for c in comments}
            parent = by_id.get(parent_id)
            # The reply hangs on the thread's root (the store does it under its lock),
            # so the root must be one the caller reads too. A parent or root the
            # caller cannot read is the same 404 as one that is not there.
            if parent is None or not _readable(parent, grant_id):
                raise _NoSuchParent
            root = by_id.get(parent.thread_id or parent.id, parent)
            if not _readable(root, grant_id):
                raise _NoSuchParent
        now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        comment_id = str(uuid.uuid4())
        comment = ArtifactComment(
            id=comment_id,
            origin="local",
            scope="private",
            author=author[0],
            author_id=author[1],
            is_agent=False,
            body=text,
            thread_id=comment_id,
            parent_id=parent_id,
            status="open",
            sync_state="local_only",
            created_at=now,
            updated_at=now,
            created_by_grant=grant_id or "",
        )
        # The store takes the reply's thread and status from the parent under its lock,
        # and refuses when the parent or the artifact judged is gone meanwhile.
        return store.add_comment(artifact_id, comment, expect_created_at=meta.created_at)
    except CommentParentNotFoundError as exc:
        raise _NoSuchParent from exc
    except CommentsFullError as exc:
        raise _Full from exc
    except (ArtifactNotFoundError, ArtifactReplacedError) as exc:
        # Gone meanwhile, or another artifact under the id: not the one judged.
        raise _NoSuchArtifact from exc


async def _create(request: web.Request) -> web.StreamResponse:
    op = CREATE_OPERATION
    grant_id = await _caller(request, op)
    if isinstance(grant_id, web.Response):
        return grant_id
    artifact_id = request.match_info.get("artifact_id", "")
    try:
        # Judged before the body is read, so no answer about the body comes first.
        await asyncio.to_thread(judged, _store(), grant_id, artifact_id)
    except _NoSuchArtifact:
        return await _refused(request, op, 404, "not_found", "no such artifact")
    except Exception as exc:
        logger.warning("Crew API artifact comment was not added: %s", type(exc).__name__)
        return await _refused(
            request, op, 503, "instance_unavailable", "the artifacts are unavailable"
        )
    length = request.content_length
    if length is None:
        return await _refused(request, op, 400, "invalid_request", "the body must carry its length")
    if length > body_max():
        return await _refused(request, op, 413, "payload_too_large", "the body is too large")
    raw = await request.read()
    if len(raw) > body_max():
        return await _refused(request, op, 413, "payload_too_large", "the body is too large")
    try:
        text, parent_id = await asyncio.to_thread(_create_fields, raw)
    except _Invalid as invalid:
        return await _refused(request, op, 400, "invalid_request", str(invalid))
    # After the checks above, so they answer a retry as they answer any request. The
    # key is judged on the body as sent, before redaction.
    return await idempotency.run_once(
        request, json.loads(raw), lambda: _added(request, grant_id, artifact_id, text, parent_id)
    )


async def _added(
    request: web.Request, grant_id: str | None, artifact_id: str, text: str, parent_id: str | None
) -> web.Response:
    op = CREATE_OPERATION
    from kiro_crew.dashboard.handlers.artifacts import _person_author

    author = (APP_AUTHOR, "")
    if grant_id is None:
        # Off the loop: the login of a one-person Crew can be a directory lookup.
        author = await asyncio.to_thread(_person_author, request)
    try:
        comment = await asyncio.to_thread(
            _create_one, grant_id, artifact_id, text, parent_id, author
        )
    except _NoSuchArtifact:
        return await _refused(request, op, 404, "not_found", "no such artifact")
    except _NoSuchParent:
        return await _refused(request, op, 404, "not_found", "no such comment")
    except _Full:
        return await _refused(
            request,
            op,
            # 403 and not 409 or 429, as ``grant_paused``: waiting does not help, and
            # SDKs retry 408, 409, 429 and 5xx by themselves.
            403,
            "comment_limit_reached",
            "the artifact holds the most comments it can, and none of this app's own can make room",
        )
    except _Invalid as invalid:
        return await _refused(request, op, 400, "invalid_request", str(invalid))
    except Exception as exc:
        logger.warning("Crew API artifact comment was not added: %s", type(exc).__name__)
        return await _refused(
            request, op, 503, "instance_unavailable", "the artifacts are unavailable"
        )
    await _audit(request, op, f"artifact={artifact_id} comment={comment.id}")
    return web.json_response(_served(comment, grant_id), status=201)


#: Each route is registered with its own key as ``app_route``, as ``GET /v1/crew/bots`` is.
api_artifact_comments_list = owner_route(_list, LIST_OPERATION, app_route=LIST_KEY)
api_artifact_comments_create = owner_route(_create, CREATE_OPERATION, app_route=CREATE_KEY)
