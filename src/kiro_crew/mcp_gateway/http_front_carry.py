"""What gatewayd's HTTP front tells its gateway so the next daemon can rebuild a session.

An engine keeps its MCP session id when gatewayd is replaced, and the next daemon can
rebuild that session only from what the one before knew of it: the engine's
``initialize`` params and the handshake answer the session was given. A stdio stub
outlives the daemon and keeps both itself (``stub_bridge``); here the gateway does, on the
session's grant record. It asks about once a second while sessions open, on each liveness
pong and before a restart it starts (``http_session.keep_handshakes``), and the re-grant
brings them back, so a crash loses only what the last ask did not see, and a session it
did not see is not rebuilt.

What must never be rebuilt cannot wait for an ask: a session its client deleted, and one
that asks for a resource subscription, which dies with the daemon. :func:`end_rebuilds`
writes such an id to a file beside the daemon's socket before the DELETE is answered or
the subscribe is sent on, and the next daemon reads the file before it serves
(:func:`open_ended`).

:func:`may_rebuild` and :func:`same_handshake` decide from the two. As with a stub, a
session whose server now answers its handshake differently is not resumed either. Its
engine is told the id is unknown and opens the server again.
"""

from __future__ import annotations

import asyncio
import errno
import functools
import hashlib
import itertools
import json
import logging
import os
import re
import threading
from collections.abc import Collection
from pathlib import Path
from typing import Any

from kiro_crew.bounded_read import bounded_read
from kiro_crew.config.integration_sections import MANAGED_STUB_FOLLOWERS, MANAGED_STUB_LEADER

logger = logging.getLogger("kiro_crew.mcp_gateway.http_front")

CONTROL_PLANE = frozenset({MANAGED_STUB_LEADER, *MANAGED_STUB_FOLLOWERS})
#: The grant and re-grant frame field, and the answer's: MCP session id ->
#: the digest of the handshake result its client was given, and :data:`_HAD_STATE`.
SESSIONS_FIELD = "mcp_sessions"
#: Behind that digest: a call that can hold state ran on the session's per-chat copy.
_HAD_STATE = "+"
#: Numbers each change of what a grant would tell the gateway, so a pong's ask is
#: answered with the grants changed since the last one and costs nothing at rest.
_CHANGES = itertools.count(1)


#: ``(grant key, session digest)`` of each session no daemon may rebuild, oldest first
#: (:data:`_WHOLE` for all of a grant's).
_ENDED: dict[tuple[str, str], None] = {}
#: ``path``: the file :data:`_ENDED` is kept in; none for a front started without one.
#: ``unread``: set when what the daemon before left there could not be read.
_ENDED_FILE: dict[str, Path] = {}
_ENDED_LINE = re.compile(r"([0-9a-f]{32}) ([0-9a-f]{32})")
_ENDED_LOCK = threading.Lock()
#: In place of a session's digest: no session of that grant may be rebuilt.
_WHOLE = "0" * 32
#: Past this many the ids of grants that are gone are dropped (:func:`_compact`).
_ENDED_MAX = 16384
#: The longest file read: twice the bound's lines, 67 bytes and a blank one each.
_ENDED_READ_MAX = 2 * _ENDED_MAX * 68


#: Beside each open's own flags. Windows has none of the first three.
_OPEN_FLAGS = (
    getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_BINARY", 0)
)


def ended_path(socket_path: Any) -> Path:
    """Where the daemon serving *socket_path* keeps the sessions not to be rebuilt."""
    return Path(f"{socket_path}.mcp-ended")


def _ended_key(grant: Any, session_id: str) -> tuple[str, str]:
    return grant.key[:32], hashlib.sha256(session_id.encode("utf-8", "replace")).hexdigest()[:32]


def _read(path: Path) -> list[tuple[str, str]]:
    """The ids at *path*, in the order written. ``OSError`` when they cannot be read whole."""
    try:
        fd = os.open(path, os.O_RDONLY | _OPEN_FLAGS)
    except FileNotFoundError:
        return []
    with os.fdopen(fd, encoding="ascii", errors="replace") as f:
        text = bounded_read(f, _ENDED_READ_MAX + 1)
    if len(text) > _ENDED_READ_MAX:
        raise OSError(errno.EFBIG, "too long", str(path))
    # A line cut short belongs to a write that was never acknowledged.
    found = (_ENDED_LINE.fullmatch(line) for line in text.splitlines())
    return [(match[1], match[2]) for match in found if match is not None]


async def open_ended(path: Path) -> None:
    """Take over the file the daemon before left at *path*. Before the front serves.

    When it cannot be read this daemon rebuilds no session at all: any of them may be
    over, and an engine that is told an id is unknown opens the server again.
    """
    _ENDED.clear()
    _ENDED_FILE.clear()
    try:
        _ENDED.update(dict.fromkeys(await asyncio.to_thread(_read, path)))
    except OSError:
        logger.warning("http_front: %s is unreadable; no session is resumed", path, exc_info=True)
        _ENDED_FILE["unread"] = path
    _ENDED_FILE["path"] = path


def _append(path: Path, key: tuple[str, str]) -> None:
    # On a line of its own whatever a failed write left before it. Written to the file, not
    # synced: the engines whose ids these are do not outlive the host.
    line = f"\n{key[0]} {key[1]}\n".encode("ascii")
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | _OPEN_FLAGS
    with _ENDED_LOCK:
        fd = os.open(path, flags, 0o600)
        try:
            if os.write(fd, line) != len(line):
                raise OSError(errno.ENOSPC, "cut short", str(path))
        finally:
            os.close(fd)


def _compact(
    path: Path, grants: Collection[str]
) -> tuple[set[tuple[str, str]], dict[tuple[str, str], None]]:
    """Bring the file under half the bound: ``(what was dropped, what it holds now)``.

    An id no live grant can name goes. Past that the oldest go too, and a live grant that
    loses one is marked whole (:data:`_WHOLE`) in its place: its engine then opens each of
    its servers again after a restart, where a session resumed without its mark would look
    whole and get no update. Reads the file, so an id being added meanwhile stays.
    """
    from kiro_crew.atomic_write import atomic_write

    with _ENDED_LOCK:
        held = _read(path)
        # Read after the file: whichever grant an id in it was added for is among them.
        live = {digest[:32] for digest in list(grants)}
        named = [key for key in held if key[0] in live]
        cut = max(0, len(named) - _ENDED_MAX // 2)
        whole = {g for g, _s in named[:cut]} | {g for g, s in named if s == _WHOLE}
        kept = {(g, _WHOLE if g in whole else s): None for g, s in named}
        atomic_write(path, "".join(f"{g} {s}\n" for g, s in kept), mode=0o600)
    return set(held) - set(kept), kept


async def end_rebuilds(grant: Any, session_id: str) -> bool:
    """Record that no daemon may rebuild *session_id*; False when it could not be written.

    Awaited before what it follows from is let happen: a DELETE's answer, or the first
    subscribe going to the server.
    """
    if is_ended(grant, session_id):
        return True
    key = _ended_key(grant, session_id)
    path = _ENDED_FILE.get("path")
    if path is not None:
        try:
            await asyncio.to_thread(_append, path, key)
        except OSError:
            logger.warning("http_front: %s could not be written", path, exc_info=True)
            return False
    _ENDED[key] = None
    if grant.carried:
        grant.carried.pop(session_id, None)
    changed(grant)
    if path is not None and len(_ENDED) > _ENDED_MAX:
        await _drop_gone(path)
    return True


async def _drop_gone(path: Path) -> None:
    from kiro_crew.mcp_gateway import http_front as front

    if not front._STATE.get("regrant_done", True):
        return  # the grants of the daemon before are not all back yet
    try:
        gone, kept = await asyncio.to_thread(_compact, path, front._GRANTS)
    except OSError:
        logger.warning("http_front: %s could not be rewritten", path, exc_info=True)
        return
    _ENDED.update(kept)  # the marks first: no id is without one or the other
    for key in gone:
        _ENDED.pop(key, None)


def is_ended(grant: Any, session_id: str) -> bool:
    key = _ended_key(grant, session_id)
    return key in _ENDED or (key[0], _WHOLE) in _ENDED


def digest(result: Any) -> str:
    return hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()[:32]


def changed(grant: Any) -> None:
    grant.changed = next(_CHANGES)


def note_handshake(grant: Any, session: Any, reply: Any) -> None:
    """*session*'s client was given *reply* to its ``initialize``."""
    if isinstance(reply, dict) and isinstance(reply.get("result"), dict):
        session.told = digest(reply["result"])
        session.on_state_changed = functools.partial(changed, grant)
        changed(grant)


def note_answered(grant: Any, session: Any, call: "asyncio.Future[Any]") -> None:
    """:func:`note_handshake` for *call*, the ``initialize`` just answered."""
    if not call.cancelled() and call.exception() is None:
        note_handshake(grant, session, call.result())


def _sessions(grant: Any) -> dict[str, str]:
    """What *grant* knows of each session: those not rebuilt yet, then its own."""
    own = {}
    for sid, s in grant.sessions.items():
        if told := getattr(s, "told", None):
            # State a copy lost and its chat was not told of yet is owed on the next daemon too.
            had = getattr(s, "stateful", False) or getattr(s, "state_lost", False)
            own[sid] = told + _HAD_STATE * had
    known = {**(grant.carried or {}), **own}
    return {sid: told for sid, told in known.items() if not is_ended(grant, sid)}


def answer(grants: Any, since: Any) -> dict[str, Any]:
    """The answer to the gateway's ask: what changed after *since* (all, when it names none).

    Each distinct ``initialize`` params object once, with the ``(pid, start id)`` of every
    engine that sent it: KAS sends one shape, so a thousand engines stay a small answer.
    An engine with no start id is left out: a reused pid could match it.
    """
    after = since if type(since) is int else 0
    groups: dict[str, Any] = {}
    sessions: dict[str, Any] = {}
    newest = after
    for g in grants:
        if g.changed <= after and after:
            continue
        newest = max(newest, g.changed)
        if g.init_params and g.pid_start_id is not None:
            group = groups.setdefault(json.dumps(g.init_params, sort_keys=True), {})
            group.setdefault("init_params", g.init_params)
            group.setdefault("engines", {})[(g.pid, g.pid_start_id)] = None
        if g.stub_session_token and g.changed:
            # Named with none too: what the gateway holds is replaced by it.
            sessions[g.stub_session_token] = _sessions(g)
    return {
        "type": "http-handshakes",
        "handshakes": [dict(v, engines=list(v["engines"])) for v in groups.values()],
        SESSIONS_FIELD: sessions,
        "seq": newest,
    }


def take(grant: Any, frame: dict[str, Any], cap: int) -> None:
    """Keep the sessions a re-grant *frame* carries on *grant*, the newest *cap* of them."""
    raw = frame.get(SESSIONS_FIELD)
    if not isinstance(raw, dict):
        return
    kept = {sid: told for sid, told in raw.items() if isinstance(told, str)}
    grant.carried = dict(list(kept.items())[-cap:])


def may_rebuild(grant: Any, server: str, session_id: str) -> bool:
    """Whether *session_id* may be resumed on this daemon, before anything is opened.

    Never one that is over (:func:`end_rebuilds`). Nor one the gateway had not heard of
    when the daemon died: nothing says what it was told. Kiro Crew's own servers answer
    every client alike.
    """
    if is_ended(grant, session_id) or "unread" in _ENDED_FILE:
        return False
    if grant.carried is None:
        return True  # a frame that names no sessions: nothing to judge by
    return session_id in grant.carried or server in CONTROL_PLANE


def same_handshake(grant: Any, session: Any, reply: dict[str, Any]) -> bool:
    """Whether the rebuilt *session* was answered as before the restart; noted if so.

    A per-chat one is then owed the notice that its state is gone, when the record says it
    had some or names nothing for it (``http_per_chat.PerChatSession.state_lost``).
    """
    told = (grant.carried or {}).get(session.session_id)
    if told is not None and told.rstrip(_HAD_STATE) != digest(reply["result"]):
        logger.warning(
            "http_front: %r answers its handshake differently now; the session is not resumed",
            session.server,
        )
        return False
    if hasattr(session, "state_lost"):
        session.state_lost = told is None or told.endswith(_HAD_STATE)
    note_handshake(grant, session, reply)
    return True


def kept_init(params: dict[str, Any]) -> dict[str, Any] | None:
    """*params*, or ``None`` when longer than the record keeps (``per_chat_record``).

    Every grant holds its engine's, and one answer carries them all at a restart.
    """
    from kiro_crew.mcp_gateway.per_chat_record import MAX_HANDSHAKE_KEY_BYTES

    return params if len(json.dumps(params)) <= MAX_HANDSHAKE_KEY_BYTES else None
