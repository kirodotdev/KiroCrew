"""Crew's own MCP servers on a KAS session of a registry-governed account.

With an MCP registry URL on the Kiro profile the KAS engine runs in registry
access mode: it drops every server the client declares (``accessModeFilteredServers``)
and runs only catalog entries. A session-level element that carries
``_meta.kiro.type: "registry"`` is the one declaration the engine resolves
against the catalog by name (kirodotdev/Kiro#12231). Read from the pinned
engine (``@kiro/agent`` 0.66.117, ``resolveRegistryEntries`` and
``clientPointerOutsideRegistryMode``):

* registry mode: the element is replaced by the catalog entry of the same name.
  The element's own ``env`` and ``headers`` are stripped for a client-origin
  pointer, so no session token can travel with it.
* no registry: the engine falls back to the element's own launch
  (``ownServer``), env included. The marked element therefore starts exactly
  what the unmarked one starts today.

The catalog entry for each of Crew's servers is a ``streamable-http`` remote on
this machine's loopback, ``http://127.0.0.1:<LOOPBACK_PORT>/mcp/<server>``
(:mod:`kiro_crew.dashboard.registry_loopback_site`). It carries no header and no
secret. That site knows which session is calling from the TCP peer alone: the
peer's socket must belong to a KAS engine process this gateway spawned and that
hosts exactly one session (:mod:`kiro_crew.acp.loopback_peer`). It then runs the
very stdio launch, session token included, that the element named. This module
holds that table.

Bookkeeping. Its only I/O is the process table: the walk that finds a runtime's
engine when a session is recorded, and the check that a recorded pid is still
that process.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Iterable, Mapping, MutableMapping
from dataclasses import dataclass
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.acp.kas_agents_mcp_servers import MANAGED_MCP_SERVER_NAMES
from kiro_crew.acp.loopback_peer import engine_pid
from kiro_crew.executors import subprocess_executor
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV

logger = logging.getLogger(__name__)

#: First engine release whose session-level array keeps ``_meta.kiro.type``
#: (``0.66.62``, the engine kiro-cli 2.34 relays, drops it). An unknown version
#: is treated as older: the element then goes out unmarked, as before.
POINTER_MIN_ENGINE_VERSION: tuple[int, int, int] = (0, 66, 117)

#: The fixed loopback port the registry entries name. The catalog's ``url`` is
#: validated as a URL before any ``${VAR}`` is expanded, so the port cannot be a
#: variable. shortcut: one gateway per OS user per machine can hold it; a second
#: one logs that it could not bind, and its KAS sessions on a governed account
#: then start without Crew's servers, as today.
LOOPBACK_PORT = 5470
LOOPBACK_HOST = "127.0.0.1"
PATH_PREFIX = "/mcp/"

#: The loopback names added to a KAS engine's ``NO_PROXY`` so the engine dials
#: the site directly and the TCP peer is the engine itself, not a proxy.
LOOPBACK_NO_PROXY: tuple[str, ...] = ("127.0.0.1", "localhost")
NO_PROXY_KEYS: tuple[str, ...] = ("NO_PROXY", "no_proxy")


def engine_resolves_session_pointers(version: str | None) -> bool:
    """Whether an engine at *version* is known to read a session-level pointer."""
    from kiro_crew.mcp_hot_reload import parse_kiro_cli_version  # noqa: PLC0415

    parsed = parse_kiro_cli_version(version.split("-node", 1)[0]) if version else None
    return parsed is not None and parsed >= POINTER_MIN_ENGINE_VERSION


def _is_control_plane(element: Any) -> bool:
    return (
        isinstance(element, dict)
        and element.get("name") in MANAGED_MCP_SERVER_NAMES
        and bool(element.get("command"))
    )


def mark_control_plane_pointers(elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*elements* with each of Crew's own stdio elements marked as a registry pointer.

    Non-mutating. Every other element, and every key of a marked one, is kept.
    """
    out: list[dict[str, Any]] = []
    for element in elements:
        if not _is_control_plane(element):
            out.append(element)
            continue
        meta = dict(element.get("_meta") or {})
        kiro = dict(meta.get("kiro") or {})
        kiro["type"] = "registry"
        meta["kiro"] = kiro
        out.append({**element, "_meta": meta})
    return out


def _token_of(element: Mapping[str, Any]) -> str:
    for pair in element.get("env") or ():
        if isinstance(pair, Mapping) and pair.get("name") == STUB_SESSION_TOKEN_ENV:
            value = pair.get("value")
            return value if isinstance(value, str) else ""
    return ""


@dataclass(frozen=True)
class Launch:
    """The stdio launch one session's element named, as the loopback site runs it."""

    command: str
    args: tuple[str, ...]
    env: tuple[tuple[str, str], ...]
    cwd: str
    token: str


@dataclass
class _Session:
    """One recorded session: what it launches, and what says the record is stale."""

    launches: dict[str, Launch]
    #: The ACP session id; ``""`` until ``session/new`` has answered.
    session_id: str
    #: The engine's process start id when recorded. A pid is a number the host reuses.
    started: str | None


# engine pid -> session token -> _Session
_TABLE: dict[int, dict[str, _Session]] = {}
_LOCK = threading.Lock()
_GOVERNED = threading.Event()
#: Set while this gateway holds the loopback listener (the site sets and clears it).
_LISTENING = threading.Event()
#: Run once, when a status frame first shows the host is governed (the site's start).
_on_governed: Callable[[], object] | None = None


def marks_pointers(version: str | None, *, relay: bool) -> bool:
    """Whether a session on an engine at *version* sends Crew's servers as pointers.

    Only where the catalog entry they then resolve to is answered by this
    gateway: on a host under an MCP registry, with the loopback listener held by
    this process (a port another process holds would be handed the calls), and
    not on the kiro-cli relay on Windows, where the engine below kiro-cli is not
    looked for (:func:`kiro_crew.acp.loopback_peer.engine_pid`). Anywhere else
    the elements go out unmarked, as they did before the mark existed.
    """
    return (
        engine_resolves_session_pointers(version)
        and not (relay and platform_compat.IS_WINDOWS)
        and _LISTENING.is_set()
        and host_is_registry_governed()
    )


def _is_pointer(element: Any) -> bool:
    return (
        _is_control_plane(element)
        and ((element.get("_meta") or {}).get("kiro") or {}).get("type") == "registry"
    )


def register(pid: int | None, elements: Iterable[Any], cwd: str, session_id: str = "") -> int:
    """Record the marked control-plane elements one session sends to the runtime at *pid*.

    *pid* is the process the gateway started. The record is kept under that
    runtime's engine pid (:func:`kiro_crew.acp.loopback_peer.engine_pid`), which
    is another process under the sandbox launcher and on the kiro-cli relay.

    Called before the ``session/new`` or ``session/load`` request goes out, since
    the engine resolves the catalog entry while it serves that request. Only a
    marked element that carries a session token is recorded. Returns the count.

    *session_id* is the ACP session a ``session/load`` restores. A record this
    engine already holds for that session is replaced: a reload mints a new
    token for the same chat. So is one that never got a session id, which is a
    start that did not finish. Any other record stays, and the engine then
    hosts two sessions and is refused (:func:`resolve`).
    """
    if not pid:
        return 0
    launches: dict[str, Launch] = {}
    token = ""
    for element in elements:
        if not _is_pointer(element):
            continue
        element_token = _token_of(element)
        if not element_token or (token and element_token != token):
            continue
        token = element_token
        env = tuple(
            (str(p["name"]), str(p.get("value", "")))
            for p in element.get("env") or ()
            if isinstance(p, Mapping) and p.get("name")
        )
        launches[str(element["name"])] = Launch(
            command=str(element["command"]),
            args=tuple(str(a) for a in element.get("args") or ()),
            env=env,
            cwd=str(element.get("cwd") or cwd or ""),
            token=token,
        )
    if not launches:
        return 0
    engine = engine_pid(pid)
    started = platform_compat.get_process_start_id(engine)
    with _LOCK:
        sessions = _TABLE.setdefault(engine, {})
        for old in [t for t, s in sessions.items() if s.session_id in ("", session_id)]:
            del sessions[old]
        sessions[token] = _Session(launches, session_id, started)
    return len(launches)


async def register_off_loop(
    pid: int | None, elements: Iterable[Any], cwd: str, session_id: str = ""
) -> int:
    """:func:`register` for a caller on the event loop, since it reads the process table."""
    pointers = [e for e in elements if _is_pointer(e)]
    if not pointers:
        return 0
    return await asyncio.get_running_loop().run_in_executor(
        subprocess_executor(), register, pid, pointers, cwd, session_id
    )


def name_session(token: str, session_id: str) -> None:
    """Give the session recorded as *token* the id ``session/new`` answered with."""
    with _LOCK:
        for sessions in _TABLE.values():
            if token in sessions:
                sessions[token].session_id = session_id


def forget(token: str) -> None:
    """Drop the session named by *token* (its handle is torn down)."""
    if not token:
        return
    with _LOCK:
        for pid in list(_TABLE):
            _TABLE[pid].pop(token, None)
            if not _TABLE[pid]:
                del _TABLE[pid]


def _same_process(pid: int, sessions: Mapping[str, _Session]) -> bool:
    """Whether *pid* is still the engine process *sessions* were recorded for."""
    if not platform_compat.pid_exists(pid):
        return False
    now = platform_compat.get_process_start_id(pid)
    return all(s.started is None or now is None or s.started == now for s in sessions.values())


def candidate_pids() -> frozenset[int]:
    """The engine pids that currently have a recorded session.

    A pid whose process has ended, or that now names another process, is pruned.
    """
    with _LOCK:
        for pid in [p for p, sessions in _TABLE.items() if not _same_process(p, sessions)]:
            del _TABLE[pid]
        return frozenset(_TABLE)


def resolve(pid: int, server: str) -> Launch | None:
    """The launch *server* runs for the one session engine *pid* hosts, else None.

    None when the pid hosts no recorded session or more than one: a shared
    engine process cannot be told apart per session from its TCP peer, so it is
    refused rather than handed one of its sessions' identities.
    """
    with _LOCK:
        sessions = _TABLE.get(pid) or {}
        if len(sessions) != 1:
            if len(sessions) > 1:
                logger.warning(
                    "registry loopback: engine pid %s hosts %d sessions; refusing %s "
                    "(a governed host needs one session per KAS process)",
                    pid,
                    len(sessions),
                    server,
                )
            return None
        (session,) = sessions.values()
        return session.launches.get(server)


def token_live(pid: int, token: str) -> bool:
    """Whether *token* is still the recorded session of engine *pid*."""
    with _LOCK:
        return token in (_TABLE.get(pid) or {})


def note_access_mode(mode: Any) -> None:
    """Record that a KAS status frame reported registry access mode on this host."""
    if mode == "registry" and not _GOVERNED.is_set():
        _GOVERNED.set()
        logger.info(
            "the account's MCP registry is in force on this host; KAS sessions now "
            "start one per engine process so the loopback site can attest them"
        )
        if _on_governed is not None:
            _on_governed()


def when_governed(callback: Callable[[], object]) -> None:
    """Have *callback* run when a status frame first shows this host is governed."""
    global _on_governed
    _on_governed = callback


def set_listening(held: bool) -> None:
    """Record whether this gateway holds the loopback listener."""
    if held:
        _LISTENING.set()
    else:
        _LISTENING.clear()


def host_is_registry_governed() -> bool:
    """Whether this host runs KAS under an MCP registry: the declaration or a status frame."""
    if _GOVERNED.is_set():
        return True
    try:
        from kiro_crew.config import KiroCrewConfig  # noqa: PLC0415

        # ``is True``: the declared flag alone counts, never a stand-in config object.
        return KiroCrewConfig.load().agent.mcp_registry_mode is True
    except Exception:  # noqa: BLE001 - an unreadable config reads as not declared
        return False


def with_loopback_no_proxy(env: MutableMapping[str, str]) -> None:
    """Add the loopback names to both ``NO_PROXY`` spellings of *env*, in place."""
    merged = ",".join(env.get(k, "") for k in NO_PROXY_KEYS)
    entries = [e.strip() for e in merged.split(",") if e.strip()]
    for name in LOOPBACK_NO_PROXY:
        if name not in entries:
            entries.append(name)
    value = ",".join(dict.fromkeys(entries))
    for key in NO_PROXY_KEYS:
        env[key] = value


def _reset_for_tests() -> None:
    global _on_governed
    with _LOCK:
        _TABLE.clear()
    _GOVERNED.clear()
    _LISTENING.clear()
    _on_governed = None
