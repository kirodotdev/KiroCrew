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

Pure bookkeeping, no I/O except the liveness probe of a recorded pid and the
walk that finds a runtime's engine when a session is recorded.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Iterable, Mapping, MutableMapping
from dataclasses import dataclass
from typing import Any

from kiro_crew.acp.kas_agents_mcp_servers import MANAGED_MCP_SERVER_NAMES
from kiro_crew.acp.loopback_peer import engine_pid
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


# pid -> token -> server name -> Launch
_TABLE: MutableMapping[int, dict[str, dict[str, Launch]]] = {}
_LOCK = threading.Lock()
_GOVERNED = threading.Event()


def register(pid: int | None, elements: Iterable[Any], cwd: str) -> int:
    """Record the marked control-plane elements one session sends to the runtime at *pid*.

    *pid* is the process the gateway started. The record is kept under that
    runtime's engine pid (:func:`kiro_crew.acp.loopback_peer.engine_pid`), which
    is another process under the sandbox launcher and on the kiro-cli relay.

    Called before the ``session/new`` or ``session/load`` request goes out, since
    the engine resolves the catalog entry while it serves that request. Only a
    marked element that carries a session token is recorded. Returns the count.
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
    engine = engine_pid(pid)
    with _LOCK:
        _TABLE.setdefault(engine, {})[token] = launches
    return len(launches)


def forget(token: str) -> None:
    """Drop the session named by *token* (its handle is torn down)."""
    if not token:
        return
    with _LOCK:
        for pid in list(_TABLE):
            _TABLE[pid].pop(token, None)
            if not _TABLE[pid]:
                del _TABLE[pid]


def _alive(pid: int) -> bool:
    if os.name == "nt":
        # shortcut: Windows has no signal-0 probe; a dead pid is pruned when its
        # handle is torn down (forget). Upgrade with OpenProcess if pids recycle.
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def candidate_pids() -> frozenset[int]:
    """The engine pids that currently have a recorded session, dead ones pruned."""
    with _LOCK:
        for pid in [p for p in _TABLE if not _alive(p)]:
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
        (launches,) = sessions.values()
        return launches.get(server)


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


def host_is_registry_governed() -> bool:
    """Whether this host runs KAS under an MCP registry: the declaration or a status frame."""
    if _GOVERNED.is_set():
        return True
    try:
        from kiro_crew.config import KiroCrewConfig  # noqa: PLC0415

        return bool(KiroCrewConfig.load().agent.mcp_registry_mode)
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
    with _LOCK:
        _TABLE.clear()
    _GOVERNED.clear()
