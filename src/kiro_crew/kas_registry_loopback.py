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
hosts exactly one session (:mod:`kiro_crew.loopback_peer`). It then runs the
very stdio launch, session token included, that the element named. This module
holds that table.

Recording a session is bookkeeping with no I/O, so it adds nothing to a session
start. The process table is read in one place, :func:`candidate_pids`, which
the site calls off the event loop.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable, Mapping, MutableMapping
from dataclasses import dataclass, field
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.loopback_peer import engine_pid
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS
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
        and element.get("name") in KIROCREW_BIN_MCP_SERVERS
        and bool(element.get("command"))
    )


def harness_marks_pointers(harness: object) -> bool:
    """:func:`marks_pointers` for the engine *harness* last spawned; False on another host's."""
    bundle = getattr(harness, "bundle_engine_version", "")
    version = bundle or getattr(harness, "relay_engine_version", "")
    return isinstance(version, str) and marks_pointers(version, relay=not bundle)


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
    launches: dict[str, Launch]
    #: The ACP session id; ``""`` until ``session/new`` has answered.
    session_id: str
    #: The channel its chat runs in, from the session's start (or its re-key).
    channel_id: str = ""


@dataclass
class _Runtime:
    """One process the gateway started: its sessions, and the engine found below it."""

    #: The started process's start id at spawn. A pid is a number the host reuses.
    started: str | None
    #: session token -> _Session
    sessions: dict[str, _Session] = field(default_factory=dict)
    #: The engine's pid and start id once one is found below the started process;
    #: ``0`` while the started process is taken to be the engine itself.
    engine: int = 0
    engine_started: str | None = None


# started pid -> _Runtime
_TABLE: dict[int, _Runtime] = {}
_LOCK = threading.Lock()
#: Set while this gateway holds the loopback listener (the site sets and clears
#: it). The site binds only where ``agent.mcp_registry_mode`` is declared.
_LISTENING = threading.Event()


def marks_pointers(version: str | None, *, relay: bool) -> bool:
    """Whether a session on an engine at *version* sends Crew's servers as pointers.

    Only where the catalog entry they then resolve to is answered by this
    gateway: registry mode is declared and the loopback listener is held by this
    process (a port another process holds would be handed the calls), and not on
    the kiro-cli relay on Windows, where the engine below kiro-cli is not looked
    for (:func:`kiro_crew.loopback_peer.engine_pid`). Anywhere else the
    elements go out unmarked, as they did before the mark existed.
    """
    return (
        engine_resolves_session_pointers(version)
        and not (relay and platform_compat.IS_WINDOWS)
        and _LISTENING.is_set()
    )


def register(
    pid: int | None,
    elements: Iterable[Any],
    cwd: str,
    session_id: str = "",
    started: str | None = None,
    channel_id: str = "",
) -> int:
    """Record the marked control-plane elements one session sends to the runtime at *pid*.

    *channel_id* is the channel the session's chat runs in, known when the
    session starts. The site names it in its claim for a relayed child from the
    first call on: gatewayd keeps the caller a session key was first claimed
    with, so a channel learned later would never reach it.

    *pid* is the process the gateway started and *started* its start id at
    spawn; a record for another process that had the same number is dropped.

    Called before the ``session/new`` or ``session/load`` request goes out, since
    the engine resolves the catalog entry while it serves that request. Only a
    marked element that carries a session token is recorded. Returns the count.

    *session_id* is the ACP session a ``session/load`` restores. A record this
    runtime already holds for that session is replaced: a reload mints a new
    token for the same chat. So is one that never got a session id, which is a
    start that did not finish. Any other record stays, and the engine then
    hosts two sessions and is refused (:func:`resolve`).
    """
    if not pid:
        return 0
    launches: dict[str, Launch] = {}
    token = ""
    for element in elements:
        if not _is_control_plane(element):
            continue
        if ((element.get("_meta") or {}).get("kiro") or {}).get("type") != "registry":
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
    with _LOCK:
        runtime = _TABLE.get(pid)
        if runtime is None or runtime.started != started:
            runtime = _TABLE[pid] = _Runtime(started)
        sessions = runtime.sessions
        for old in [t for t, s in sessions.items() if s.session_id in ("", session_id)]:
            del sessions[old]
        sessions[token] = _Session(launches, session_id, channel_id or "")
    return len(launches)


def name_session(token: str, session_id: str) -> None:
    """Give the session recorded as *token* the id ``session/new`` answered with."""
    with _LOCK:
        for runtime in _TABLE.values():
            if token in runtime.sessions:
                runtime.sessions[token].session_id = session_id


def name_channel(token: str, channel_id: str | None) -> None:
    """Record the channel of the chat that takes over the session recorded as *token*.

    Only a re-key moves a session to another chat, and it changes the session
    key with the channel, so gatewayd takes the site's next claim whole.
    """
    with _LOCK:
        for runtime in _TABLE.values():
            if token in runtime.sessions:
                runtime.sessions[token].channel_id = channel_id or ""


def channel_of(token: str) -> str:
    """The channel recorded for *token*'s session, ``""`` when none is."""
    with _LOCK:
        for runtime in _TABLE.values():
            if token in runtime.sessions:
                return runtime.sessions[token].channel_id
    return ""


def forget(token: str = "", *, pid: int | None = None, session_id: str = "") -> None:
    """Drop the session named by *token*, or runtime *pid*'s record of ACP *session_id*.

    By token when its handle is torn down. By session id when the runtime lets
    the session go: a load the host refused has no handle, and the fresh session
    that replaces it on that runtime must not find the load's record. Only that
    runtime's record, since the same session may be loading on another one.
    """
    with _LOCK:
        for key in list(_TABLE):
            sessions = _TABLE[key].sessions
            for gone in [
                t
                for t, s in sessions.items()
                if (token and t == token)
                or (session_id and key == pid and s.session_id == session_id)
            ]:
                del sessions[gone]
            if not sessions:
                del _TABLE[key]


def _is_process(pid: int, started: str | None) -> bool:
    """Whether *pid* is alive and is still the process that had start id *started*."""
    if not platform_compat.pid_exists(pid):
        return False
    now = platform_compat.get_process_start_id(pid)
    return started is None or now is None or started == now


def candidate_pids() -> frozenset[int]:
    """The engine pids that currently have a recorded session.

    Reads the process table, so the site calls it off the event loop. A started
    pid whose process has ended, or that now names another process, is pruned.
    For each one left, the engine is the process found below it
    (:func:`kiro_crew.loopback_peer.engine_pid`), kept for as long as that
    process lives; the started pid itself stands where none is found.
    """
    with _LOCK:
        runtimes = dict(_TABLE)
    engines: set[int] = set()
    for pid, runtime in runtimes.items():
        if not _is_process(pid, runtime.started):
            with _LOCK:
                if _TABLE.get(pid) is runtime:
                    del _TABLE[pid]
            continue
        if not (runtime.engine and _is_process(runtime.engine, runtime.engine_started)):
            engine = engine_pid(pid)
            runtime.engine = engine if engine != pid else 0
            if runtime.engine:
                runtime.engine_started = platform_compat.get_process_start_id(engine)
        engines.add(runtime.engine or pid)
    return frozenset(engines)


def _sessions_of(pid: int) -> dict[str, _Session]:
    """The sessions of the runtime whose engine is *pid*; the lock is held."""
    for started_pid, runtime in _TABLE.items():
        if (runtime.engine or started_pid) == pid:
            return runtime.sessions
    return {}


def resolve(pid: int, server: str) -> Launch | None:
    """The launch *server* runs for the one session engine *pid* hosts, else None.

    None when the pid hosts no recorded session or more than one: a shared
    engine process cannot be told apart per session from its TCP peer, so it is
    refused rather than handed one of its sessions' identities.
    """
    with _LOCK:
        sessions = _sessions_of(pid)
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
        return token in _sessions_of(pid)


def set_listening(held: bool) -> None:
    """Record whether this gateway holds the loopback listener."""
    if held and not _LISTENING.is_set():
        logger.info(
            "registry mode is declared and the loopback site is up; KAS sessions now "
            "start one per engine process so the site can attest them"
        )
    if held:
        _LISTENING.set()
    else:
        _LISTENING.clear()


def host_is_registry_governed() -> bool:
    """Whether this gateway serves Crew's servers to KAS under an MCP registry.

    True while it holds the loopback listener, which it binds at start only
    where ``agent.mcp_registry_mode`` is declared. An in-memory flag: the sharing
    decisions that ask run on the event loop.
    """
    return _LISTENING.is_set()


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
    with _LOCK:
        _TABLE.clear()
    _LISTENING.clear()
