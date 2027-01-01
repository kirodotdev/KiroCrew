"""The MCP sessions of gatewayd's HTTP front, on file for the daemon after this one.

An engine keeps its MCP session id when gatewayd is replaced, and the next daemon can
rebuild that session only from what the one before wrote down. A stdio stub outlives the
daemon and keeps its handshake itself (``stub_bridge``); here the daemon keeps one row per
session in a file beside its socket, written before the client is answered, so a kill right
after that answer does not lose the session. A row has what an honest takeover needs:

* the client's ``initialize`` params, which open the session again;
* a digest of the handshake it was answered. A server that answers differently now is
  another one to that client, so the session is not resumed;
* whether the session had state in its chat's own copy of the server (``http_per_chat``).
  The copy ended with the daemon, and the chat is told so.

Only a session on file is rebuilt. Of any other the engine is told that the id is unknown,
and it opens the server again. So a session that must not come back is marked over before
its DELETE is answered, or before its server gets a resource subscription, which dies with
the daemon (:func:`end_rebuilds`).

The daemon that holds the socket's singleton lock is the file's one reader and writer
(:class:`_File`). Grants, sessions and servers are named by digest: no bearer and no session
id is in the file.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import functools
import hashlib
import json
import logging
import os
import re
from pathlib import Path
from typing import Any, NamedTuple, Optional

from kiro_crew.atomic_write import append_line, replace_with_retry
from kiro_crew.bounded_read import bounded_read_fd
from kiro_crew.mcp_gateway.http_front_handshakes import past_cap
from kiro_crew.mcp_gateway.per_chat_record import MAX_HANDSHAKE_KEY_BYTES

logger = logging.getLogger("kiro_crew.mcp_gateway.http_front")

#: ``<grant> <session> <server> <initialize params> <digest of the answer> <1 when it had
#: state>``, or ``<grant> <session> over``. The last row of a session counts. One cut short by
#: a kill is neither: nobody was answered on it.
_ROW = re.compile(
    r"([0-9a-f]{32}) ([0-9a-f]{32}) (?:([0-9a-f]{32}) (\{.*\}) ([0-9a-f]{32}) ([01])|over)"
)
#: A file up to this size is left to grow (:func:`tidy`).
_SMALL = 1 << 20
#: The longest file read.
_READ_MAX = 64 << 20
#: Beside each open's own flags. Windows has none of the first three.
_OPEN_FLAGS = (
    getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_BINARY", 0)
)


class _Row(NamedTuple):
    server: str  #: By digest, as the grant and the session are.
    init: str  #: The client's ``initialize`` params, as JSON.
    told: str
    had_state: bool


_Rows = dict[str, dict[str, _Row]]


class _File:
    """The rows by grant and session, and the file that has them for the next daemon.

    The rows are the loop's. The file is written in a thread, one write at a time, each with
    everything added by then: a slow disk holds only the answers that wait for a row of theirs
    (:func:`on_file`). It is not synced to the disk, since no engine outlives the host.
    """

    def __init__(self, path: Optional[Path] = None) -> None:
        #: None for a front started without one.
        self.path = path
        self.rows: _Rows = {}
        self.size = 0
        #: Its size when it last held these rows and nothing else.
        self.whole = 0
        #: A write failed: the log has it once, and the next :func:`tidy` writes all anew.
        self.behind = False
        #: What no write has taken yet, as ``(grant, session, is over)``, and the write that will.
        self.due: list[tuple[str, str, bool]] = []
        self.write: Optional[asyncio.Task[bool]] = None
        #: Held by the one write under way.
        self.turn = asyncio.Lock()

    def add(self, grant: str, session: str, over: bool = False) -> asyncio.Task[bool]:
        """Append the row of *session* as it is by then, or that it is *over*.

        Returns the write that does, which tells whether the file has it.
        """
        self.due.append((grant, session, over))
        if self.write is None:
            self.write = asyncio.ensure_future(self._write_due())
        return self.write

    async def _write_due(self) -> bool:
        async with self.turn:
            due, self.due, self.write = self.due, [], None
            rows = [
                _line(grant, session, self.rows[grant][session])
                for grant, session, over in due
                if not over and session in self.rows.get(grant, {})  # its row may be gone by now
            ]
            # After the sessions' rows, since the last row of a session counts.
            rows += [f"{grant} {session} over" for grant, session, over in due if over]
            if self.path is not None:
                try:
                    self.size = await asyncio.to_thread(_append, self.path, rows)
                except OSError:
                    self.failed()
                    return False
            for grant, session, over in due:
                if over:
                    self.rows.get(grant, {}).pop(session, None)
            return True

    def failed(self) -> None:
        if not self.behind:
            logger.warning("http_front: %s could not be written", self.path, exc_info=True)
        self.behind = True


_FILE = _File()


def sessions_path(socket_path: Any) -> Path:
    """Where the daemon serving *socket_path* keeps its MCP sessions."""
    return Path(f"{socket_path}.mcp-sessions")


def _open(path: str, flags: int) -> int:
    return os.open(path, flags | _OPEN_FLAGS, 0o600)


def _read(path: Path) -> tuple[_Rows, int]:
    """The rows at *path* and its size. ``OSError`` when it cannot be read whole, or not written."""
    rows: _Rows = {}
    try:
        fd = _open(str(path), os.O_RDWR)
    except FileNotFoundError:
        return rows, 0
    try:
        data = bounded_read_fd(fd, _READ_MAX + 1)
    finally:
        os.close(fd)
    if len(data) > _READ_MAX:
        raise OSError(errno.EFBIG, "too long", str(path))
    for line in data.decode("ascii", "replace").splitlines():
        if (row := _ROW.fullmatch(line)) is None:
            continue
        grant, session, server, init, told, had_state = row.groups()
        if server is None:
            rows.get(grant, {}).pop(session, None)
        else:
            rows.setdefault(grant, {})[session] = _Row(server, init, told, had_state == "1")
    return rows, len(data)


async def open_sessions(path: Path) -> None:
    """Take over the sessions the daemon before left at *path*. Before the front serves.

    A file that cannot be read, or not written, may lack that a session is over or had state.
    None of its sessions is resumed then, and it goes.
    """
    global _FILE
    _FILE = _File(path)
    try:
        _FILE.rows, _FILE.size = await asyncio.to_thread(_read, path)
    except OSError:
        logger.warning("http_front: %s is unreadable; no session is resumed", path, exc_info=True)
        with contextlib.suppress(OSError):
            await asyncio.to_thread(path.unlink)


def digest(result: Any) -> str:
    return hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()[:32]


def _names(grant: Any, session_id: str) -> tuple[str, str]:
    return grant.key[:32], hashlib.sha256(session_id.encode("utf-8", "replace")).hexdigest()[:32]


def _row(grant: Any, session_id: str) -> Optional[_Row]:
    named, session = _names(grant, session_id)
    return _FILE.rows.get(named, {}).get(session)


def _line(grant: str, session: str, row: _Row) -> str:
    return f"{grant} {session} {row.server} {row.init} {row.told} {row.had_state:d}"


def note_opened(grant: Any, session: Any, params: Any, reply: dict[str, Any]) -> None:
    """Write *session* down. Its client, which sent *params*, is answered *reply* after that
    (:func:`on_file`).

    One that cannot be written is served all the same, and is not resumed after this daemon.
    The rows of a grant have the bound of its open sessions, and the same ones are past it
    (``http_front_handshakes.past_cap``), so no restart costs a chat the session it opened last
    on a server. One that is open, or that is being rebuilt, keeps its row.
    """
    from kiro_crew.mcp_gateway import http_front as front

    init = json.dumps(params, separators=(",", ":")) if isinstance(params, dict) else ""
    if not init or len(init) > MAX_HANDSHAKE_KEY_BYTES:
        return
    named, key = _names(grant, session.session_id)
    rows = _FILE.rows.setdefault(named, {})
    rows[key] = _Row(digest(session.server), init, digest(reply["result"]), False)
    if past := past_cap(rows, front._session_cap(grant)):
        in_use = {_names(grant, sid)[1] for sid in (*grant.sessions, *grant.rebuilding)}
        for old in set(past) - in_use:
            del rows[old]
    session.on_state_made = functools.partial(_note_state, grant, session)
    session.noted = _FILE.add(named, key)


def _note_state(grant: Any, session: Any) -> None:
    """Write down that *session*'s chat loses state with this daemon.

    Called before the client is given the answer that made the state (:func:`on_file`,
    ``http_per_chat.PerChatSession.on_state_made``). The mark stays: whether a chat read the
    notice that its state is gone is not known here, so a chat that made no call since is told
    once more by the next daemon.
    """
    named, key = _names(grant, session.session_id)
    row = _FILE.rows.get(named, {}).get(key)
    if row is None or row.had_state:
        return
    _FILE.rows[named][key] = row._replace(had_state=True)
    session.noted = _FILE.add(named, key)


async def on_file(session: Any) -> None:
    """Wait until the file has what was noted of *session*, or could not take it.

    Awaited before its client is given any answer.
    """
    write = getattr(session, "noted", None)
    if write is not None and not write.done():
        # Not awaited itself: a request cut here would end it, with the rows of others in it.
        await asyncio.wait({write})


async def end_rebuilds(grant: Any, session_id: str) -> bool:
    """Mark *session_id* over: no daemon rebuilds it. False when that could not be written,
    and then it is not over.

    Awaited before what it follows from is let happen: a DELETE's answer, or a subscribe
    going to the server.
    """
    named, key = _names(grant, session_id)
    if session_id in grant.sessions and key not in _FILE.rows.get(named, {}):
        return True  # an open one keeps its row, so this one is over already or never had any
    return await asyncio.shield(_FILE.add(named, key, over=True))


def init_of(grant: Any, server: str, session_id: str) -> Optional[dict[str, Any]]:
    """The params *session_id* was opened with, or ``None`` when no daemon may rebuild it.

    None may one that had state on a *server* that is shared here: its chat's own copy held that
    (``http_front_probes._fall_back``) and ended with the daemon.
    """
    row = _row(grant, session_id)
    if row is None or (row.had_state and server not in grant.per_chat):
        return None
    try:
        return json.loads(row.init)
    except ValueError:
        return None  # a row the disk damaged


def same_handshake(grant: Any, session: Any, reply: dict[str, Any]) -> bool:
    """Whether the rebuilt *session* was answered as before the restart.

    One on its chat's own copy is then owed the notice that its state is gone, when it had
    some (``http_per_chat.PerChatSession.state_lost``).
    """
    row = _row(grant, session.session_id)
    if row is None:
        return False  # deleted meanwhile
    if row.told != digest(reply["result"]):
        logger.warning(
            "http_front: %r answers its handshake differently now; the session is not resumed",
            session.server,
        )
        return False
    session.state_lost = row.had_state
    session.on_state_made = functools.partial(_note_state, grant, session)
    return True


def _append(path: Path, rows: list[str]) -> int:
    """Append *rows* to the file at *path*. Returns its size.

    The file may lack a row that says no state: its session is not resumed then. An end that it
    lacks is refused (:func:`end_rebuilds`). Without a row that says state, it hides that the
    state is gone. So it goes then, which needs no room.
    """
    try:
        append_line(path, "\n".join(rows), opener=_open)
        return path.stat().st_size
    except OSError:
        if any(row.endswith(" 1") for row in rows):
            with contextlib.suppress(OSError):
                path.unlink()
        raise


def _write(path: Path, rows: _Rows) -> int:
    """Write *rows* to *path*, in place of what is there. Returns the size."""
    with open(path, "w", encoding="ascii", opener=_open) as f:
        for grant, sessions in rows.items():
            f.writelines(f"{_line(grant, key, row)}\n" for key, row in sessions.items())
        return f.tell()


async def tidy() -> None:
    """Write the file anew when it is twice as long as its rows need, or lacks one.

    Called by the front's sweep. The sessions of a grant that ended go with it, so not before
    the gateway gave this daemon the grants of the one before. The rows added meanwhile wait
    for the new file: a kill at any moment leaves one with every row a client was answered on.
    """
    from kiro_crew.mcp_gateway import http_front as front

    file, path = _FILE, _FILE.path
    if path is None or not front._STATE.get("regrant_done"):
        return
    if not file.behind and file.size <= max(_SMALL, 2 * file.whole):
        return
    new = path.with_name(f"{path.name}.new")
    async with file.turn:
        live = {key[:32] for key in front._GRANTS}
        file.rows = {named: rows for named, rows in file.rows.items() if named in live}
        try:
            size = await asyncio.to_thread(_write, new, {g: dict(r) for g, r in file.rows.items()})
            # In a call of its own: the thread that writes may outlive this daemon's stop.
            await asyncio.to_thread(replace_with_retry, new, path)
            file.whole = file.size = size
            file.behind = False
        except OSError:
            file.failed()
            with contextlib.suppress(OSError):
                await asyncio.to_thread(new.unlink)
