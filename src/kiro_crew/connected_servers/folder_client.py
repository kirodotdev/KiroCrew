"""The shared-folder calls this gateway makes to a Kiro Crew Server.

The same transport and refusals as :mod:`.pool_client`, signed in with the
person's member token: look people and groups up, list, make, rename, share and delete folders, open one
(which puts its lease on a runner), and list or start its sessions. A chat in a
folder then attaches to the folder's lease over the session channel
(:mod:`.runner_session`). Server side: ``kirocrew_server.api_folders``.
"""

from __future__ import annotations

from typing import Any, Optional
from urllib.parse import quote

from kiro_crew.connected_servers.client import (
    API_PREFIX,
    SERVER_ERROR,
    ServerRefused,
    _all_pages,
    _request,
)
from kiro_crew.connected_servers.pool_client import _field, _refused_with_message

#: The most entries one read returns (``api_folder_entries.MAX_READ``).
_ENTRY_PAGE = 500
#: What a shared record is on the server: a folder of chats, or one shared chat.
KIND_FOLDER = "folder"
KIND_SESSION = "session"


def _path(folder_id: str = "", tail: str = "") -> str:
    base = API_PREFIX + "/folders"
    return base + ("/" + quote(folder_id, safe="") if folder_id else "") + tail


def _rows(payload: Any, key: str, status: int) -> list[dict[str, Any]]:
    rows = payload.get(key) if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ServerRefused(SERVER_ERROR, f"the {key} answer is not a list", status=status)
    return [r for r in rows if isinstance(r, dict)]


async def directory(url: str, token: str, query: str, limit: int = 8) -> dict[str, Any]:
    """``GET /directory``: ``{members, groups}`` whose name, email or group holds ``query``.

    Lists only members who signed in with a verified email, never the caller.
    """
    path = API_PREFIX + "/directory?q=" + quote(query, safe="") + "&limit=" + str(int(limit))
    status, payload = await _request("GET", url + path, token=token)
    if status != 200:
        raise _refused_with_message(status, payload, "directory")
    groups = payload.get("groups") if isinstance(payload, dict) else None
    return {
        "members": _rows(payload, "members", status),
        "groups": [g for g in groups if isinstance(g, str)] if isinstance(groups, list) else [],
    }


async def list_folders(url: str, token: str) -> list[dict[str, Any]]:
    return await _all_pages(
        url + _path() + "?limit=500",
        token,
        "folders",
        lambda status, payload: _refused_with_message(status, payload, "folders"),
    )


async def get_folder(url: str, token: str, folder_id: str) -> dict[str, Any]:
    status, payload = await _request("GET", url + _path(folder_id), token=token)
    if status != 200:
        raise _refused_with_message(status, payload, "folder")
    return _field(payload, "folder", status, "folder")


async def create_folder(
    url: str,
    token: str,
    name: str,
    pool_id: str,
    shares: Optional[list[dict[str, str]]] = None,
    kind: str = KIND_FOLDER,
) -> dict[str, Any]:
    """``POST /folders``; of :data:`KIND_SESSION`, the answer's ``session`` is its one chat."""
    body: dict[str, Any] = {"name": name, "pool_id": pool_id, "kind": kind}
    if shares:
        body["shares"] = shares
    status, payload = await _request("POST", url + _path(), token=token, body=body)
    if status != 201:
        raise _refused_with_message(status, payload, "create folder")
    return _field(payload, "folder", status, "create folder")


async def rename_folder(url: str, token: str, folder_id: str, name: str) -> dict[str, Any]:
    status, payload = await _request(
        "PATCH", url + _path(folder_id), token=token, body={"name": name}
    )
    if status != 200:
        raise _refused_with_message(status, payload, "rename folder")
    return _field(payload, "folder", status, "rename folder")


async def delete_folder(url: str, token: str, folder_id: str) -> None:
    status, payload = await _request("DELETE", url + _path(folder_id), token=token)
    if status != 204:
        raise _refused_with_message(status, payload, "delete folder")


async def open_folder(url: str, token: str, folder_id: str) -> dict[str, Any]:
    """``POST .../open``: the folder, with its lease resumed or started again."""
    status, payload = await _request("POST", url + _path(folder_id, "/open"), token=token, body={})
    if status != 200:
        raise _refused_with_message(status, payload, "open folder")
    return _field(payload, "folder", status, "open folder")


async def set_shares(
    url: str, token: str, folder_id: str, shares: list[dict[str, str]]
) -> dict[str, Any]:
    status, payload = await _request(
        "PUT", url + _path(folder_id, "/shares"), token=token, body={"shares": shares}
    )
    if status != 200:
        raise _refused_with_message(status, payload, "share folder")
    return _field(payload, "folder", status, "share folder")


async def list_sessions(url: str, token: str, folder_id: str) -> list[dict[str, Any]]:
    return await _all_pages(
        url + _path(folder_id, "/sessions") + "?limit=500",
        token,
        "sessions",
        lambda status, payload: _refused_with_message(status, payload, "folder sessions"),
    )


async def create_session(url: str, token: str, folder_id: str, title: str = "") -> dict[str, Any]:
    status, payload = await _request(
        "POST", url + _path(folder_id, "/sessions"), token=token, body={"title": title}
    )
    if status != 201:
        raise _refused_with_message(status, payload, "start folder session")
    return _field(payload, "session", status, "start folder session")


async def rename_session(
    url: str, token: str, folder_id: str, session_id: str, title: str
) -> dict[str, Any]:
    tail = "/sessions/" + quote(session_id, safe="")
    status, payload = await _request(
        "PATCH", url + _path(folder_id, tail), token=token, body={"title": title}
    )
    if status != 200:
        raise _refused_with_message(status, payload, "rename folder session")
    return _field(payload, "session", status, "rename folder session")


async def list_entries(
    url: str, token: str, folder_id: str, session_id: str, after: int = 0
) -> list[dict[str, Any]]:
    """A session's shared transcript, oldest first, numbered after ``after``."""
    tail = "/sessions/" + quote(session_id, safe="") + "/entries?after=" + str(max(0, after))
    status, payload = await _request("GET", url + _path(folder_id, tail), token=token)
    if status != 200:
        raise _refused_with_message(status, payload, "session transcript")
    return _rows(payload, "entries", status)


async def list_all_entries(
    url: str, token: str, folder_id: str, session_id: str, after: int = 0
) -> list[dict[str, Any]]:
    """Every entry after ``after``, read a page at a time (a session keeps at most 2000)."""
    out: list[dict[str, Any]] = []
    for _ in range(8):
        page = await list_entries(url, token, folder_id, session_id, after)
        out.extend(page)
        if len(page) < _ENTRY_PAGE:
            break
        after = max(int(e.get("seq") or 0) for e in page)
    return out


async def append_entries(
    url: str,
    token: str,
    folder_id: str,
    session_id: str,
    entries: list[dict[str, str]],
    *,
    origin: str = "",
    ran: str = "local",
) -> list[dict[str, Any]]:
    """Post the prompts and replies this computer ran in a session (``{role, text}`` rows)."""
    tail = "/sessions/" + quote(session_id, safe="") + "/entries"
    body = {"origin": origin, "ran": ran, "entries": entries}
    status, payload = await _request("POST", url + _path(folder_id, tail), token=token, body=body)
    if status != 201:
        raise _refused_with_message(status, payload, "post session transcript")
    return _rows(payload, "entries", status)


__all__ = [
    "KIND_FOLDER",
    "KIND_SESSION",
    "append_entries",
    "create_folder",
    "create_session",
    "delete_folder",
    "directory",
    "get_folder",
    "list_all_entries",
    "list_entries",
    "list_folders",
    "list_sessions",
    "open_folder",
    "rename_folder",
    "rename_session",
    "set_shares",
]
