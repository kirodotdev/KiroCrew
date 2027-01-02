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
same session names the same scope. Never scoped: Crew's own managed servers
(``MANAGED_MCP_SERVER_NAMES``) and any element that already carries a per-session
identity: a gateway broker stub or a managed server stamped with the session's token
(``STUB_SESSION_TOKEN_ENV``). The gateway decides whether those share, by the caller
block.

KAS shares a remote (``url``) server's connection by the same rule. Two chats on one
connection share the server's ``Mcp-Session-Id``: one chat's login and state on a server
that keeps them per session are another chat's (three chats, one id; one id each on an
engine of their own). They also lose its questions to the person (``elicitation``): KAS
takes a question for the one call open on the connection, and with two open it shows
nobody anything and answers the tool ``cancel``. So every remote server gets the same
``env`` entry, whether it keeps sessions or not. KAS counts an http entry's ``env`` in the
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

The sessions of one Task Runner run sit on the run's own process and take the run's scope
for their remote servers alone, so the run has one connection to each, as on main. KAS
connects to 16 remote servers at a time, and one that never answers holds its place for
300 s: with a connection for each step, a few such servers would hold every place, and the
steps behind them would fail. A step shows nobody a server's question, so none is lost. A
server that runs as a process stays the step's own, also one whose entry names a ``url``
beside its ``command``.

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
from collections import OrderedDict
from collections.abc import Mapping
from typing import Any

from kiro_crew import session_scratch_fabric
from kiro_crew.acp import kas_mcp_lazy_launch
from kiro_crew.acp.kas_agents_mcp_servers import MANAGED_MCP_SERVER_NAMES
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV

#: The env entry that makes one session's declaration of a server differ from another's.
SESSION_SCOPE_ENV = "KIROCREW_MCP_SESSION_SCOPE"


#: Child session key -> the key whose scope it takes, for a child placed on its
#: parent's process. Bounded (``session_scratch_fabric.keep``); a key is never reused, so
#: an evicted entry costs a resume of a very old child its join, never another chat's
#: servers.
_PARENT_SCOPES: "OrderedDict[str, str]" = OrderedDict()
#: Session key of a Task Runner run -> the run's key, whose scope its remote servers take.
#: Bounded as above.
_RUN_SCOPES: "OrderedDict[str, str]" = OrderedDict()


def share_parent_scope(child_key: str, parent_key: str, *, remote_only: bool = False) -> None:
    """Scope *child_key*'s user servers as *parent_key*'s: it runs on that process.

    Called by the two places that open a child's session on its parent's own
    process (``subagent_manager.run_start._create_shared_session_impl``,
    ``SessionAllocationService.open_task_session`` with a chosen runtime). A child
    that does not join keeps its own scope. *remote_only*: a session of a Task Runner
    run, which ``open_task_session`` opens on the run's process.
    """
    if child_key and parent_key and child_key != parent_key:
        scopes = _RUN_SCOPES if remote_only else _PARENT_SCOPES
        session_scratch_fabric.keep(scopes, child_key, parent_key)


#: Scope owner key -> {lazy cache key: the ``--gen`` it last declared}. A child on
#: the owner's process declares the same, so the engine's dedupe joins them (and it
#: stays with its parent's copy when the lists later change). Bounded as above.
_OWNER_GENERATIONS: "OrderedDict[str, dict[str, str]]" = OrderedDict()


def note_owner_generations(owner_key: str, generations: Mapping[str, str]) -> None:
    """Record the generations scope owner *owner_key* has just declared."""
    session_scratch_fabric.keep(_OWNER_GENERATIONS, owner_key, dict(generations))


def owner_generations(owner_key: str) -> dict[str, str]:
    """The generations *owner_key* last declared (empty when it has not)."""
    return dict(_OWNER_GENERATIONS.get(owner_key) or {})


def restore_owner_generations(owner_key: str, before: Mapping[str, str]) -> None:
    """Put back *before* (:func:`owner_generations`) after a re-send that never reached the
    engine: a child joins the servers the resident session runs."""
    if owner_generations(owner_key) != before:
        note_owner_generations(owner_key, before)


def scope_owner(session_key: str) -> str:
    """The key whose scope *session_key* takes: its root chat's on a shared parent."""
    return session_scratch_fabric.top_of(_PARENT_SCOPES, session_key)


def session_scope(session_key: str) -> str:
    """The value :data:`SESSION_SCOPE_ENV` carries for *session_key* (a digest)."""
    return hashlib.sha256(session_key.encode("utf-8", "replace")).hexdigest()[:32]


def _is_stdio(entry: Mapping[str, Any]) -> bool:
    command = entry.get("command")
    return isinstance(command, str) and bool(command) and not entry.get("url")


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


def _scoped_block_entry(name: str, entry: Any, scope: str, remote_scope: str) -> Any:
    """A ``customAgents`` ``mcpServers`` entry (``env`` is a mapping)."""
    if not isinstance(entry, dict) or name in MANAGED_MCP_SERVER_NAMES:
        return entry
    remote = bool(entry.get("url"))
    if not remote and (not _is_stdio(entry) or kas_mcp_lazy_launch.is_wrapped(entry)):
        return entry
    env = entry.get("env")
    env = dict(env) if isinstance(env, dict) else {}
    if STUB_SESSION_TOKEN_ENV in env:
        return entry
    # KAS starts an entry that names a ``command`` too as a process.
    env[SESSION_SCOPE_ENV] = remote_scope if remote and not entry.get("command") else scope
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
    owner = scope_owner(session_key)
    scope = session_scope(owner)
    remote_scope = session_scope(session_scratch_fabric.top_of(_RUN_SCOPES, owner))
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
            name: _scoped_block_entry(name, entry, scope, remote_scope)
            for name, entry in declared.items()
        }
        agents.append(copied)
    return agents, servers
