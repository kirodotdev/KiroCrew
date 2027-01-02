"""Declare a new KAS session's stdio servers with the lists they have now.

The launchers write each server's lists to a cache file
(``kas_mcp_lazy_launch.cache_dir()/KEY.json``) that nothing answers a session from:
the agent sandbox can write it. The declaration carries only the generation of those
lists (``kas_mcp_lazy_launch.list_generation``, a bounded read), so KAS, which keeps
one connection and one tool list per identical declaration, gives a session a new
connection when the lists changed.

The file is only as current as its last answer from the server. A running
server's launcher listens on a socket while it runs (``kas_mcp_lazy._AskSocket``),
and a session start asks it there for every list again before the declaration is
made, so the generation is that of the server's lists at the session's start. A
chat opened a second after the server changed its tool otherwise got the old
generation, the old connection and the dropped tool.

A server that runs nowhere is declared with the generation of the lists it gave
when it last ran; its launcher answers a session only from the server it starts.
POSIX only: on Windows nothing listens and the declaration keeps the file's
generation.
"""

from __future__ import annotations

import asyncio
import os
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from kiro_crew import kas_mcp_lazy, platform_compat
from kiro_crew.acp import kas_mcp_lazy_launch
from kiro_crew.acp.kas_mcp_session_scope import (
    note_owner_generations,
    owner_generations,
    scope_owner,
    scope_stdio_servers,
)
from kiro_crew.cpu_lane import outliving_task
from kiro_crew.edition_locks import runtime_fabric_on

#: The longest a session start waits for running launchers' answers, all keys together.
ASK_WAIT_SECS = 2.0
#: How many running launchers of one key a start tries before it keeps the file.
_TRIES = 3
#: The most entries a start lists under ``live/``: one socket per running server
#: per session, so 1000 sessions of 11 servers is 11,000.
LIVE_SCAN_MAX = 65536

#: The ask in flight per (event loop, key): starts that arrive meanwhile share it.
_IN_FLIGHT: dict[tuple[int, str], asyncio.Task[bool]] = {}


def running_launchers(key: str) -> list[Path]:
    """Up to ``_TRIES`` sockets of *key*'s running launchers, newest first. Off the loop."""
    live = kas_mcp_lazy_launch.cache_dir() / kas_mcp_lazy.LIVE_DIR
    prefix = key[: kas_mcp_lazy.LIVE_KEY_CHARS] + "."
    try:
        # The sandbox can write this folder: a link at it is refused, and a folder
        # past the bound is not listed at all (no ask; the file's generation stands).
        with platform_compat.pinned_directory(live) as folder:
            listed = folder.names_bounded(LIVE_SCAN_MAX)
    except OSError:
        return []
    names = [n for n in listed or () if n.startswith(prefix)][: _TRIES * 2]
    found: list[tuple[float, Path]] = []
    for name in names:
        path = live / name
        try:
            info = path.lstat()
        except OSError:
            continue
        if stat.S_ISSOCK(info.st_mode):  # a link is no launcher's socket
            found.append((info.st_mtime, path))
    return [p for _, p in sorted(found, key=lambda item: item[0], reverse=True)][:_TRIES]


def _remove(path: Path) -> None:
    """Remove the socket *path* from the folder itself, never through a link at its name."""
    with platform_compat.pinned_directory(path.parent) as folder:
        folder.unlink(path.name)


async def _ask_one(path: Path) -> bool | None:
    """Whether the launcher at *path* asked its server again; ``None`` when none listens
    there and its socket file is now gone."""
    # Each wait is bounded (a timeout is an OSError): a launcher that never answers
    # would hold the ask every start of its key joins, and the next one is never asked.
    # The bound is the launcher's own wait for its server plus a second, never less.
    bound = kas_mcp_lazy._ASK_ANSWER_SECS + 1.0
    try:
        connect = asyncio.open_unix_connection(str(path))
        reader, writer = await asyncio.wait_for(connect, bound)
    except ConnectionRefusedError:
        # A launcher that was killed leaves its socket file behind. It gave the name only
        # once it listened, and none takes it again (``kas_mcp_lazy._AskSocket``).
        try:
            await asyncio.to_thread(_remove, path)
        except OSError:
            return False
        return None
    except OSError:
        return False
    try:
        line = await asyncio.wait_for(reader.readline(), bound)
    except OSError:
        line = b""
    finally:
        writer.close()
    return line.strip() == b"1"


async def _ask(key: str) -> bool:
    # A gateway that was killed leaves one dead socket per launcher, and a scan looks at
    # a few names only: while it finds dead ones, which are removed, look again.
    asked: set[Path] = set()
    while True:
        removed = False
        for path in await asyncio.to_thread(running_launchers, key):
            if path in asked:
                continue
            answer = await _ask_one(path)
            if answer:
                return True
            if answer is None:
                removed = True
            else:
                asked.add(path)
        if not removed or len(asked) >= _TRIES:
            return False


def _shared_ask(key: str) -> asyncio.Task[bool]:
    # shortcut: a start joins an ask begun just before it, which a change made in
    # between those two moments can miss; a start of its own per session would ask
    # each running server once per session start. Shared, it is no one start's work
    # (``outliving_task``).
    slot = (id(asyncio.get_running_loop()), key)
    task = _IN_FLIGHT.get(slot)
    if task is None or task.done():
        task = outliving_task(_ask(key))
        _IN_FLIGHT[slot] = task
        task.add_done_callback(
            lambda done: _IN_FLIGHT.pop(slot, None) if _IN_FLIGHT.get(slot) is done else None
        )
    return task


def _declarations(
    custom_agents: list[dict[str, Any]] | None, mcp_servers: list[Any]
) -> list[dict[str, Any]]:
    found = [e for e in mcp_servers if isinstance(e, dict)]
    for descriptor in custom_agents or ():
        declared = descriptor.get("mcpServers") if isinstance(descriptor, dict) else None
        if isinstance(declared, dict):
            found.extend(e for e in declared.values() if isinstance(e, dict))
    return found


async def scoped_current(
    custom_agents: list[dict[str, Any]] | None,
    mcp_servers: list[Any],
    session_key: str,
) -> tuple[list[dict[str, Any]] | None, list[Any]]:
    """``scope_stdio_servers``, then :func:`current_lists`: a KAS session's declarations.

    A child sharing its parent's scope declares each server with the generation its
    scope owner was declared with, so the engine joins it to the parent's copy.
    With the Runtime Fabric off the declarations go as they are, as on main: no scope,
    no lazy launcher.
    """
    if not runtime_fabric_on():
        return custom_agents, mcp_servers
    scoped = await asyncio.to_thread(scope_stdio_servers, custom_agents, mcp_servers, session_key)
    owner = scope_owner(session_key) if session_key else ""
    if owner and owner != session_key:
        return await current_lists(*scoped, generations=owner_generations(owner))
    out = await current_lists(*scoped)
    if owner:
        gens = {
            k: g
            for e in _declarations(*out)
            if (k := kas_mcp_lazy_launch.declared_key(e))
            and (g := kas_mcp_lazy_launch.declared_generation(e))
        }
        note_owner_generations(owner, gens)
    return out


async def current_lists(
    custom_agents: list[dict[str, Any]] | None,
    mcp_servers: list[Any],
    generations: Mapping[str, str] | None = None,
) -> tuple[list[dict[str, Any]] | None, list[Any]]:
    """*custom_agents* and *mcp_servers* with each lazily launched server declared
    with the generation of its lists now, or the one *generations* names for its
    key. Copies what it changes."""
    keys = {
        k
        for e in _declarations(custom_agents, mcp_servers)
        if (k := kas_mcp_lazy_launch.declared_key(e))
    }
    if not keys or (os.name == "nt" and not generations):
        return custom_agents, mcp_servers
    unnamed = sorted(keys - set(generations or ())) if os.name != "nt" else []
    if unnamed:
        asks = [asyncio.shield(_shared_ask(k)) for k in unnamed]
        try:
            await asyncio.wait_for(asyncio.gather(*asks, return_exceptions=True), ASK_WAIT_SECS)
        except asyncio.TimeoutError:
            pass
    return await asyncio.to_thread(_with_generations, custom_agents, mcp_servers, generations)


def _with_generations(
    custom_agents: list[dict[str, Any]] | None,
    mcp_servers: list[Any],
    generations: Mapping[str, str] | None = None,
) -> tuple[list[dict[str, Any]] | None, list[Any]]:
    def current(entry: dict[str, Any]) -> dict[str, Any]:
        return kas_mcp_lazy_launch.with_current_generation(entry, generations)

    servers = [current(e) if isinstance(e, dict) else e for e in mcp_servers]
    if not custom_agents:
        return custom_agents, servers
    agents: list[dict[str, Any]] = []
    for descriptor in custom_agents:
        declared = descriptor.get("mcpServers") if isinstance(descriptor, dict) else None
        if not isinstance(declared, dict):
            agents.append(descriptor)
            continue
        updated = {name: current(e) if isinstance(e, dict) else e for name, e in declared.items()}
        agents.append(descriptor if updated == declared else {**descriptor, "mcpServers": updated})
    return agents, servers
