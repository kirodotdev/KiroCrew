"""Which of this computer's folders and chats are shared on a Kiro Crew Server.

Sharing a sidebar folder or a chat makes a shared folder on a connected server
(``kirocrew_server.folders``) and links it here, so the chats keep running where
they ran, and :mod:`.mirror` posts each turn to that folder's session for the
people it is shared with. One JSON file under the data home holds the links:

* ``folders``: a sidebar folder id -> ``{server, folder}``; every chat filed in it
  or in one of its subfolders is shared.
* ``sessions``: a chat's slot key -> ``{server, folder, session, through}``: the
  folder session the chat posts to, and the ``ts`` of the newest row it posted.
  A chat shared on its own carries ``own: true``; one shared through its folder
  is linked here on its first turn after the folder was shared, and one opened from
  the sessions list when it is opened. ``seen`` is the
  newest entry of that session copied into the chat, and ``told`` the newest its
  agent was handed (:mod:`.incoming`); ``title`` and ``named`` are the session's and
  the chat's names when they were last settled (:mod:`.shared_titles`).

Every function here is blocking and serialized by one lock; callers on the event
loop run them in a thread.
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any, Optional

_VERSION = 1
_LOCK = threading.Lock()
_SERVER_RE = re.compile(r"^ps-[0-9a-f]{12}$")
_FOLDER_RE = re.compile(r"^f-[a-z2-7]{16}$")
_SESSION_RE = re.compile(r"^fs-[a-z2-7]{16}$")


def path() -> Path:
    from kiro_crew.config.paths import data_home

    return data_home() / "connected_servers" / "shares.json"


def _empty() -> dict[str, Any]:
    return {"version": _VERSION, "folders": {}, "sessions": {}}


def _read() -> dict[str, Any]:
    try:
        raw = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return _empty()
    if not isinstance(raw, dict) or raw.get("version") != _VERSION:
        return _empty()
    out = _empty()
    for key in ("folders", "sessions"):
        rows = raw.get(key)
        if isinstance(rows, dict):
            out[key] = {str(k): v for k, v in rows.items() if _valid(v, key == "sessions")}
    return out


def _valid(row: Any, session: bool) -> bool:
    if not isinstance(row, dict):
        return False
    if not _SERVER_RE.fullmatch(str(row.get("server", ""))):
        return False
    if not _FOLDER_RE.fullmatch(str(row.get("folder", ""))):
        return False
    return not session or bool(_SESSION_RE.fullmatch(str(row.get("session", ""))))


def _write(doc: dict[str, Any]) -> None:
    from kiro_crew.atomic_write import atomic_write

    atomic_write(path(), json.dumps(doc, indent=2, sort_keys=True) + "\n", restrict_to_owner=True)


def folder_link(folder_id: str) -> Optional[dict[str, str]]:
    """``{server, folder}`` the sidebar folder is shared as, or ``None``."""
    with _LOCK:
        row = _read()["folders"].get(folder_id)
    return dict(row) if row else None


def session_link(slot_key: str) -> Optional[dict[str, Any]]:
    """``{server, folder, session, through, own?}`` the chat posts to, or ``None``."""
    with _LOCK:
        row = _read()["sessions"].get(slot_key)
    return dict(row) if row else None


def links() -> dict[str, Any]:
    """Every link, ``{"folders": {...}, "sessions": {...}}``."""
    with _LOCK:
        return _read()


def link_folder(folder_id: str, server_id: str, remote_folder_id: str) -> None:
    with _LOCK:
        doc = _read()
        doc["folders"][folder_id] = {"server": server_id, "folder": remote_folder_id}
        _write(doc)


def link_session(
    slot_key: str,
    server_id: str,
    remote_folder_id: str,
    session_id: str,
    *,
    own: bool = False,
) -> None:
    with _LOCK:
        doc = _read()
        row: dict[str, Any] = {
            "server": server_id,
            "folder": remote_folder_id,
            "session": session_id,
            "through": "",
        }
        if own:
            row["own"] = True
        doc["sessions"][slot_key] = row
        _write(doc)


def join_session(
    slot_key: str, server_id: str, remote_folder_id: str, session_id: str
) -> Optional[dict[str, Any]]:
    """Link a chat to the session it talks in, keeping the link it already has to it."""
    link = session_link(slot_key)
    if link is None or link.get("session") != session_id:
        link_session(slot_key, server_id, remote_folder_id, session_id)
        link = session_link(slot_key)
    return link


def note_through(slot_key: str, session_id: str, ts: str) -> None:
    """Record that the chat posted every row up to ``ts`` to ``session_id``."""
    with _LOCK:
        doc = _read()
        row = doc["sessions"].get(slot_key)
        if row is None or row.get("session") != session_id:
            return
        row["through"] = ts
        _write(doc)


def note_mark(slot_key: str, session_id: str, mark: str, seq: int) -> None:
    """Move the chat's ``seen``, ``told`` or ``joined`` mark on ``session_id`` forward to ``seq``."""
    with _LOCK:
        doc = _read()
        row = doc["sessions"].get(slot_key)
        if row is None or row.get("session") != session_id or mark_of(row, mark) >= seq:
            return
        row[mark] = seq
        _write(doc)


def note_title(slot_key: str, session_id: str, title: str, named: str) -> None:
    """Record the names ``session_id`` and the chat have now that they were settled."""
    with _LOCK:
        doc = _read()
        row = doc["sessions"].get(slot_key)
        if row is None or row.get("session") != session_id:
            return
        row["title"], row["named"] = title, named
        _write(doc)


def mark_of(link: dict[str, Any], mark: str) -> int:
    """The ``seen``, ``told`` or ``joined`` mark a session link carries, 0 when it has none."""
    value = link.get(mark)
    return value if isinstance(value, int) and value > 0 else 0


def unlink_remote_folder(server_id: str, remote_folder_id: str) -> None:
    """Drop every link to one shared folder: the sidebar folder's and its chats'."""
    with _LOCK:
        doc = _read()
        for key in ("folders", "sessions"):
            doc[key] = {
                k: v
                for k, v in doc[key].items()
                if not (v.get("server") == server_id and v.get("folder") == remote_folder_id)
            }
        _write(doc)


def unlink_server(server_id: str) -> None:
    """Drop every link to a server this computer disconnected from."""
    with _LOCK:
        doc = _read()
        for key in ("folders", "sessions"):
            doc[key] = {k: v for k, v in doc[key].items() if v.get("server") != server_id}
        _write(doc)


__all__ = [
    "folder_link",
    "join_session",
    "link_folder",
    "link_session",
    "links",
    "mark_of",
    "note_mark",
    "note_through",
    "note_title",
    "path",
    "session_link",
    "unlink_remote_folder",
    "unlink_server",
]
