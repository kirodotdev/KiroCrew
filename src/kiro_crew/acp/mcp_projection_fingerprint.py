"""Whether a KAS session's next ``session/load`` would carry the MCP set it runs.

A dashboard MCP write marks every live KAS session, and the session's next turn
re-sends its projection by ``session/close`` + ``session/load`` of the same id
(:mod:`kiro_crew.acp.session_provider_mcp_reinject`). The close drops the
engine's last hold on each of the session's MCP connections, so every server
restarts. Most writes change nothing a given session carries -- an app update
that rewrites an identical entry, a server toggled on another agent -- and the
restart is then pure cost.

This module names what a start applies, so the two can be compared: a digest
of the request's session-level ``mcpServers`` array and its
``_meta.kiro.customAgents`` batch, the two places a session's servers, their
config, env and tool grants travel, and of the Crew-side state the same
composition hands to the handle and the engine only once a load is sent: the
projection before its Crew-only keys are stripped (the write allowlist and the
grants Crew answers permission requests from), the agent spec it was read from,
the confidential clients' secrets (by their secret-free digests), the vault
identity and the member mount. Both start paths record the digest on the
handle; the re-inject composes its load, compares, and sends nothing when the
two are equal.

Three values differ on every request without changing what the session runs, so
they are normalized out:

* the per-session stub token (``KIROCREW_STUB_SESSION_TOKEN``), minted fresh by
  every start (``runtime_session_setup._own_stub_session``). It names the
  session to the broker and appears wherever the composition stamped it, so
  every occurrence of the token string is replaced.
* the start priority (``KIROCREW_STUB_START_PRIORITY``) a ``session/new`` with a
  person waiting puts on each stub (``attach_stub_start_priority``). It orders
  server starts in the broker's queue and changes nothing a server runs with.
* with the Runtime Fabric on, the composition's own HTTP grant token, minted fresh as
  the stub token is; the grant's server argv, which no front element shows, is digested.

Everything else counts. Comparing each part whole, not a list of the fields
that matter, means a field this module does not know about makes the
digests differ and the session reloads: a needless restart is the cost of a
miss, never a change that does not reach the session.

The digest also keeps its parts, each value hashed, so :func:`only_adds_servers` can
tell a change that only adds MCP servers from any other. A re-inject may wait for a
background job only on the first kind: any other change may take access away.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any

from kiro_crew.acp.kas_engine_subagent_target import _ENGINE_TAGS
from kiro_crew.acp.kas_start_agent import is_start_agent
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV
from kiro_crew.start_priority import START_PRIORITY_ENV

#: Stands in for the session's stub token in the digested text.
_TOKEN_PLACEHOLDER = "<" + STUB_SESSION_TOKEN_ENV + ">"

#: Maps and arrays keyed by, or listing elements named by, an MCP server.
_SERVER_MAPS = frozenset({"mcpServers", "fileServers", "preregClients"})
#: Lists whose ``@server`` and ``@server/tool`` entries name an MCP server.
_REF_LISTS = frozenset({"tools", "allowedTools", "excludedTools"})
#: The stamp's list of bare server names (``kas_settings_mcp.stamp_settings_mcp``).
_NAME_LIST = "declared"
#: Where an empty value and none at all mean the same.
_EMPTY_IS_ABSENT = _SERVER_MAPS | {"allowedTools", "excludedTools", _NAME_LIST}
#: A server name whose references read one way only: no glob, no ``/``.
_PLAIN_NAME = re.compile(r"[A-Za-z0-9_.-]+")


class McpProjectionDigest(str):
    """A projection digest that keeps its parts, for :func:`only_adds_servers`.

    ``parts`` is the digested structure with every value hashed, since an entry's env
    may hold a secret; only server names, agent ids and tool references stay readable.
    """

    parts: Any = None


class McpProjectionUnchanged(Exception):
    """A re-inject load stopped before it was sent: the session already runs this set.

    Raised by ``AcpRuntime.load_session`` when its ``before_send`` hook declines the
    request. ``launch_snapshots`` are the snapshot names the composition wrote or
    took a hold on, which the session's handle must now release at its shutdown.
    ``prereg_clients`` are the confidential clients it composed, for the resident
    session to be sent any an earlier send left undelivered.
    """

    def __init__(self, launch_snapshots: list[str], prereg_clients: Any = None) -> None:
        super().__init__("the MCP set this session runs is unchanged")
        self.launch_snapshots = launch_snapshots
        self.prereg_clients = prereg_clients


def _without_start_priority(servers: Any) -> Any:
    """*servers* with each element's start-priority env entry dropped."""
    if not isinstance(servers, list):
        return servers
    out: list[Any] = []
    for element in servers:
        env = element.get("env") if isinstance(element, dict) else None
        if isinstance(env, list):
            kept = [
                e for e in env if not (isinstance(e, dict) and e.get("name") == START_PRIORITY_ENV)
            ]
            element = {**element, "env": kept}
        out.append(element)
    return out


def _prereg_digests(clients: Any) -> Any:
    """*clients* by name, each as its secret-free digest (``PreregClient.digest``)."""
    if not isinstance(clients, Mapping):
        return clients
    return {
        str(name): client.digest() if callable(getattr(client, "digest", None)) else client
        for name, client in clients.items()
    }


def projection_fingerprint(
    params: Mapping[str, Any],
    stub_token: str,
    *,
    projection: Any = None,
    spec: Any = None,
    prereg_clients: Any = None,
    vault_identity: str = "",
    member_mounted: bool = False,
    helper_parent: str = "",
) -> McpProjectionDigest:
    """The digest of what a ``session/new`` or ``session/load`` applies.

    *params* is the composed request. The keywords are the Crew-side state the
    same composition produced: *projection* the ``customAgents`` batch before
    its Crew-only keys are stripped, *spec* the agent spec it was read from,
    *prereg_clients* the confidential clients delivered after the request,
    *vault_identity* the account it goes out under, *member_mounted* whether the
    member's session-control server is in it, *helper_parent* the agent a
    shipped helper repeats. *stub_token* is the token the composition stamped;
    every occurrence of it is normalized, so two starts that differ only in
    their tokens digest alike.
    """
    meta = params.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, Mapping) else None
    carried = {
        "mcpServers": _without_start_priority(params.get("mcpServers")),
        "customAgents": kiro.get("customAgents") if isinstance(kiro, Mapping) else None,
        "projection": projection,
        "spec": spec,
        "preregClients": _prereg_digests(prereg_clients),
        "vaultIdentity": vault_identity,
        "memberMounted": member_mounted,
        "helperParent": helper_parent,
    }
    text = json.dumps(carried, sort_keys=True, separators=(",", ":"), default=str)
    if runtime_fabric_on():
        from kiro_crew.acp import mcp_projection_fabric  # noqa: PLC0415 -- on only

        return mcp_projection_fabric.digest(text, stub_token)
    if stub_token:
        text = text.replace(stub_token, _TOKEN_PLACEHOLDER)
    digest = McpProjectionDigest(hashlib.sha256(text.encode("utf-8")).hexdigest())
    digest.parts = _parts(json.loads(text))
    return digest


def _parts(value: Any, key: str = "") -> Any:
    """*value* with each scalar hashed, but for names and references to a server."""
    if isinstance(value, dict):
        # An array's element (no *key*) is told apart by its name or id. Any other
        # map may be an env or headers map, whose values are never kept.
        readable_keys = {"name", "id"} if not key else set()
        if value.get("capability") == "mcp":
            readable_keys.add("match")
        return {k: v if k in readable_keys else _parts(v, k) for k, v in value.items()}
    if isinstance(value, list):
        # The agent a load starts in while its servers mount; a new session has none.
        kept = [v for v in value if not is_start_agent(v)]
        readable = key in _REF_LISTS or key == _NAME_LIST
        return [v if readable and isinstance(v, str) else _parts(v) for v in kept]
    return "sha256:" + hashlib.sha256(json.dumps(value).encode("utf-8")).hexdigest()


def _server_names(parts: Any, key: str = "") -> set[str]:
    """Every MCP server *parts* carries or lists as declared."""
    names: set[str] = set()
    if isinstance(parts, dict):
        if key in _SERVER_MAPS:
            names.update(parts)
        for k, v in parts.items():
            names |= _server_names(v, k)
    elif isinstance(parts, list):
        for v in parts:
            if key == _NAME_LIST and isinstance(v, str):
                names.add(v)
            elif key in _SERVER_MAPS and isinstance(v, dict):
                names.add(str(v.get("name")))
            names |= _server_names(v)
    return names


def _without_servers(parts: Any, gone: set[str], key: str = "") -> Any:
    """*parts* with the servers *gone*, and every reference to one, left out."""
    if isinstance(parts, dict):
        left = {
            k: _without_servers(v, gone, k)
            for k, v in parts.items()
            if not (key in _SERVER_MAPS and k in gone)
        }
        return {k: v for k, v in left.items() if v or k not in _EMPTY_IS_ABSENT}
    if not isinstance(parts, list):
        return parts

    def names_one(v: Any) -> bool:
        if isinstance(v, dict):
            if key == "rules" and v.get("match"):
                # A rule that granted only the servers left out goes with them.
                return not _without_servers(v["match"], gone, "match")
            return key in _SERVER_MAPS and v.get("name") in gone
        if not isinstance(v, str):
            return False
        if key == _NAME_LIST:
            return v in gone
        if key == "match":
            # Readable only in a rule on MCP tools: ``server/tool``, no ``@``.
            return "/" in v and v.split("/", 1)[0] in gone
        return key in _REF_LISTS and v[:1] == "@" and v[1:].split("/", 1)[0] in gone

    return [_without_servers(v, gone) for v in parts if not names_one(v)]


def only_adds_servers(before: str, after: str) -> bool:
    """Whether *after* is *before* plus MCP servers it did not have, and nothing else.

    With the added servers and every reference to them left out, the two must be
    equal. So a server removed, switched off or edited, a tool switched off, an
    approval changed or another credential answers False, and so does anything this
    module does not know or a digest without parts.
    """
    old, new = getattr(before, "parts", None), getattr(after, "parts", None)
    if old is None or new is None:
        return False
    had = _server_names(old)
    added = _server_names(new) - had
    for name in added:
        if not _PLAIN_NAME.fullmatch(name) or name in _ENGINE_TAGS:
            return False
        if any(other.startswith(name + "/") for other in had):
            return False
    return bool(_without_servers(new, added) == _without_servers(old, set()))
