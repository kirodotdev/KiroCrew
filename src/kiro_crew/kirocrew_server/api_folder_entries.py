"""The ``/api/v1/folders/{id}/sessions/{session_id}/entries`` routes: a session's transcript.

Everyone who may open a folder may read its sessions' entries and post the turns
their own client ran in one (records: :mod:`.store_folder_entries`). A client
running a folder session on its own computer posts each prompt and reply, so the
people it is shared with see what happened; a client running it on the folder's
runner posts its turns too, so the person who shared it sees theirs. Rows join
:data:`ROUTES`, which :mod:`.api` registers with the rest.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

from kiro_crew.kirocrew_server import folders, ids
from kiro_crew.kirocrew_server.api_common import (
    ApiError,
    Route,
    call,
    ctx_of,
    json_ok,
    member_of,
    not_found,
    query_int,
    read_body,
)
from kiro_crew.kirocrew_server.api_openapi import list_of
from kiro_crew.kirocrew_server.store_folder_entries import RAN, ROLES
from kiro_crew.kirocrew_server.store_folders import Folder, FolderSession

#: The most entries one post carries, and the longest text of one.
MAX_POST_ENTRIES = 50
MAX_ENTRY_TEXT = 32000
#: The most entries one read returns.
MAX_READ = 500

APPEND_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["entries"],
    "properties": {
        "origin": {"type": "string", "maxLength": 64, "pattern": r"^[A-Za-z0-9_.:-]*$"},
        "ran": {"type": "string", "enum": list(RAN)},
        "entries": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_POST_ENTRIES,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["role", "text"],
                "properties": {
                    "role": {"type": "string", "enum": list(ROLES)},
                    "text": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": MAX_ENTRY_TEXT,
                        "x-multiline": True,
                    },
                },
            },
        },
    },
}

_ENTRIES_ANSWER = list_of("entries", "FolderEntry")


async def _session(request: web.Request) -> tuple[Folder, FolderSession]:
    """The named session of a folder the caller may open, with that folder, or a refusal."""
    ctx = ctx_of(request)
    member = member_of(request)
    folder = await call(ctx, folders.visible, ctx.store, request.match_info["folder_id"], member)
    if folder is None:
        raise not_found("folder")
    if not await call(ctx, folders.may_open, ctx.store, folder, member):
        raise ApiError(403, "forbidden", "This folder is not shared with you.")
    session_id = request.match_info["session_id"]
    found = (
        await call(ctx, ctx.store.folder_session, session_id)
        if ids.FOLDER_SESSION_RE.fullmatch(session_id)
        else None
    )
    if found is None or found.folder_id != folder.id:
        raise not_found("session")
    return folder, found


def _shown(store: Any, entries: list[Any]) -> list[dict[str, Any]]:
    people: dict[str, dict[str, Any]] = {}
    out = []
    for entry in entries:
        row = entry.to_public()
        if entry.member_id not in people:
            people[entry.member_id] = folders.person(store, entry.member_id)
        row["by"] = people[entry.member_id]
        out.append(row)
    return out


async def list_entries(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    _folder, session = await _session(request)
    after = query_int(request, "after", 0, 0, 2**62)
    limit = query_int(request, "limit", MAX_READ, 1, MAX_READ)
    found = await call(ctx, ctx.store.folder_entries, session.id, after, limit)
    return json_ok({"entries": await call(ctx, _shown, ctx.store, found)})


async def append_entries(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    folder, session = await _session(request)
    body = await read_body(request, APPEND_BODY)
    rows = [(e["role"], e["text"]) for e in body["entries"]]
    made = await call(
        ctx,
        ctx.store.append_folder_entries,
        session.id,
        member.id,
        str(body.get("origin") or ""),
        str(body.get("ran") or "local"),
        rows,
    )
    turns = sum(1 for role, _ in rows if role == "user")
    if turns:
        await call(
            ctx,
            folders.audit,
            ctx,
            member,
            "folder.turn",
            folder,
            session=session.id,
            ran=str(body.get("ran") or "local"),
            turns=turns,
        )
    return json_ok({"entries": await call(ctx, _shown, ctx.store, made)}, created=True)


_PATH = "/folders/{folder_id}/sessions/{session_id}/entries"

ROUTES: list[Route] = [
    Route(
        "GET",
        _PATH,
        list_entries,
        "listFolderSessionEntries",
        "The session's prompts and replies, oldest first: a log you tail by seq, not a paged list",
        tag="folders",
        query=(
            ("after", "integer", "Only entries numbered after this one"),
            ("limit", "integer", "1-%d" % MAX_READ),
        ),
        response=_ENTRIES_ANSWER,
    ),
    Route(
        "POST",
        _PATH,
        append_entries,
        "appendFolderSessionEntries",
        "Add the prompts and replies your client ran in the session",
        tag="folders",
        body=APPEND_BODY,
        response=_ENTRIES_ANSWER,
        status=201,
    ),
]

__all__ = ["ROUTES"]
