"""Keep each KAS session's user MCP servers its own on a shared engine process.

KAS 0.66.117 starts ONE process for a stdio server that two sessions of the same
engine process declare identically (name, command, args, env), and closes it with
the last session that holds it. On this line several chats share one engine
process (``chat_runtime_sharing``), so without a scope two chats would drive one
browser or one memory store with no caller scoping at all.

Sharing a user server across chats is the gateway's job (the person turns it on
for a server; ``mcp_gateway`` scopes each call to its caller: folders, roots, a tab
per caller, a call gate for shared state). Every other user stdio server runs once
per session, as it does on a process of its own: each one gets one more ``env``
entry, :data:`SESSION_SCOPE_ENV`, naming its session (a digest of the Crew session
key, never the key), so two sessions' declarations never match; a resume of the
same session names the same scope. What is never scoped:

* Crew's own managed servers (``MANAGED_MCP_SERVER_NAMES``) and any element that
  already carries a per-session identity: a gateway broker stub or a managed
  server stamped with the session's token (``STUB_SESSION_TOKEN_ENV``). The gateway
  decides whether those share, by the caller block;
* a remote (``url``) server that keeps no session
  (:func:`kiro_crew.mcp_remote_session_fabric.keeps_no_session`), below.

KAS shares a remote server's connection by the same rule, and with it the server's
``Mcp-Session-Id``: one chat's login and state on a server that keeps them per session
were another chat's (three chats, one id; one id each on an engine of their own). So a
remote server gets the same ``env`` entry. KAS counts an http entry's ``env`` in the
digest it shares connections by (``connectionConfigDigest``) and sends it nowhere, and
leaves it out of the digest a sign-in is stored under (``connectionHash``: the url, the
headers and the OAuth config), so every chat's connection reads the one stored sign-in.
A header or a query parameter would split the connection too, and would lose the
sign-in. The session array has no ``env`` for an http element and needs none: the only
ones there are the gateway's own (``mcp_gateway.http_session``), each with its session's
token in a header.

A session that sits on its parent's process (a ``spawn_run`` sub-agent, a workflow
step on its chat's process) is scoped by its root chat's key instead
(:func:`share_parent_scope`), so it joins that chat's user servers as on main,
where the engine dedupes them across a chat and its children; KAS still keeps
different folders apart. Two chats keep two scopes.

Every scoped stdio server is then handed to KAS through the lazy launcher
(:mod:`kiro_crew.acp.kas_mcp_lazy_launch`) in its session mode, unless its env opts
out (``KIROCREW_MCP_LAZY=off``). The server still starts with the session, for its
handshake and lists. Before its first call that may keep state, the launcher stops
it once the session has been quiet for ``kas_mcp_lazy.SESSION_IDLE_SECS`` (20 s)
and starts it again for that call; from that call on it keeps the process until the
session ends. The launcher itself is one process per session per server, for the
whole session.
"""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from collections.abc import Mapping
from typing import Any

from kiro_crew import mcp_remote_session_fabric
from kiro_crew.acp import kas_mcp_lazy_launch
from kiro_crew.acp.kas_agents_mcp_servers import MANAGED_MCP_SERVER_NAMES
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV

#: The env entry that makes one session's declaration of a server differ from another's.
SESSION_SCOPE_ENV = "KIROCREW_MCP_SESSION_SCOPE"


#: Child session key -> the key whose scope it takes, for a child placed on its
#: parent's process. Bounded; a key is never reused, so an evicted entry costs a
#: resume of a very old child its join, never another chat's servers.
_PARENT_SCOPES: "OrderedDict[str, str]" = OrderedDict()
_PARENT_SCOPES_MAX = 8192
_PARENT_SCOPES_LOCK = threading.Lock()
#: Most parent hops followed: a sub-agent of a sub-agent of a chat is two.
_MAX_HOPS = 16


def share_parent_scope(child_key: str, parent_key: str) -> None:
    """Scope *child_key*'s user servers as *parent_key*'s: it runs on that process.

    Called by the two places that open a child's session on its parent's own
    process (``subagent_manager.run_start._create_shared_session_impl``,
    ``SessionAllocationService.open_task_session`` with a chosen runtime). A child
    that does not join keeps its own scope.
    """
    if not child_key or not parent_key or child_key == parent_key:
        return
    with _PARENT_SCOPES_LOCK:
        _PARENT_SCOPES.pop(child_key, None)
        _PARENT_SCOPES[child_key] = parent_key
        while len(_PARENT_SCOPES) > _PARENT_SCOPES_MAX:
            _PARENT_SCOPES.popitem(last=False)


#: Scope owner key -> {lazy cache key: the ``--gen`` it last declared}. A child on
#: the owner's process declares the same, so the engine's dedupe joins them (and it
#: stays with its parent's copy when the lists later change). Bounded as above.
_OWNER_GENERATIONS: "OrderedDict[str, dict[str, str]]" = OrderedDict()


def note_owner_generations(owner_key: str, generations: Mapping[str, str]) -> None:
    """Record the generations scope owner *owner_key* has just declared."""
    with _PARENT_SCOPES_LOCK:
        _OWNER_GENERATIONS.pop(owner_key, None)
        _OWNER_GENERATIONS[owner_key] = dict(generations)
        while len(_OWNER_GENERATIONS) > _PARENT_SCOPES_MAX:
            _OWNER_GENERATIONS.popitem(last=False)


def owner_generations(owner_key: str) -> dict[str, str]:
    """The generations *owner_key* last declared (empty when it has not)."""
    with _PARENT_SCOPES_LOCK:
        return dict(_OWNER_GENERATIONS.get(owner_key) or {})


def scope_owner(session_key: str) -> str:
    """The key whose scope *session_key* takes: its root chat's on a shared parent."""
    key, seen = session_key, {session_key}
    with _PARENT_SCOPES_LOCK:
        for _ in range(_MAX_HOPS):
            parent = _PARENT_SCOPES.get(key)
            if not parent or parent in seen:
                break
            seen.add(parent)
            key = parent
    return key


def session_scope(session_key: str) -> str:
    """The value :data:`SESSION_SCOPE_ENV` carries for *session_key* (a digest)."""
    return hashlib.sha256(session_key.encode("utf-8", "replace")).hexdigest()[:32]


def _is_stdio(entry: Mapping[str, Any]) -> bool:
    command = entry.get("command")
    return isinstance(command, str) and bool(command) and not entry.get("url")


#: Remote servers whose latest declaration carried no scope: one connection of the engine
#: serves every chat that declares one. Bounded by the names in the person's own config.
_SHARED_REMOTES: set[str] = set()


def chats_share_remote(server_name: str) -> bool:
    """Whether the chats of an engine share its one connection to remote *server_name*."""
    return server_name in _SHARED_REMOTES


def _keeps_a_session(entry: Mapping[str, Any]) -> bool:
    """Whether *entry* names a ``url`` and may keep state per session.

    KAS starts an entry that names a ``command`` too as a process, whatever the url says.
    """
    url = entry.get("url")
    if not isinstance(url, str) or not url:
        return False
    return bool(entry.get("command")) or not mcp_remote_session_fabric.keeps_no_session(url)


def _scoped_element(element: dict[str, Any], scope: str) -> dict[str, Any]:
    """An ACP session-array element (``env`` is a list of ``{name, value}``)."""
    raw = element.get("env")
    env = [e for e in raw if isinstance(e, dict)] if isinstance(raw, list) else []
    names = {e.get("name") for e in env}
    if (
        STUB_SESSION_TOKEN_ENV in names
        or element.get("name") in MANAGED_MCP_SERVER_NAMES
        or not _is_stdio(element)
        or kas_mcp_lazy_launch.is_wrapped(element)
    ):
        return element
    env_map = {str(e.get("name")): e.get("value") for e in env}
    out = dict(element)
    out["env"] = [e for e in env if e.get("name") != SESSION_SCOPE_ENV] + [
        {"name": SESSION_SCOPE_ENV, "value": scope}
    ]
    return _lazy(out, env_map, kas_mcp_lazy_launch.MODE_SESSION)


def _scoped_block_entry(name: str, entry: Any, scope: str) -> Any:
    """A ``customAgents`` ``mcpServers`` entry (``env`` is a mapping)."""
    if not isinstance(entry, dict) or name in MANAGED_MCP_SERVER_NAMES:
        return entry
    remote = _keeps_a_session(entry)
    if remote:
        _SHARED_REMOTES.discard(name)
    elif entry.get("url"):
        _SHARED_REMOTES.add(name)
    if not remote and (not _is_stdio(entry) or kas_mcp_lazy_launch.is_wrapped(entry)):
        return entry
    env = entry.get("env")
    env = dict(env) if isinstance(env, dict) else {}
    if STUB_SESSION_TOKEN_ENV in env:
        return entry
    env[SESSION_SCOPE_ENV] = scope
    out = dict(entry)
    out["env"] = env
    if remote:
        return out
    return _lazy(out, env, kas_mcp_lazy_launch.MODE_SESSION)


def _lazy(entry: dict[str, Any], env: Mapping[str, Any], mode: str) -> dict[str, Any]:
    """*entry* through the lazy launcher, unless its env opts out."""
    if kas_mcp_lazy_launch.opted_out(env):
        return entry
    return kas_mcp_lazy_launch.wrapped(entry, mode, ignored_env=(SESSION_SCOPE_ENV,))


def scope_stdio_servers(
    custom_agents: list[dict[str, Any]] | None,
    mcp_servers: list[dict[str, Any]],
    session_key: str,
) -> tuple[list[dict[str, Any]] | None, list[dict[str, Any]]]:
    """*custom_agents* and *mcp_servers* with every unscoped user server scoped.

    Copies what it changes: the agent batch and the array may be cached and
    shared with another session. An empty *session_key* scopes nothing, since
    there is no session to name.
    """
    if not session_key:
        return custom_agents, mcp_servers
    scope = session_scope(scope_owner(session_key))
    servers = [_scoped_element(e, scope) if isinstance(e, dict) else e for e in mcp_servers]
    if not custom_agents:
        return custom_agents, servers
    agents: list[dict[str, Any]] = []
    for descriptor in custom_agents:
        declared = descriptor.get("mcpServers") if isinstance(descriptor, dict) else None
        if not isinstance(declared, dict) or not declared:
            agents.append(descriptor)
            continue
        copied = dict(descriptor)
        copied["mcpServers"] = {
            name: _scoped_block_entry(name, entry, scope) for name, entry in declared.items()
        }
        agents.append(copied)
    return agents, servers
