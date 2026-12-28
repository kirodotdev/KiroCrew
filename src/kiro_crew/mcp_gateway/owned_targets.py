"""MCP servers the gateway owns: started by the daemon for a session with no stub of them.

An MCP event subscription reaches a server through a holder that registers as the
session's caller with the Register ``describe-session`` returns
(:mod:`kiro_crew.mcp_gateway.event_holder`). For a server in a chat's agent spec that is
the Register of the chat's own stub. A server in :data:`OWNED_TARGETS` is in no spec: the
daemon answers ``describe-session`` for it from the constants here, so its backend is
started by the first holder that registers (a ``subscribe`` or a ``list(kind=sources)``),
never at gateway start, and it idles out with the pool once the last holder is gone.

Each limit is held at one place:

* Only a name in :data:`OWNED_TARGETS` (``kirocrew-watch``), and only while the gateway
  lists it in :data:`OFFER_ENV`. The gateway lists it only with
  ``mcp_gateway.event_subscriptions.enabled`` on and when no agent spec or ``mcp.json``
  of the user defines that name (:func:`user_defined_names`). The daemon also drops a
  name a ``KIROCREW_MCP_TARGET_`` mapping serves (:func:`offered_names`): the user's own
  server wins, and is launched as theirs, with no ``gh`` path.
* The Register and the ``initialize`` are built from constants
  (:func:`owned_register`, :func:`owned_initialize`). Only the session key and the
  channel of the session's attested caller go into them.
* The daemon accepts a Register for an owned name only from its owning gateway, as a
  holder, with exactly these constants (:func:`owned_register_refusal`).
* The launch is a code constant, so no launch approval is asked for it
  (:func:`owned_launch`), and ``_KIROCREW_GH_PREVALIDATED`` goes into this backend's
  environment only (:func:`owned_env`).

Whether a chat may use the server at all (the owner's ``gh`` sign-in) is the gateway's
question, asked before each request a holder sends
(``dashboard.mcp_event_sink``).
"""

from __future__ import annotations

import os
import time
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

#: The daemon env variable the gateway lists the owned names it offers in, comma-separated.
OFFER_ENV = "KIROCREW_MCP_OWNED_TARGETS"
#: ``PoolKey`` fields of every owned Register. Constants, not hashes of a launch: the
#: launch is the daemon's (:func:`owned_launch`), so a stored holder Register stays valid
#: across an upgrade that moves the interpreter.
_COMMAND_ARGS_HASH = "kirocrew-owned-target:v1"
_EFFECTIVE_ENV_HASH = "kirocrew-owned-target:v1"
_BINARY_VERSION = "kirocrew-owned-target:v1"
#: The protocol version the holder's ``initialize`` names (the shim's handshake era).
_PROTOCOL_VERSION = "2025-06-18"


@dataclass(frozen=True)
class OwnedTarget:
    """One server the gateway owns: the module it runs and whether it may run ``gh``."""

    module: str
    #: Whether the backend's environment gets the gateway's validated ``gh`` path.
    gh: bool


#: The one table of owned servers. A name here is never in an agent spec Kiro Crew writes.
OWNED_TARGETS: Mapping[str, OwnedTarget] = {
    "kirocrew-watch": OwnedTarget(module="kirocrew_watch", gh=True),
}


def _stem(name: str) -> str:
    from kiro_crew.mcp_gateway.launch_approval import target_stem

    return target_stem(name)


def offer_env(names: Iterable[str]) -> dict[str, str]:
    """The daemon env entry for *names* (only table names), or ``{}`` for none."""
    offered = sorted(n for n in set(names) if n in OWNED_TARGETS)
    return {OFFER_ENV: ",".join(offered)} if offered else {}


def offered_names(env: Mapping[str, str] | None = None) -> frozenset[str]:
    """The owned names this daemon serves: listed in :data:`OFFER_ENV`, in the table, and
    not served by a ``KIROCREW_MCP_TARGET_`` mapping (the user's own server of that name)."""
    from kiro_crew.mcp_gateway.launch_approval import target_env_stem

    source = os.environ if env is None else env
    listed = {n.strip() for n in str(source.get(OFFER_ENV, "")).split(",")}
    user_stems = {stem for key in source if (stem := target_env_stem(key))}
    return frozenset(n for n in listed if n in OWNED_TARGETS and _stem(n) not in user_stems)


def owned_register(name: str, session_key: str, channel_id: str) -> dict[str, Any]:
    """The Register a holder of *session_key* sends for owned server *name*.

    Every field is a constant except the session key and the channel, which are the
    session's attested caller's (``daemon.session_describe``)."""
    os_uid = getattr(os, "getuid", lambda: 0)()
    return {
        "type": "register",
        "server_name": name,
        "command_args_hash": _COMMAND_ARGS_HASH,
        "effective_env_hash": _EFFECTIVE_ENV_HASH,
        "work_dir": "",
        "binary_version": _BINARY_VERSION,
        "os_uid": os_uid,
        "poolable": True,
        "agent_name": "",
        "session_key": session_key,
        "channel_id": channel_id,
    }


def owned_initialize() -> dict[str, Any]:
    """The ``initialize`` request a holder of an owned server sends."""
    return {
        "jsonrpc": "2.0",
        "id": 0,
        "method": "initialize",
        "params": {
            "protocolVersion": _PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "kiro-crew-events", "version": "1"},
        },
    }


def is_owned_pool_key(pool_key: Any, env: Mapping[str, str] | None = None) -> bool:
    """Whether *pool_key* is the pool key of an offered owned server, field for field."""
    name = getattr(pool_key, "server_name", None)
    return (
        isinstance(name, str)
        and name in offered_names(env)
        and getattr(pool_key, "command_args_hash", None) == _COMMAND_ARGS_HASH
        and getattr(pool_key, "effective_env_hash", None) == _EFFECTIVE_ENV_HASH
        and getattr(pool_key, "binary_version", None) == _BINARY_VERSION
        and getattr(pool_key, "work_dir", None) == ""
        and getattr(pool_key, "os_uid", None) == getattr(os, "getuid", lambda: 0)()
    )


def is_owned_register(register: Mapping[str, Any]) -> bool:
    """Whether *register* is a Register this module builds (:func:`owned_register`), in
    the gateway too, where nothing is offered: the user's own server of an owned name
    registers with its own launch hashes."""
    return (
        register.get("server_name") in OWNED_TARGETS
        and register.get("command_args_hash") == _COMMAND_ARGS_HASH
        and register.get("effective_env_hash") == _EFFECTIVE_ENV_HASH
        and register.get("binary_version") == _BINARY_VERSION
    )


def owned_register_refusal(
    register: Mapping[str, Any], pool_key: Any, *, holder: bool, from_owner: bool
) -> str:
    """Why the daemon refuses *register* for an offered owned name, or ``""``.

    Only the owning gateway's holder may register one, and only with the constants of
    :func:`owned_register`: no chat process can reach the owned backend itself."""
    if not from_owner:
        return "an owned server is registered only by the gateway"
    if not holder:
        return "an owned server is registered only by an events holder"
    if register.get("poolable") is not True or not is_owned_pool_key(pool_key):
        return "the Register is not the owned server's"
    return ""


def owned_launch(name: str) -> tuple[str, list[str]]:
    """The command and args the daemon runs for owned server *name*: this interpreter,
    isolated, on the server's module. A code constant, so no launch approval is asked."""
    from kiro_crew import platform_compat

    argv = platform_compat.isolated_python_argv("-P", "-m", OWNED_TARGETS[name].module)
    return argv[0], list(argv[1:])


def owned_env(name: str, env: dict[str, str]) -> dict[str, str]:
    """*env* for owned server *name*'s backend: with the validated ``gh`` handoff for a
    server that runs ``gh``, and never the offer list. The handoff is validated at each
    spawn, outside the sandbox, with no cached path, under the monitor rule in force
    (``monitoring.provider_cli.prevalidated_monitor_gh_env``), so a respawn after a ``gh``
    upgrade checks and pins the new file. When no ``gh`` passes, the handoff is left out
    and the server's own read answers the setup error."""
    from kiro_crew.github_runner import GH_PREVALIDATED_ENV
    from kiro_crew.monitoring.provider_cli import (
        GH_PREVALIDATED_RULE_ENV,
        prevalidated_monitor_gh_env,
    )

    out = dict(env)
    for key in (OFFER_ENV, GH_PREVALIDATED_ENV, GH_PREVALIDATED_RULE_ENV):
        out.pop(key, None)
    if OWNED_TARGETS[name].gh:
        out.update(prevalidated_monitor_gh_env())
    return out


#: How far back the daemon keeps an owned backend's deaths, for the gateway to read.
DEATH_WINDOW_SECS = 600.0
#: The daemon's record of owned backends' deaths: wall times, newest last. Daemon only.
_DEATHS: dict[str, deque[float]] = {}
#: The last pid recorded per server, so one death named twice counts once.
_LAST_PID: dict[str, object] = {}


def note_death(server: str, now: float | None = None, *, pid: object = None) -> None:
    """Record that the backend of owned *server* died (any other name is ignored).

    Called where the daemon names a death it did not cause
    (``backend_liveness._report_backend_exit``)."""
    if server not in OWNED_TARGETS or server not in offered_names():
        return  # Not an owned server this daemon serves (the user's own, or the switch off).
    if pid is not None and _LAST_PID.get(server) == pid:
        return
    _LAST_PID[server] = pid
    _DEATHS.setdefault(server, deque(maxlen=64)).append(time.time() if now is None else now)


def recent_deaths(now: float | None = None) -> dict[str, list[float]]:
    """Each owned server's deaths within :data:`DEATH_WINDOW_SECS`, for the ``stats``
    reply (``owned_deaths``). Empty when none died."""
    now = time.time() if now is None else now
    out: dict[str, list[float]] = {}
    for server, deaths in _DEATHS.items():
        while deaths and now - deaths[0] > DEATH_WINDOW_SECS:
            deaths.popleft()
        if deaths:
            out[server] = list(deaths)
    return out


def user_defined_names(names: Iterable[str] = OWNED_TARGETS) -> frozenset[str]:
    """The owned *names* that an agent spec or an ``mcp.json`` of the user defines.

    Read at broker start. An unreadable spec or file counts as defining every name, so
    a read error never hands an owned server a name the user may have taken. Blocking.
    """
    wanted = set(names)
    found: set[str] = set()
    try:
        for servers in _user_server_maps():
            found.update(n for n in servers if n in wanted)
    except Exception:  # noqa: BLE001 - unknown is "taken": the owned server stays off
        return frozenset(wanted)
    return frozenset(found)


def _user_server_maps() -> Iterable[Mapping[str, Any]]:
    """Every ``mcpServers`` map the rewriter reads: the agent and crewmate specs it
    rewrites (``launch_resolve.rewrite_kwargs``) and the two ``mcp.json`` files it merges.
    Raises on a file it cannot read, which :func:`user_defined_names` reads as taken."""
    import json

    from kiro_crew.agent import _kiro_mcp_json
    from kiro_crew.agent_discovery import read_agent_spec_strict
    from kiro_crew.config.paths import data_home, kiro_agents_dir, mate_agents_dir

    for path in (_kiro_mcp_json(), data_home() / "mcp.json"):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        servers = raw.get("mcpServers") if isinstance(raw, dict) else None
        if isinstance(servers, dict):
            yield servers
    for folder in (kiro_agents_dir(), mate_agents_dir()):
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if path.suffix not in (".json", ".md") or path.name.startswith("._"):
                continue
            spec = read_agent_spec_strict(
                path, operation="mcp_owned_target_names", source="mcp_gateway"
            )
            servers = spec.get("mcpServers") if isinstance(spec, dict) else None
            if isinstance(servers, dict):
                yield servers
