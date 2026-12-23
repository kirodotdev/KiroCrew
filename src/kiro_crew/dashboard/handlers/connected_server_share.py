"""Share a sidebar folder or a chat on a connected Kiro Crew Server.

The right-click Share of a folder or a chat (``ShareDialog.tsx``) talks to these
routes; the flow itself is :mod:`kiro_crew.connected_servers.sharing`:

* ``GET /api/connected-servers/shares``: whether sharing can work here (runner
  pools on and a server signed in), which folders and chats are shared, and the
  server session each chat here talks in (``{"enabled", "folders", "sessions",
  "joined": {slot: {server, folder, session}}}``), for the menus' Share entry and
  the sidebar's shared marks.
* ``GET /api/connected-servers/shares/one?kind=folder|session&id=<id>``: who it is
  shared with, or ``{"share": null}``.
* ``PUT /api/connected-servers/shares/one`` ``{"kind", "id", "serverId", "people"}``:
  share it (the first time, on ``serverId``) or change who with.
* ``DELETE /api/connected-servers/shares/one?kind=&id=``: stop sharing it.
* ``GET /api/connected-servers/shares/people?serverId=&q=``: people and groups on
  that server matching what is typed, for the dialog's suggestions
  (``{"people": [{type, id, name, email}]}``).
* ``GET /api/connected-servers/shares/chats``: the chats other people started in the
  folders shared from here and not open here yet, by sidebar folder
  (``{"folders": {id: {serverId, folderId, sessions}}}``).
* ``POST /api/connected-servers/{server_id}/folders/{folder_id}/sessions/{session_id}/catch-up``
  ``{"slot"}``: copy what others posted to a folder session into the chat that
  just opened it, so the person sees the conversation they are continuing.

Owner-only and never through the relay, like every ``/api/connected-servers``
route (:func:`.connected_servers._gate`), and off while runner pools are.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Optional

from aiohttp import web

from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers.connected_servers import _body, _error, _gate, _ok, _refused

_KEY_MAX = 512
_FOLDER_RE = re.compile(r"f-[a-z2-7]{16}")
_SESSION_RE = re.compile(r"fs-[a-z2-7]{16}")
_SERVER_RE = re.compile(r"ps-[0-9a-f]{12}")
_SHARE_TYPES = ("member", "group", "email")
_MAX_PEOPLE = 200
_QUERY_MAX = 100


def _enabled() -> bool:
    from kiro_crew.connected_servers.flag import runner_pools_enabled

    return runner_pools_enabled()


def _target(request: web.Request, raw: dict[str, Any]) -> Optional[tuple[str, str, str]]:
    """``(kind, local id, name)`` of the folder or chat named, when it is here."""
    from kiro_crew.connected_servers.sharing import KIND_FOLDER, KINDS

    kind, local_id = raw.get("kind"), raw.get("id")
    if kind not in KINDS or not isinstance(local_id, str) or not 0 < len(local_id) <= _KEY_MAX:
        return None
    state = request.app["state"]
    if kind == KIND_FOLDER:
        folder = next(
            (f for f in getattr(state, "_folders", None) or [] if f.get("id") == local_id), None
        )
        return (kind, local_id, str(folder.get("name") or "")) if folder else None
    slot = (getattr(state, "_slots", None) or {}).get(local_id)
    if slot is None or getattr(slot, "memory_mode", "persistent") in ("incognito", "temporary"):
        # An incognito or temporary chat promises nothing of it is kept elsewhere.
        return None
    return kind, local_id, str(getattr(slot, "display_title", "") or "")


def _people(raw: Any) -> Optional[list[dict[str, str]]]:
    if not isinstance(raw, list) or len(raw) > _MAX_PEOPLE:
        return None
    out: list[dict[str, str]] = []
    for row in raw:
        if not isinstance(row, dict):
            return None
        kind, value = row.get("type"), row.get("id")
        if kind not in _SHARE_TYPES or not isinstance(value, str) or not value.strip():
            return None
        out.append({"type": str(kind), "id": value.strip()[:200]})
    return out


async def _guard(request: web.Request, operation: str) -> Optional[web.Response]:
    denied = await _gate(request, operation)
    if denied is not None:
        return denied
    if not _enabled():
        return _error("Sharing needs runner pools, which are off here.", "SHARING_OFF", 404)
    return None


def _answer(exc: Exception) -> web.Response:
    from kiro_crew.connected_servers.client import ServerRefused
    from kiro_crew.connected_servers.sharing import ShareRefused

    if isinstance(exc, ShareRefused):
        return _error(str(exc), exc.code, 404 if exc.code == "NOT_FOUND" else 409)
    if isinstance(exc, ServerRefused):
        return _refused(exc)
    raise exc


async def api_shares_get(request: web.Request) -> web.Response:
    """GET: whether sharing is on, and which folders and chats are shared."""
    from kiro_crew.connected_servers import shares, store

    denied = await _gate(request, "connected_servers.shares.read")
    if denied is not None:
        return denied

    def signed_in() -> bool:
        return any(store.connection(row["id"]) is not None for row in store.servers())

    if not _enabled() or not await asyncio.to_thread(signed_in):
        return _ok({"enabled": False, "folders": [], "sessions": [], "joined": {}})
    links = await asyncio.to_thread(shares.links)
    return _ok(
        {
            "enabled": True,
            "folders": sorted(links["folders"]),
            "sessions": sorted(k for k, v in links["sessions"].items() if v.get("own")),
            "joined": {
                key: {name: link[name] for name in ("server", "folder", "session")}
                for key, link in links["sessions"].items()
            },
        }
    )


async def api_share_get(request: web.Request) -> web.Response:
    """GET: who one folder or chat is shared with."""
    from kiro_crew.connected_servers import sharing

    denied = await _guard(request, "connected_servers.shares.read")
    if denied is not None:
        return denied
    target = _target(request, dict(request.query))
    if target is None:
        return _error("No such folder or chat.", "NOT_FOUND")
    try:
        found = await sharing.current(target[0], target[1])
    except Exception as exc:  # noqa: BLE001 - mapped, or raised again
        return _answer(exc)
    return _ok({"share": found})


async def api_people_get(request: web.Request) -> web.Response:
    """GET: people and groups on a server matching ``q``, to pick from while typing."""
    from kiro_crew.connected_servers import sharing

    denied = await _guard(request, "connected_servers.shares.read")
    if denied is not None:
        return denied
    server_id, query = request.query.get("serverId", ""), request.query.get("q", "").strip()
    if not _SERVER_RE.fullmatch(server_id):
        return _error("Pick a server.", "INVALID_REQUEST")
    if not query:
        return _ok({"people": []})
    try:
        found = await sharing.suggest(server_id, query[:_QUERY_MAX])
    except Exception as exc:  # noqa: BLE001 - mapped, or raised again
        return _answer(exc)
    return _ok({"people": found})


async def api_chats_get(request: web.Request) -> web.Response:
    """GET: the chats other people started in the folders shared from this computer."""
    from kiro_crew.connected_servers import sharing

    denied = await _guard(request, "connected_servers.shares.read")
    if denied is not None:
        return denied
    return _ok({"folders": await sharing.teammate_chats(list(request.app["state"]._slots))})


async def api_share_put(request: web.Request) -> web.Response:
    """PUT: share a folder or chat, or change who it is shared with."""
    from kiro_crew.connected_servers import sharing

    denied = await _guard(request, "connected_servers.shares.write")
    if denied is not None:
        return denied
    body = await _body(request)
    target = _target(request, body)
    people = _people(body.get("people"))
    server_id = body.get("serverId", "")
    if target is None:
        return _error("No such folder or chat.", "NOT_FOUND")
    if people is None or not isinstance(server_id, str):
        return _error("Name the server and the people.", "INVALID_REQUEST")
    kind, local_id, name = target
    messages, session_key = None, ""
    if kind == sharing.KIND_SESSION:
        slot = request.app["state"]._slots.get(local_id)
        if slot is not None:
            messages = [dict(row) for row in slot.messages]
            session_key = effective_session_key(slot)
    try:
        if not _SERVER_RE.fullmatch(server_id) and await sharing.current(kind, local_id) is None:
            return _error("Pick a server.", "INVALID_REQUEST")
        found = await sharing.share(kind, local_id, name, server_id, people, messages, session_key)
    except Exception as exc:  # noqa: BLE001 - mapped, or raised again
        return _answer(exc)
    return _ok({"share": found})


async def api_share_delete(request: web.Request) -> web.Response:
    """DELETE: stop sharing a folder or chat; the shared folder on the server goes."""
    from kiro_crew.connected_servers import sharing

    denied = await _guard(request, "connected_servers.shares.write")
    if denied is not None:
        return denied
    target = _target(request, dict(request.query))
    if target is None:
        return _error("No such folder or chat.", "NOT_FOUND")
    try:
        stopped = await sharing.stop(target[0], target[1])
    except Exception as exc:  # noqa: BLE001 - mapped, or raised again
        return _answer(exc)
    return _ok({"stopped": stopped})


async def api_session_catch_up(request: web.Request) -> web.Response:
    """POST: show what others posted to a folder session in the chat that opened it."""
    from kiro_crew.connected_servers import incoming, sharing

    denied = await _guard(request, "connected_servers.folders.open")
    if denied is not None:
        return denied
    server_id = request.match_info.get("server_id", "")
    folder_id = request.match_info.get("folder_id", "")
    session_id = request.match_info.get("session_id", "")
    slot_key = (await _body(request)).get("slot")
    slot = (
        request.app["state"]._slots.get(slot_key)
        if isinstance(slot_key, str) and len(slot_key) <= _KEY_MAX
        else None
    )
    if not (
        _SERVER_RE.fullmatch(server_id)
        and _FOLDER_RE.fullmatch(folder_id)
        and _SESSION_RE.fullmatch(session_id)
        and slot is not None
    ):
        return _error("Name a folder session and the chat opening it.", "INVALID_REQUEST")
    try:
        rows = await sharing.catch_up(server_id, folder_id, session_id, str(slot_key))
    except Exception as exc:  # noqa: BLE001 - mapped, or raised again
        return _answer(exc)
    await incoming.join(request.app["state"], slot, server_id, folder_id, session_id, rows)
    return _ok({"added": len(rows)})


def install(app: web.Application) -> None:
    from kiro_crew.connected_servers import incoming, mirror

    app.router.add_get("/api/connected-servers/shares", api_shares_get)
    app.router.add_get("/api/connected-servers/shares/one", api_share_get)
    app.router.add_get("/api/connected-servers/shares/people", api_people_get)
    app.router.add_get("/api/connected-servers/shares/chats", api_chats_get)
    app.router.add_put("/api/connected-servers/shares/one", api_share_put)
    app.router.add_delete("/api/connected-servers/shares/one", api_share_delete)
    app.router.add_post(
        "/api/connected-servers/{server_id}/folders/{folder_id}/sessions/{session_id}/catch-up",
        api_session_catch_up,
    )

    readers: list[incoming.IncomingTurns] = []

    async def on_startup(running: web.Application) -> None:
        state = running.get("state") if hasattr(running, "get") else None
        if state is not None:
            mirror.install(state)
            reader = incoming.IncomingTurns(state)
            reader.start()
            readers.append(reader)

    async def on_cleanup(_stopping: web.Application) -> None:
        while readers:
            await readers.pop().stop()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)


__all__ = [
    "api_chats_get",
    "api_session_catch_up",
    "api_share_delete",
    "api_share_get",
    "api_share_put",
    "api_shares_get",
    "install",
]
