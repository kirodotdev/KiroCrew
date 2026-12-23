"""Share a sidebar folder or a chat on a Kiro Crew Server, from its right-click Share.

Sharing a folder makes a shared folder on the server, and sharing a chat a shared
session (``kirocrew_server.folders``, of that ``kind``), named like it and shared
with the people named, and links it
to the folder or chat (:mod:`.shares`). Nothing moves: the chats keep running
where they ran, and :mod:`.mirror` posts each of their turns to the shared
folder's sessions, so the people it is shared with can read them and continue
them on the folder's runner.

The shared folder lives on the first place the person may use on that server
that is not a desktop (a compute group or a pool), since a shared folder's
runner serves everyone it is shared with. Changing who it is shared with
replaces the server's list; stopping deletes the shared folder there and drops
the links here.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from kiro_crew.connected_servers import folder_client, mirror, pool_client, shares
from kiro_crew.connected_servers.client import ServerRefused

logger = logging.getLogger(__name__)

#: How many of a server's folders are asked for their chats at once.
_AT_ONCE = 4
KIND_FOLDER = folder_client.KIND_FOLDER
KIND_SESSION = folder_client.KIND_SESSION
KINDS = (KIND_FOLDER, KIND_SESSION)


class ShareRefused(Exception):
    """A share this computer will not make; ``code`` for the dashboard."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


async def _reach(server_id: str) -> tuple[dict[str, str], str]:
    from kiro_crew.connected_servers import store

    row = await asyncio.to_thread(store.server, server_id)
    conn = await asyncio.to_thread(store.connection, server_id) if row else None
    if row is None:
        raise ShareRefused("NOT_FOUND", "That server is not connected.")
    if conn is None:
        raise ShareRefused("SIGNED_OUT", f"Sign in to {row['name']} again first.")
    return row, conn.token


async def _link(kind: str, local_id: str) -> Optional[dict[str, Any]]:
    if kind == KIND_FOLDER:
        return await asyncio.to_thread(shares.folder_link, local_id)
    link = await asyncio.to_thread(shares.session_link, local_id)
    return link if link and link.get("own") else None


def _people(folder: dict[str, Any]) -> list[dict[str, str]]:
    out = []
    for share in folder.get("shares") or []:
        if isinstance(share, dict):
            out.append(
                {
                    "type": str(share.get("type") or ""),
                    "id": str(share.get("id") or ""),
                    "name": str(share.get("name") or ""),
                    "email": str(share.get("email") or ""),
                }
            )
    return out


def _view(server: dict[str, str], folder: dict[str, Any]) -> dict[str, Any]:
    return {
        "serverId": server["id"],
        "serverName": server["name"],
        "folderId": str(folder.get("id") or ""),
        "people": _people(folder),
    }


async def current(kind: str, local_id: str) -> Optional[dict[str, Any]]:
    """Who the folder or chat is shared with now, or ``None`` when it is not shared.

    A shared folder missing on the server drops its links here.
    """
    link = await _link(kind, local_id)
    if link is None:
        return None
    server, token = await _reach(link["server"])
    try:
        folder = await folder_client.get_folder(server["url"], token, link["folder"])
    except ServerRefused as exc:
        if exc.status == 404:
            await asyncio.to_thread(shares.unlink_remote_folder, link["server"], link["folder"])
            return None
        raise
    return _view(server, folder)


async def _place(url: str, token: str) -> str:
    """The first place on the server a shared folder may live: not a desktop."""
    rows = [p for p in await pool_client.list_compute(url, token) if not p.get("desktop")]
    if not rows:
        raise ShareRefused("NO_RUNNERS", "This server has no runners to share on yet.")
    rows.sort(key=lambda p: 0 if (p.get("free") or 0) > 0 else 1)
    return str(rows[0].get("id") or "")


async def share(
    kind: str,
    local_id: str,
    name: str,
    server_id: str,
    people: list[dict[str, str]],
    messages: Optional[list[dict[str, Any]]] = None,
    session_key: str = "",
) -> dict[str, Any]:
    """Share the folder or chat with ``people``, or change who an existing share names.

    ``messages`` is a shared chat's window, posted as its session's first entries, and
    ``session_key`` the session its turns run on (``effective_session_key``).
    """
    link = await _link(kind, local_id)
    if link is not None:
        server, token = await _reach(link["server"])
        folder = await folder_client.set_shares(server["url"], token, link["folder"], people)
        if kind != KIND_FOLDER and messages:
            # Whatever an earlier post did not deliver; posted turns are not sent again.
            await mirror.post_turns(local_id, session_key, name, [], messages)
        return _view(server, folder)
    server, token = await _reach(server_id)
    place = await _place(server["url"], token)
    folder = await folder_client.create_folder(
        server["url"], token, (name.strip() or "Shared")[:64], place, people, kind
    )
    remote = str(folder.get("id") or "")
    if kind == KIND_FOLDER:
        await asyncio.to_thread(shares.link_folder, local_id, server_id, remote)
    else:
        made = folder.get("session") or {}
        await asyncio.to_thread(
            shares.link_session, local_id, server_id, remote, str(made.get("id") or ""), own=True
        )
        if messages:
            await mirror.post_turns(local_id, session_key, name, [], messages)
    return _view(server, folder)


async def stop(kind: str, local_id: str) -> bool:
    """Stop sharing: delete the shared folder on the server and forget its links."""
    link = await _link(kind, local_id)
    if link is None:
        return False
    server, token = await _reach(link["server"])
    try:
        await folder_client.delete_folder(server["url"], token, link["folder"])
    except ServerRefused as exc:
        if exc.status != 404:
            raise
    await asyncio.to_thread(shares.unlink_remote_folder, link["server"], link["folder"])
    return True


async def catch_up(
    server_id: str, folder_id: str, session_id: str, slot_key: str
) -> list[dict[str, Any]]:
    """The rows another chat posted to a folder session, to show in the chat opening it."""
    server, token = await _reach(server_id)
    entries = await folder_client.list_all_entries(server["url"], token, folder_id, session_id)
    return mirror.catch_up_rows(entries, mirror.origin_of(slot_key), session_id)


async def _folder_chats(
    url: str, token: str, folder: dict[str, Any], opened: set[str]
) -> list[dict[str, Any]]:
    owner = (folder.get("owner") or {}).get("id")
    return [
        session
        for session in await folder_client.list_sessions(url, token, str(folder["id"]))
        if (session.get("created_by") or {}).get("id") != owner
        and str(session.get("id") or "") not in opened
    ]


async def _server_chats(
    server_id: str, linked: dict[str, str], opened: set[str]
) -> dict[str, dict[str, Any]]:
    """One server's part of :func:`teammate_chats`; ``linked`` is its folders here."""
    reach = await mirror.reach_of(server_id)
    if reach is None:
        return {}
    rows = await folder_client.list_folders(reach[0], reach[1])
    # Someone else's folder (this computer signed in as another member since) is
    # listed as a session of its own instead.
    mine = {str(row.get("id") or ""): row for row in rows if row.get("mine")}
    here = [(local, mine[remote]) for local, remote in linked.items() if remote in mine]
    turn = asyncio.Semaphore(_AT_ONCE)

    async def one(folder: dict[str, Any]) -> list[dict[str, Any]]:
        async with turn:
            return await _folder_chats(reach[0], reach[1], folder, opened)

    found = await asyncio.gather(*(one(folder) for _, folder in here))
    return {
        local: {"serverId": server_id, "folderId": str(folder["id"]), "sessions": sessions}
        for (local, folder), sessions in zip(here, found)
        if sessions
    }


async def teammate_chats(slot_keys: list[str]) -> dict[str, dict[str, Any]]:
    """The chats other people started in the folders shared from this computer.

    Sidebar folder id -> ``{serverId, folderId, sessions}``, for the folders that
    have any. A session one of ``slot_keys`` (the chats open here) is already in is
    left out, since that chat is in the sidebar itself. A server that will not
    answer is logged and left out.
    """
    links = await asyncio.to_thread(shares.links)
    folders, sessions = links["folders"], links["sessions"]
    if not folders:
        return {}
    # A chat is linked to its session when it opens it (``incoming.join``).
    opened = {str(sessions[key]["session"]) for key in slot_keys if key in sessions}
    servers: dict[str, dict[str, str]] = {}
    for local, link in folders.items():
        servers.setdefault(link["server"], {})[local] = link["folder"]
    found = await asyncio.gather(
        *(_server_chats(server, linked, opened) for server, linked in servers.items()),
        return_exceptions=True,
    )
    out: dict[str, dict[str, Any]] = {}
    for server, result in zip(servers, found):
        if isinstance(result, (ServerRefused, OSError, asyncio.TimeoutError)):
            logger.info("Kiro Crew Server %s: teammates' chats not listed: %s", server, result)
        elif isinstance(result, BaseException):
            raise result
        else:
            out.update(result)
    return out


async def suggest(server_id: str, query: str, limit: int = 8) -> list[dict[str, str]]:
    """People and groups on the server whose name, email or group holds ``query``.

    Each is a share row (``{type, id, name, email}``) the share call takes as is.
    """
    server, token = await _reach(server_id)
    found = await folder_client.directory(server["url"], token, query, limit)
    out: list[dict[str, str]] = []
    for row in found["members"]:
        member_id = str(row.get("id") or "")
        if member_id:
            name, email = str(row.get("name") or ""), str(row.get("email") or "")
            out.append({"type": "member", "id": member_id, "name": name, "email": email})
    for group in found["groups"]:
        out.append({"type": "group", "id": group, "name": group, "email": ""})
    return out[: max(1, limit) * 2]


__all__ = [
    "KINDS",
    "ShareRefused",
    "catch_up",
    "current",
    "share",
    "stop",
    "suggest",
    "teammate_chats",
]
