"""What one ACP session's MCP servers actually reported.

Kiro Crew holds two different views of MCP, and reading one as the other is the
confusion this module exists to end:

* the **configured** view — what an agent spec on disk declares, and what the
  gateway's own probe can start on this host. Both answer a question about the
  HOST. ``/api/mcp/active`` and ``/api/mcp/probe`` are this view.
* the **reported** view — the ``server_initialized`` / ``server_init_failure`` /
  ``oauth_request`` frames a PARTICULAR session received from its backend.

Only the second speaks for a session. Both ACP transports already receive those
frames at session init and both already reduce them — but only into a timeout
error string, after which the frames are dropped. A session that started with a
server missing therefore had no way to say so, and a dashboard showing the
configured view looked like it was answering the session question.

This holds the reported view for the life of a session so the dashboard can
show it beside the configured one. Three properties are load-bearing:

**A missing report is not proof of absence.** A slow server reports long after
the session started. Callers must render an unreported server as *not reported
yet*, never as *not mounted* — replacing one false authority with another is the
failure this whole view is meant to remove.

**One fold, at arrival.** A frame a session owns is folded in ONCE, by
:meth:`McpSessionReport.fold_frame`, where the transport first holds it: the
shared runtime's reader loop (and its copy of the frames staged before the
session id was known), the dedicated client's single read point. Nothing that
later takes the frame off a queue folds it again. So the report is current
during a turn and between turns alike, for as long as the transport reads, and
:attr:`McpSessionReport.on_change` tells a reader the moment it moved.

**Reports are a superset of the roster.** The backend initializes the agent
spec's own servers as well as the ones Kiro Crew injects on the wire, so a name
can be reported without appearing in :attr:`configured`. That is information (it
is how a spec-declared server proves it started), not an inconsistency.

**A server's state moves.** ``failure`` then ``initialized`` is the normal shape
of a server that needed authorization, so a name is recorded in exactly one
bucket, last frame winning, rather than accumulating in several at once.

The sanitizers here are deliberately not shared with the equivalents in
:mod:`kiro_crew.acp.runtime`: those bound an exception string built from
runtime-wide state, these bound a per-session payload that reaches a browser, and
the two have different caps for that reason.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from kiro_crew.acp._dispatch import classify_notification
from kiro_crew.acp.mcp_reattempt import (
    is_recoverable_auth_failure,
    is_start_timeout_failure,
    sandbox_refusal_hint,
)
from kiro_crew.acp.mcp_report_bound import keep, read_status_snapshot
from kiro_crew.acp.types import (
    EVENT_MCP_OAUTH_REQUEST,
    EVENT_MCP_SERVER_INIT_FAILURE,
    EVENT_MCP_SERVER_INITIALIZED,
    METHOD_KAS_MCP_STATUS,
    METHOD_KAS_TOOLS_CHANGED,
    METHOD_MCP_GOVERNANCE_DISABLED,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.mcp_problems import MCP_STATUS_CAP
from kiro_crew.agent_sdk.mcp_refs import parse_tools_refs
from kiro_crew.agent_sdk.tool_search import TOOL_SEARCH_LOADER_TOOL
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS, mcp_entry_is_muted
from kiro_crew.mcp_provenance import is_missing_mute, is_withheld_mute
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

logger = logging.getLogger(__name__)

# A server name is config-derived, so an installed app chooses it: it reaches a
# log line, a JSON payload and a DOM node. Bound its length here so one hostile
# name cannot dominate any of those sinks. Generous, because the frontend matches
# these names EXACTLY against the configured list: a truncated name matches
# nothing and its row reads "no report" for a server that did report. The bound
# only has to stop a pathological name, so it sits well above any real one.
_NAME_CAP = 128
# Shared with the unresolved-ref guard, whose refs are config-derived in exactly
# the same way and reach the same three sinks.
NAME_CAP = _NAME_CAP
# A failure text comes from the failing server's own startup and can carry a
# connection string. It is redacted first; this bounds what survives.
_ERROR_CAP = 240
# Shared with the client's warning for a pruned server, whose reason quotes the
# configured command and reaches a log line the same way.
ERROR_CAP = _ERROR_CAP
# Servers per bucket. A stock install runs well under ten; the cap exists so a
# misconfigured host cannot push an unbounded list into every slots snapshot.
_BUCKET_CAP = 64
# Servers whose status a session keeps by name: ``MCP_STATUS_CAP``, the one bound
# for EVERY list of names the not-ready reading joins and for the session's
# sign-in tracker, which reads the same status snapshots. Two bounds would sort
# one roster into two classes by list position.
# shortcut: a report past it is counted, not kept (``left_out``), and a server
# whose newest report was left out keeps the settled state an earlier one gave
# it; raise the bound if a session gets there.
_STATUS_CAP = MCP_STATUS_CAP
STATUS_CAP = _STATUS_CAP
BUCKET_CAP = _BUCKET_CAP
# Names a one-line summary spells out before it counts the tail. A log line is
# read at a glance, so the bound is far below ``_BUCKET_CAP``: the point is
# which servers are broken, and a 64-name line answers that worse than eight.
_SUMMARY_NAME_CAP = 8

#: The failure reason the session-open mount check records for a server the
#: harness was handed but never started. The chat MCP panel prints it after
#: "Failed to start in this session:", so it carries only the next step, and no
#: colon of its own.
NOT_MOUNTED_REASON = "check the server's command, then start a new session"

#: Why Kiro Crew did not hand a server of the agent's spec to a session: the reason
#: codes :meth:`McpSessionReport.record_withheld` keeps, one per drop point of the KAS
#: projection (``kas_agents_mcp_servers._project_mcp_servers`` and the worker stub
#: withdrawal, ``harness.kas_spec_projection.withdrawn_worker_stubs``) and of the
#: session array an array harness is handed (``session_mcp.session_mcp_servers``
#: *withheld_out*, the codex mirror's per-tool withhold, and the claude mirror's
#: whole-array withhold), and of pi's handoff file (``harness.pi.pi_mcp_handoff_payload``).
WITHHELD_REGISTRY = "registry"
WITHHELD_SWITCHED_OFF = "switched_off"
WITHHELD_FEATURE_OFF = "feature_off"
#: The organization's policy refuses the server (``mcp_server_policy``).
WITHHELD_POLICY = "policy"
WITHHELD_INSECURE_URL = "insecure_url"
WITHHELD_STUB_WITHDRAWN = "stub_withdrawn"
#: The spec entry declares neither a ``command`` nor a ``url``.
WITHHELD_NO_TRANSPORT = "no_transport"
#: A tool of the server is switched off, and this harness has no way to refuse one
#: tool, so the whole server is withheld.
WITHHELD_TOOL_LIMIT = "tool_limit"
#: Kiro Crew does not govern the session's ``.claude/settings.local.json``, so the
#: claude mirror withholds the whole array.
WITHHELD_SETTINGS_UNGOVERNED = "settings_ungoverned"
#: pi refuses the server's name, or would read its transport, an env value or a
#: header differently, so pi's handoff file leaves it out.
WITHHELD_NAME_REFUSED = "name_refused"
WITHHELD_TRANSPORT_REFUSED = "transport_refused"
WITHHELD_REASONS = frozenset(
    {
        WITHHELD_REGISTRY,
        WITHHELD_SWITCHED_OFF,
        WITHHELD_FEATURE_OFF,
        WITHHELD_POLICY,
        WITHHELD_INSECURE_URL,
        WITHHELD_STUB_WITHDRAWN,
        WITHHELD_NO_TRANSPORT,
        WITHHELD_TOOL_LIMIT,
        WITHHELD_SETTINGS_UNGOVERNED,
        WITHHELD_NAME_REFUSED,
        WITHHELD_TRANSPORT_REFUSED,
    }
)

_ACTION_INITIALIZED = "mcp_server_initialized"
_ACTION_INIT_FAILURE = "mcp_server_init_failure"
_ACTION_OAUTH = "mcp_oauth_request"

#: Frame actions this report records. Any other notification is ignored.
REPORT_ACTIONS = frozenset({_ACTION_INITIALIZED, _ACTION_INIT_FAILURE, _ACTION_OAUTH})

# ``AcpEvent.kind`` -> bucket action, for frames that arrive mid-turn rather than
# during the init drain. The two vocabularies happen to spell these the same
# today; mapping them explicitly makes a rename of either a visible break here
# instead of a live path that silently stops recording.
_EVENT_ACTIONS = {
    EVENT_MCP_SERVER_INITIALIZED: _ACTION_INITIALIZED,
    EVENT_MCP_SERVER_INIT_FAILURE: _ACTION_INIT_FAILURE,
    EVENT_MCP_OAUTH_REQUEST: _ACTION_OAUTH,
}


def sanitize_sink_text(text: str, cap: int) -> str:
    """Redact, collapse whitespace, drop control characters, then truncate.

    Order matters: redaction runs first so a credential cannot be split across
    the truncation boundary and survive, and the control strip runs after the
    whitespace collapse so a redaction marker cannot reintroduce a line break
    into a log line or a payload.

    Public because it is the ONE cleaner for every config-derived string this
    package pushes at a sink -- a server name, a startup failure, an unresolved
    tool ref. :mod:`kiro_crew.acp.mcp_ref_guard` shares it rather than repeating
    the order above: two sanitizers with the same job are two that can drift, and
    the one that drifts is the one that stops redacting.
    """
    scrubbed, _ = redact_exfiltration_urls(text)
    scrubbed, _ = redact_credentials(scrubbed)
    return "".join(ch for ch in " ".join(scrubbed.split()) if ch.isprintable())[:cap]


def server_name_of(msg: JsonRpcMessage) -> str:
    """The sanitized MCP server name a notification names, or ``""``.

    Both spellings are accepted because the two frame families differ:
    registration frames carry ``serverName``, some builds send ``name``.
    """
    params = msg.params if isinstance(msg.params, dict) else {}
    raw = params.get("serverName") or params.get("name") or ""
    return sanitize_sink_text(str(raw), _NAME_CAP)


def roster_names(servers: Any, cap: int = _BUCKET_CAP) -> tuple[str, ...]:
    """Sanitized server names from a ``session/new`` ``mcpServers`` array.

    Accepts the wire shape directly (a list of dicts with a ``name``) and
    tolerates anything else by returning empty, so a caller can hand over
    whatever it sent without pre-validating it. At most *cap* names.
    """
    return keep(_roster(servers), cap)[0]


def _roster(servers: Any) -> Iterable[str]:
    """The sanitized names of a ``mcpServers`` wire array; none for any other shape."""
    for entry in servers if isinstance(servers, list) else ():
        if isinstance(entry, dict):
            yield from _clean([str(entry.get("name") or "")])


def active_custom_agent(params: dict[str, Any], agent: str) -> dict[str, Any] | None:
    """The active descriptor as projected onto this session's outgoing wire."""
    agents = params.get("_meta", {}).get("kiro", {}).get("customAgents", [])
    for entry in agents:
        if entry.get("id") == agent:
            return entry
    return None


def required_managed_servers(params: dict[str, Any], agent: str) -> tuple[str, ...]:
    """Managed declarations actually sent for the ACTIVE agent and session."""
    names = set(roster_names(params.get("mcpServers")))
    active = active_custom_agent(params, agent)
    if active is not None:
        names.update(active.get("mcpServers", {}))
    return tuple(name for name in KIROCREW_BIN_MCP_SERVERS if name in names)


#: Terminal readiness state for a required server that only the ACTIVE AGENT's
#: ``mcpServers`` block declares, reported ``connected`` by a backend that stamps
#: no ``_meta.kiro.resource.source`` on any status entry. Released kiro-cli
#: 2.18.0 is such a backend (captured wire), and on it the two declaration sites
#: differ: an explicit session-level ``mcpServers`` injection wins over a
#: same-named global ``~/.kiro/settings/mcp.json`` server on ``session/new`` and
#: ``session/load`` alike, whereas an agent-block declaration is shadowed by the
#: global one on ``session/new`` and coexists with it under one name on
#: ``session/load`` -- all reporting under the session's own ``sessionId``. So an
#: injected name is positively the session's own; an agent-only name cannot be
#: told from the global server, and the barrier refuses rather than guess.
STATE_CONNECTED_WITHOUT_PROVENANCE = "connected without provenance"

_PROVENANCE_LIMIT = (
    "this kiro-cli reports no MCP server origin, so a server declared only by the "
    "active agent cannot be told from a same-named global one (a session-level "
    "injection would be trusted); use a kiro-cli release whose _kiro/mcp/status "
    "entries carry _meta.kiro.resource.source.origin"
)


def _server_source(server: dict[str, Any]) -> dict[str, Any] | None:
    """The ``_meta.kiro.resource.source`` block of one status entry, if any."""
    meta = server.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    resource = kiro.get("resource") if isinstance(kiro, dict) else None
    source = resource.get("source") if isinstance(resource, dict) else None
    return source if isinstance(source, dict) else None


#: ``_kiro/mcp/status`` fields in which a registry-governed host names the
#: servers it dropped instead of starting. Captured on KAS 0.66.62 under an
#: enterprise MCP registry: ``servers`` stays empty and the dropped managed
#: server is listed in ``accessModeFilteredServers``.
REGISTRY_FILTER_FIELDS = ("accessModeFilteredServers",)

#: Where the host names a registry pointer it found no catalog entry for, which
#: is where Crew's own servers land once they go out as pointers
#: (``kas_registry_loopback``) on an account whose catalog does not list them.
#: A name here is final only in a snapshot that also carries the catalog
#: (``registryServers``) without that name: before the catalog has loaded every
#: pointer is listed here, and treating a pending one as final would refuse a
#: start that succeeds. Read from the pinned engine (``@kiro/agent`` 0.66.117,
#: ``resolveRegistryEntries`` and ``buildMcpStatusNotification``), which sends
#: ``registryServers`` only when the catalog is not empty; no capture yet.
REGISTRY_UNRESOLVED_FIELD = "unresolvedRegistryServers"
REGISTRY_CATALOG_FIELD = "registryServers"


def _named(listed: Any) -> list[str]:
    """The server names of a status list whose items are names or ``{"name": ...}``."""
    items = listed if isinstance(listed, list) else []
    names = [item.get("name") if isinstance(item, dict) else item for item in items]
    return [name for name in names if isinstance(name, str)]


def _registry_filtered(params: dict[str, Any], required: tuple[str, ...]) -> dict[str, str]:
    """Required names a status snapshot lists as dropped by the host's registry."""
    found: dict[str, str] = {}
    for key in REGISTRY_FILTER_FIELDS:
        for name in _named(params.get(key)):
            if name in required:
                found.setdefault(name, key)
    if isinstance(params.get(REGISTRY_CATALOG_FIELD), list):
        catalog = set(_named(params[REGISTRY_CATALOG_FIELD]))
        for name in _named(params.get(REGISTRY_UNRESOLVED_FIELD)):
            if name in required and name not in catalog:
                found.setdefault(name, REGISTRY_UNRESOLVED_FIELD)
    return found


@dataclass
class KasMcpReadiness:
    """One activation's required servers; global and other-session state cannot satisfy it.

    Status and tool tags are full snapshots. Exposure -- the model can actually
    reach the connected server's tools -- is established by EITHER a non-empty
    ``tools`` catalog on the server's own ``connected`` status entry OR an
    ``@server/tool`` tag in the ``_kiro/tools/didChange`` snapshot. Neither is
    the callable spelling: ``@server/tool`` need not be the native function ID.

    Both are accepted because released kiro-cli versions differ on which one
    they send. Captured 2.18.0 / 2.20.0 emit both the catalog and the tags.
    Captured 2.22.0 (KAS 0.66.0) still lists the full catalog on the connected
    entry but its ``didChange`` snapshot carries only ``builtin`` tags -- no MCP
    tag ever arrives, with or without ``tool_search`` in the agent's tools. A
    barrier that took tags as the only exposure evidence timed out every
    session start on that release.

    ``injected`` names the required servers Crew put in the session-level
    ``mcpServers`` array itself (as opposed to the active agent's block). It is
    consulted only when the backend stamps no provenance at all -- see
    :data:`STATE_CONNECTED_WITHOUT_PROVENANCE` for the captured behaviour that
    makes an injected name trustworthy there and an agent-only name not.
    """

    session_id: str
    required: tuple[str, ...]
    tool_policy: dict[str, Any] | None = None
    injected: frozenset[str] = frozenset()
    #: Required servers whose every tool the agent's managed tool policy hides
    #: (``mcp_start_wait.policy_hidden_servers``). Such a server lists nothing for
    #: this session, so it is ready once connected, like a server ``tools`` hides.
    policy_hidden: frozenset[str] = frozenset()
    states: dict[str, str] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    #: Exposure evidence, kept per source because each snapshot is authoritative
    #: only for its own kind: a status snapshot replaces the catalog evidence,
    #: a tag snapshot replaces the tag evidence, and neither may retract the
    #: other's. Read the union through :attr:`advertised`.
    advertised_by_catalog: set[str] = field(default_factory=set)
    advertised_by_tag: set[str] = field(default_factory=set)
    intentionally_hidden: set[str] = field(default_factory=set)
    #: Required names the host has named for this session in ANY form: a status
    #: entry of any state or origin (a same-named global server included) or an
    #: ``@name/`` MCP tag. Only ever grows. A name outside it was never mounted
    #: under that name here, which is what :attr:`never_reported` reads; a
    #: foreign same-named server counts as mentioned, so it never reads as absent.
    seen: set[str] = field(default_factory=set)
    #: Required names the latest status snapshot lists in
    #: :data:`REGISTRY_FILTER_FIELDS`, mapped to the field that listed them: the
    #: host's own positive statement that its MCP registry dropped the server.
    #: Replaced by every snapshot. A name the same snapshot also has a status
    #: entry for (any state or origin) is left out, so only a server the host
    #: did not start under that name counts.
    filtered: dict[str, str] = field(default_factory=dict)

    @property
    def advertised(self) -> set[str]:
        """Required servers with exposure evidence from either snapshot kind."""
        return self.advertised_by_catalog | self.advertised_by_tag

    def _needs_exposure(self, name: str, server: dict[str, Any]) -> bool:
        """Do not demand tags for tools the active agent deliberately hides.

        ``permissions`` controls approval, not exposure. Read only the projected
        ``tools`` / ``excludedTools`` and the backend's per-tool disabled flags.
        Missing or empty catalogs alone never establish an intentional restriction;
        the managed tool policy (:attr:`policy_hidden`) does.
        """
        if name in self.policy_hidden:
            return False
        if self.tool_policy is None or "tools" not in self.tool_policy:
            return True
        raw = self.tool_policy["tools"]
        tools: list[Any]
        if raw == "*":
            tools = ["*"]
        elif isinstance(raw, list):
            tools = raw
        else:
            tools = []
        excluded = self.tool_policy.get("excludedTools", [])
        if not isinstance(excluded, list):
            excluded = []
        tools = [tool for tool in tools if tool not in excluded]
        grant_all, refs = parse_tools_refs(tools)
        if not (grant_all or name in refs) or "*" in excluded or f"@{name}" in excluded:
            return False
        catalog = server.get("tools")
        if not isinstance(catalog, list) or not catalog:
            return True
        selected = []
        for tool in catalog:
            if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
                return True
            tag = f"@{name}/{tool['name']}"
            if grant_all or f"@{name}" in tools or tag in tools:
                selected.append((tag, tool))
        if not selected:
            return True
        return any(
            tool.get("disabled") is not True and tag not in excluded for tag, tool in selected
        )

    def record(self, msg: JsonRpcMessage) -> None:
        params = msg.params if isinstance(msg.params, dict) else {}
        if msg.id is not None or params.get("sessionId") != self.session_id:
            return
        if msg.is_method(METHOD_KAS_MCP_STATUS):
            servers = params.get("servers")
            if not isinstance(servers, list):
                return
            self.states.clear()
            self.errors.clear()
            self.intentionally_hidden.clear()
            self.filtered = _registry_filtered(params, self.required)
            entries = [server for server in servers if isinstance(server, dict)]
            # Servers whose connected entry carries its catalog: fresh exposure
            # evidence from this very snapshot (see the class docstring).
            catalogued: set[str] = set()
            # Whether this BACKEND speaks provenance at all is read off the whole
            # snapshot, not one entry: a backend that does (2.20.0 stamps every
            # entry, connecting included) and leaves one entry unstamped is
            # reporting a server that is not the client's, while one that stamps
            # nothing is a release from before the field existed.
            provenance = any(_server_source(server) is not None for server in entries)
            for server in entries:
                name = server.get("name")
                if not isinstance(name, str) or name not in self.required:
                    continue
                self.seen.add(name)
                # Any entry under this name, a foreign same-named one included,
                # means the host is running something under it: the list does not
                # decide that name, the usual states and timeout do.
                self.filtered.pop(name, None)
                source = _server_source(server)
                if provenance and (source is None or source.get("origin") != "client"):
                    # A same-named inherited global server is not the private
                    # declaration Crew sent for this session.
                    continue
                state = server.get("status")
                if state not in ("connecting", "connected", "failed", "disabled"):
                    state = "unreported"
                if server.get("failedAuthorization") is True:
                    state = "authorization failed"
                elif state == "connected" and not provenance and name not in self.injected:
                    # Captured 2.18.0 wire: connected, catalog and tag present, no
                    # origin anywhere, and this name reached the backend only
                    # through the agent block -- the declaration site the global
                    # server shadows there. Reading it as ready could hand the
                    # session a server carrying another identity's session key
                    # and memory; refuse, naming the limit. A session-level
                    # injection is exempt because the same capture shows it
                    # winning over the global server on new and load.
                    state = STATE_CONNECTED_WITHOUT_PROVENANCE
                self.states[name] = state
                if not self._needs_exposure(name, server):
                    self.intentionally_hidden.add(name)
                catalog = server.get("tools")
                if state == "connected" and isinstance(catalog, list) and catalog:
                    catalogued.add(name)
                error = server.get("errorMessage")
                if isinstance(error, str):
                    self.errors[name] = sanitize_sink_text(error, _ERROR_CAP)
                if state == STATE_CONNECTED_WITHOUT_PROVENANCE:
                    self.errors[name] = _PROVENANCE_LIMIT
            # A reconnect must obtain fresh exposure evidence of either kind; a
            # connected entry that carries its catalog in this snapshot IS that
            # evidence.
            connected = {name for name in self.required if self.states.get(name) == "connected"}
            self.advertised_by_catalog.intersection_update(connected)
            self.advertised_by_catalog.update(catalogued)
            self.advertised_by_tag.intersection_update(connected)
        elif msg.is_method(METHOD_KAS_TOOLS_CHANGED):
            tags = params.get("tags")
            if not isinstance(tags, list):
                return
            # A full snapshot: it replaces the TAG evidence, so a tag that
            # disappears while the server stays connected is retracted as
            # before. It never touches the catalog evidence -- on a release whose
            # snapshot lists only builtin tags (2.22.0) that would clear it on the
            # very next frame and reopen the timeout this path was built to end.
            self.advertised_by_tag = {
                name
                for name in self.required
                if any(
                    isinstance(tag, dict)
                    and tag.get("source") == "mcp"
                    and isinstance(tag.get("tag"), str)
                    and tag["tag"].startswith(f"@{name}/")
                    for tag in tags
                )
            }
            self.seen.update(self.advertised_by_tag)

    @property
    def all_pending_connecting(self) -> bool:
        """Whether every pending server is one the host reports as ``connecting``.

        Only such a server can be waiting in the host's connect queue. A server
        that is unreported, filtered, re-attempting or connected without its
        tools is not, so progress elsewhere says nothing about it.
        """
        pending = self.pending_names
        return bool(pending) and all(self.states.get(name) == "connecting" for name in pending)

    @property
    def failed_name(self) -> str:
        """The first required server, in required order, whose state ends the start."""
        for name in self.required:
            if self.states.get(name) in (
                "failed",
                "disabled",
                "authorization failed",
                STATE_CONNECTED_WITHOUT_PROVENANCE,
            ):
                return name
        return ""

    @property
    def failure(self) -> str:
        name = self.failed_name
        if not name:
            return ""
        detail = self.errors.get(name)
        failure = f"{name}: {self.states[name]}" + (f" ({detail})" if detail else "")
        return failure + sandbox_refusal_hint(self.states[name], detail)

    @property
    def pending_names(self) -> tuple[str, ...]:
        """Required servers not yet ready, in required order."""
        return tuple(
            name
            for name in self.required
            if self.states.get(name) != "connected"
            or (name not in self.advertised and name not in self.intentionally_hidden)
        )

    @property
    def pending(self) -> str:
        return ", ".join(f"{name}: {self.pending_state(name)}" for name in self.pending_names)

    def pending_state(self, name: str) -> str:
        """How :attr:`pending` words one pending server's state."""
        if self.states.get(name) == "connected":
            return "tools not advertised"
        return self.states.get(
            name, "filtered by the MCP registry" if name in self.filtered else "unreported"
        )

    @property
    def registry_filtered(self) -> tuple[str, ...]:
        """Pending servers the host's latest snapshot says its registry dropped.

        In required order. Unlike :attr:`never_reported` this is not read off
        silence: the host listed each one in :data:`REGISTRY_FILTER_FIELDS`, so
        waiting longer cannot make it start.
        """
        return tuple(name for name in self.pending_names if name in self.filtered)

    @property
    def all_pending_filtered(self) -> bool:
        """Whether every pending server is one the host's registry dropped."""
        pending = self.pending_names
        return bool(pending) and all(name in self.filtered for name in pending)

    @property
    def filtered_detail(self) -> str:
        """``name (field)`` for each :attr:`registry_filtered` server."""
        return ", ".join(f"{name} ({self.filtered[name]})" for name in self.registry_filtered)

    @property
    def never_reported(self) -> tuple[str, ...]:
        """Pending servers the host never named for this session, or ``()``.

        Non-empty only when EVERY pending server is unseen (see :attr:`seen`).
        That is what a governed MCP profile produces: the host filters Crew's
        managed servers out before it starts them and never reports them at all.
        Under declared registry mode a non-empty answer starts the session without
        them; otherwise the barrier still times out and this only adds a
        ``kirocrew doctor`` pointer to its message. One pending server the host did
        report (connecting, a foreign same-named entry, a tag) answers ``()``.
        """
        pending = self.pending_names
        if not pending or any(name in self.seen for name in pending):
            return ()
        return pending


def _command_data(result: object) -> dict[str, Any] | None:
    """The ``data`` object of a native ``commands/execute`` result, if any."""
    data = result.get("data") if isinstance(result, dict) else None
    return data if isinstance(data, dict) else None


def servers_exposing_no_tools(
    mcp_result: object, tools_result: object, spec: object
) -> tuple[str, ...]:
    """Servers that started and that the spec grants, yet gave the session no tool.

    Reads kiro-cli's native ``/mcp`` result (each server's status and advertised
    ``toolCount`` after its ``tools/list``) and its ``/tools`` result (the tools
    the session actually exposes, each tagged ``mcp:<server>``). A server that is
    ``running`` and contributes no exposed tool is the visible trace of a dropped
    tool-name clash: when two servers publish the same name, kiro-cli keeps one
    and drops the other's whole set without a word.

    The spec is read so a server the agent never asked for is not reported: a
    ``tools`` list that does not grant the server (``*``, ``@server`` or
    ``@server/tool``) hides it on purpose, and so does an ``excludedTools`` entry
    or a per-server ``disabledTools``. Anything unreadable answers empty, so the
    caller warns only on evidence.

    MCP Tool Search, on by default, is the other reason a running server is
    absent from ``/tools``: it holds every MCP tool out of the session until the
    model loads one with the ``tool_search`` loader, so at session start a
    healthy server has no ``/tools`` row at all. Whether a GIVEN session defers
    cannot be read from configuration -- kiro-cli defers only once its
    ``minPct``/``minTokens`` thresholds are crossed -- so this reads the evidence
    the session itself produces: the loader tool is in ``/tools`` exactly when
    deferral is active. When it is, absence from ``/tools`` is expected, so a
    server is reported only when ``/mcp`` proves it empty (``toolCount == 0``); a
    positive or unreadable count is a deferred-vs-clash ambiguity the detector
    resolves in silence. With no loader present, nothing is deferred, so absence
    from ``/tools`` is the clash signal as before and ``toolCount`` is not read.
    """
    mcp_data = _command_data(mcp_result)
    tools_data = _command_data(tools_result)
    servers = mcp_data.get("servers") if mcp_data is not None else None
    tools = tools_data.get("tools") if tools_data is not None else None
    if not isinstance(servers, list) or not isinstance(tools, list) or not isinstance(spec, dict):
        return ()
    granted_tools = spec.get("tools")
    if not isinstance(granted_tools, list):
        return ()
    grant_all, refs = parse_tools_refs(granted_tools)
    excluded = spec.get("excludedTools")
    excluded = excluded if isinstance(excluded, list) else []
    declared = spec.get("mcpServers")
    declared = declared if isinstance(declared, dict) else {}
    exposed = {
        row["source"][len("mcp:") :]
        for row in tools
        if isinstance(row, dict)
        and isinstance(row.get("source"), str)
        and row["source"].startswith("mcp:")
    }
    deferring = _tool_search_active(tools)
    out: list[str] = []
    for server in servers:
        if not isinstance(server, dict) or server.get("status") != "running":
            continue
        name = server.get("name")
        if not isinstance(name, str) or not name or name in exposed:
            continue
        if not (grant_all or name in refs) or "*" in excluded or f"@{name}" in excluded:
            continue
        entry = declared.get(name)
        if isinstance(entry, dict) and entry.get("disabledTools"):
            continue
        if deferring and not _reports_zero_tools(server):
            # Tool Search is deferring in this session, so this server's absence
            # from /tools is expected rather than a lost clash. Only a /mcp
            # toolCount of exactly 0 proves it gave the session nothing; a
            # positive or unreadable count is a deferred-vs-clash ambiguity the
            # detector resolves in silence rather than a false warning.
            continue
        clean = sanitize_sink_text(name, _NAME_CAP)
        if clean and clean not in out:
            out.append(clean)
    # Not capped here: :meth:`McpSessionReport.record_no_tools` owns the bound
    # and counts what it drops, so a long answer is never silently shortened.
    return tuple(out)


def _tool_search_active(tools: list[Any]) -> bool:
    """Whether this session's ``/tools`` shows MCP Tool Search is deferring.

    The ``tool_search`` loader is in ``/tools`` exactly when the session defers
    its MCP tools -- the model needs it to load them -- so its presence is the
    one per-session, backend-independent signal that a server's absence from
    ``/tools`` is deferral rather than a dropped clash. Matched on the tool name
    kiro-cli publishes it under, not on a ``source`` tag, which released versions
    spell differently. A built-in tool carries no ``mcp:`` source.
    """
    return any(
        isinstance(row, dict)
        and row.get("name") == TOOL_SEARCH_LOADER_TOOL
        and not (isinstance(row.get("source"), str) and row["source"].startswith("mcp:"))
        for row in tools
    )


def _reports_zero_tools(server: dict[str, Any]) -> bool:
    """True only when the ``/mcp`` row proves the server advertised no tool.

    A ``toolCount`` of exactly ``0`` is that proof. A missing, non-integer or
    negative count -- and the ``bool`` that ``int`` would accept as ``0``/``1``
    -- is unreadable, so it is NOT proof of emptiness and the server is left
    unreported. Mirrors :func:`kiro_crew.connections.tool_test` reading of the
    same field.
    """
    count = server.get("toolCount")
    return isinstance(count, int) and not isinstance(count, bool) and count == 0


def _joined(names: list[str]) -> str:
    """Join names for one line, counting the tail instead of printing it.

    A pure formatter. Names and failure texts arrive already sanitized from the
    points that admit them (:meth:`McpSessionReport.record_frame`,
    :meth:`McpSessionReport.record_unresolved_refs`), so nothing is re-cleaned
    here: a composite like ``name (error)`` would otherwise be re-truncated to a
    name's length and lose the reason.
    """
    head, rest = keep(names, _SUMMARY_NAME_CAP)
    joined = ", ".join(head)
    return f"{joined} (+{rest} more)" if rest > 0 else joined


def _clean(raw: Iterable[Any], cap: int = _NAME_CAP) -> Iterable[str]:
    """The strings of *raw*, each sanitized and bounded at *cap* like a frame's
    server name. Anything else, and a string left empty, is left out. How many
    are kept is the caller's cut (``mcp_report_bound.keep``)."""
    for item in raw:
        text = sanitize_sink_text(item, cap) if isinstance(item, str) else ""
        if text:
            yield text


def _listed(raw: Any) -> Iterable[Any]:
    """*raw* when it is a list or a tuple, else nothing: a caller hands over what it got."""
    return raw if isinstance(raw, (list, tuple)) else ()


#: No block was built: no mark, no server spelled out.
_UNTOLD: tuple[str, frozenset[str]] = ("", frozenset())
#: No block was built: no text to find in a prompt, nothing to build again.
_NO_BLOCK: tuple[str, Callable[[], str] | None] = ("", None)


@dataclass
class McpSessionReport:
    """Mutable accumulator for one session's MCP registration frames.

    Buckets preserve first-seen order so a rendered list is stable across
    snapshots rather than reordering under the user.
    """

    #: Server names Kiro Crew put on the wire in this session's ``session/new``.
    #: Empty means Kiro Crew injected none — NOT that the session has none, since
    #: the backend also starts the agent spec's own servers.
    configured: tuple[str, ...] = ()
    #: The names on the session's ``mcpServers`` wire array that are gateway stubs:
    #: servers gatewayd connects, whose MCP Apps the gateway renders. Uncut. Set by
    #: the runtime as each attempt opens (``kas_mcp_apps.gateway_stub_names``).
    gateway_stub_names: frozenset[str] = frozenset()
    #: Agent-spec ``@server`` refs that named no server in Crew's projection for
    #: this session, as :mod:`kiro_crew.acp.mcp_ref_guard` found them. Crew's
    #: projection delivers none of them; the harness may still mount a same-named
    #: server from its own configuration, which this field does not read. A
    #: DIFFERENT claim from every bucket below, and the difference is what makes it
    #: worth a slot: those say what a configured server reported, this says the
    #: spec asked for a server nothing configured -- so there is no row for it to
    #: be missing FROM, which is exactly why the defect was invisible three times.
    unresolved_refs: tuple[str, ...] = ()
    #: Remote servers whose headers carry a ``secret://`` reference, each as
    #: ``server (header, ...)``. Only a server's ``env`` is resolved against the
    #: vault, so these headers reach the server as written. Set by
    #: :meth:`record_header_secret_refs`.
    header_secret_refs: tuple[str, ...] = ()
    #: Affected servers past the guard's or this report's cap, counted rather
    #: than dropped without a word.
    header_secret_refs_omitted: int = 0
    #: stdio servers whose ``env`` references a variable that is not set, each as
    #: ``server ('NAME', ...)``; such a server starts with the literal text. Set by
    #: :meth:`record_env_placeholder_refs`.
    env_placeholder_refs: tuple[str, ...] = ()
    #: Affected servers past the guard's cap, counted like the header bucket's.
    env_placeholder_refs_omitted: int = 0
    #: Servers that started and that the spec grants, yet gave this session no
    #: tool (see :func:`servers_exposing_no_tools`). Usually a tool-name clash
    #: with another server: the backend kept the other server's tools and
    #: dropped this one's. Set by :meth:`record_no_tools`.
    no_tools: tuple[str, ...] = ()
    #: How many more such servers there were than :attr:`no_tools` keeps. The
    #: bucket is capped like every other; the overflow is counted and said in
    #: the payload and the summary rather than dropped without a word.
    no_tools_omitted: int = 0
    #: How many more servers Crew left out of the array as unstartable than the
    #: failed bucket lists. Set by :meth:`record_pruned_omitted`; counted and said
    #: in the payload and the summary like :attr:`no_tools_omitted`.
    pruned_omitted: int = 0
    #: The servers :meth:`record_pruned` recorded: the ones Crew left out of this
    #: session before it was sent (an array prune, or a spec-writer drop). Read for
    #: the session-start notice that names them; not part of :meth:`payload`, whose
    #: failed bucket already lists each.
    crew_left_out: tuple[str, ...] = ()
    #: Bumped by every :meth:`begin_session`, so a session-open mount check
    #: (:mod:`kiro_crew.acp.mcp_mount_check`) started for one attempt can tell
    #: that the report has moved on to another and write nothing.
    generation: int = 0
    #: The enabled ``mcpServers`` names of the agent spec this session runs, set
    #: by :meth:`record_declared`. An unattended run waits for each of these to
    #: settle before its first prompt (see :meth:`still_starting`) and names
    #: the ones that never became ready; :meth:`not_ready` expects them.
    declared: tuple[str, ...] = ()
    #: How many more enabled servers the spec declares than :attr:`declared`
    #: keeps. Counted, and named as not ready, rather than dropped.
    declared_omitted: int = 0
    #: Servers the spec declares and its owner switched off (a muted entry), set by
    #: :meth:`record_switched_off`, plus the ones the host itself reports
    #: ``disabled``. Only :meth:`not_ready` reads it, so a switched-off server is
    #: named as that and never as one that failed or is still connecting.
    switched_off: tuple[str, ...] = ()
    #: The servers of :attr:`switched_off` whose mute is the spec rebuild's, not the
    #: owner's: held back for a ``secret://`` env reference nothing would resolve
    #: (``mcp_provenance.is_withheld_mute``). Still ``disabled`` in :meth:`not_ready`;
    #: the chat's reader names their cause (``mcp_problems.session_mcp_states``).
    secret_withheld: tuple[str, ...] = ()
    #: Servers the host's registry dropped instead of starting, as its status
    #: snapshots list them (:data:`REGISTRY_FILTER_FIELDS`). They never report, so
    #: without this they would read as still connecting for the whole session.
    registry_dropped: tuple[str, ...] = ()
    #: True once kiro-cli said it turned MCP off for this session
    #: (:data:`METHOD_MCP_GOVERNANCE_DISABLED`): no declared server will report.
    governance_off: bool = False
    #: Called with no argument each time a frame the transport folded in changed
    #: this report (:meth:`fold_frame`), so a reader can publish the new state at
    #: once instead of polling for it. Set by the session's provider
    #: (``set_mcp_report_changed_hook``); never cleared by :meth:`begin_session`,
    #: because the reader outlives a session attempt.
    on_change: Callable[[], None] | None = None
    _ready: list[str] = field(default_factory=list)
    _failed: list[str] = field(default_factory=list)
    _awaiting_auth: list[str] = field(default_factory=list)
    #: Servers Crew's credential-free probe found asking for a sign-in
    #: (:meth:`record_sign_in_asked`). Advisory, and kept apart from
    #: ``_awaiting_auth``: the host may already hold their sign-in, so no reader of
    #: the buckets or of :meth:`not_ready` may call them unusable.
    _sign_in_suspected: list[str] = field(default_factory=list)
    _failures: dict[str, str] = field(default_factory=dict)
    #: Failed servers the host says wait for a client secret or the organization
    #: sign-in (``mcp_report_bound.blocked_on``), and the host's IdP display name,
    #: from the latest status snapshot. Names and kinds only, never a value.
    _blocked: dict[str, str] = field(default_factory=dict)
    _identity_provider: str = ""
    #: The servers this session sent with ``oauth.mode`` ``client-credentials``
    #: (:meth:`record_client_credentials`), so a client-secret row can say plainly
    #: that they need one.
    _client_credentials: tuple[str, ...] = ()
    #: Name -> the count of the frame that last reported it (:meth:`record_frame`),
    #: for the names a FRAME put where they are, as opposed to ones Kiro Crew
    #: recorded itself (a pruned server, a governed drop, a mount-check finding).
    #: :meth:`forget_reported` drops the ones last reported before a mark. Holds
    #: only names the report tracks (:meth:`_mark_reported`), so the buckets'
    #: caps bound it too.
    _reported: dict[str, int] = field(default_factory=dict)
    #: The count of the latest status snapshot read (:meth:`forget_reported`).
    _snapshot_at: int = 0
    #: True once the HOST reported a server of this session (a frame, or a turn
    #: event made from one). Never set by what Kiro Crew records itself (a pruned
    #: server, a mount-check finding): on a host that reports nothing those would
    #: make every other server read as still starting.
    _heard: bool = False
    #: The agent's own servers this session's start did not wait for, because a
    #: person was waiting on it (``mcp_start_wait.left_to_first_turn``), and how
    #: many more of them there are than this report keeps a status for. Read
    #: before the first turn (``session_handle_mcp.hold_untold_first_turn``).
    left_to_turn: tuple[str, ...] = ()
    left_omitted: int = 0
    #: How many names each list of server states left out at its bound, by list
    #: (:meth:`_keep`); ``"snapshot"`` is the latest status snapshot's entries
    #: past it, ``"reports"`` every report a full bucket refused or pushed out.
    #: Summed by :attr:`left_out`.
    _cut: dict[str, int] = field(default_factory=dict)
    #: The last built ``[MCP SERVERS]`` block: its mark and the servers it spells
    #: out as still starting (:meth:`note_turn_told`). Read when a prompt is sent
    #: (``session_handle_mcp.turn_is_told``). One value, so a reader never sees
    #: half of it.
    turn_told: tuple[str, frozenset[str]] = _UNTOLD
    #: The last built ``[MCP SERVERS]`` block as its prompt carries it, and the
    #: call that builds it again from the states as they are then
    #: (:meth:`note_turn_block`). Read when a prompt is written
    #: (``mcp_block_refresh.refresh``). One value, so a reader never sees half of it.
    turn_block: tuple[str, Callable[[], str] | None] = _NO_BLOCK
    #: Set each time a folded frame changed this report, for a waiter that must
    #: read no queue (``session_handle_mcp.hold_untold_first_turn`` makes it).
    moved: asyncio.Event | None = None
    #: True on a report whose transport folds each owned frame as it arrives
    #: (the shared runtime). A reader of that transport's turn events must not
    #: write them here as well: the frame behind each one is already in, and a
    #: queued older event would put its state over a newer frame's.
    folded_on_arrival: bool = False
    #: How many frames :meth:`record_frame` has read (:meth:`fold_mark`).
    _folds: int = 0
    #: Servers the host's own status snapshots report ``disabled`` right now.
    _host_disabled: set[str] = field(default_factory=set)
    #: Servers the host's latest snapshot lists as not settled yet (connecting,
    #: or connecting again). The host may start a server the spec does not
    #: declare and Kiro Crew did not send, and this is how it is still counted.
    _host_pending: set[str] = field(default_factory=set)
    #: Failed servers the session still re-attempts on its own (a host that
    #: takes a per-server reset, within the budget). They are left out of
    #: :meth:`restart_to_load`: the next turn may bring them up. Set by the
    #: session handle through :meth:`set_reattempting`.
    _reattempting: frozenset[str] = frozenset()
    #: Servers whose latest failure was a start that ran out of time
    #: (:func:`~kiro_crew.acp.mcp_reattempt.is_start_timeout_failure`). Kept
    #: while the host starts one again, when ``_failures`` holds no reason for it,
    #: so :meth:`given_up` can tell that re-attempt apart.
    #: Holds only names the report tracks (:meth:`_tracked`).
    _start_timed_out: set[str] = field(default_factory=set)
    #: Servers a config write added or changed after this session started, on a
    #: backend that applies no such change to a running session. Listed in
    #: :meth:`restart_to_load` until the next session, which loads them. Set
    #: through :meth:`mark_restart_to_load`.
    _reload_pending: tuple[str, ...] = ()
    #: Servers of the agent's spec that Kiro Crew decided not to hand this session,
    #: each with its reason code (:data:`WITHHELD_REASONS`). Set by
    #: :meth:`record_withheld`; read through :meth:`withheld`.
    _withheld: dict[str, str] = field(default_factory=dict)
    #: How many withhold decisions :meth:`record_withheld` did not keep: past the
    #: bound, or a name or code it refused. Its own count, never in :attr:`left_out`.
    withheld_omitted: int = 0
    #: Whether a ``registry`` withhold waits for the host's first report
    #: (:meth:`record_withheld` *wait_for_host*).
    _withheld_waits: bool = True
    #: Servers a tokenless probe found asking for a sign-in, not connected since: a
    #: ``failed`` entry for one reads as awaiting authorization (:meth:`set_unauthorized`).
    _unauthorized: frozenset[str] = frozenset()
    #: True once ``begin_session`` has run. Distinguishes "no session" from "a
    #: session that has reported nothing yet" — see ``payload``. Without it, the
    #: kiro-cli path (whose wire roster is empty by design) reads as no session.
    _started: bool = False
    #: ``time.monotonic()`` when :meth:`begin_session` last ran: how long this
    #: session's servers have had to start (:meth:`given_up`).
    began_at: float = 0.0
    #: ``JsonRpcMessage.received_at`` of the frame that first reported each server up
    #: or failed in this attempt, for the start's MCP timing line: marked names only.
    settled_at: dict[str, float] = field(default_factory=dict)
    start_failure_reason: Any = None  #: ``mcp_start_reason.StartReasons``, one per attempt

    def begin_session(self, servers: Any) -> None:
        """Start a report for a new session attempt, discarding any prior one.

        Named for what it does rather than for the roster it takes, because the
        discard is the load-bearing half. A ``session/load`` that fails still
        drains notifications first, so its frames land here; the client then
        falls back to ``session/new``, and without this the failed attempt's
        servers — INCLUDING ready ones — would be published as the replacement
        session's own. That is a false all-clear, the exact reading this view
        exists to remove, so a report must never span two attempts. Every caller
        is a session-establishment point, which is why the clear belongs here and
        not at any one of them.
        """
        self.began_at = time.monotonic()
        self.settled_at = {}
        self._cut.clear()
        self.configured, _ = self._keep("configured", _roster(servers))
        self.unresolved_refs = ()
        self.header_secret_refs = ()
        self.header_secret_refs_omitted = 0
        self.env_placeholder_refs = ()
        self.env_placeholder_refs_omitted = 0
        self.no_tools = ()
        self.no_tools_omitted = 0
        self.pruned_omitted = 0
        self.crew_left_out = ()
        self.generation, self.start_failure_reason = self.generation + 1, None
        self.declared = ()
        self.declared_omitted = 0
        self.switched_off = ()
        self.secret_withheld = ()
        self.registry_dropped = ()
        self.governance_off = False
        self._snapshot_at = 0
        self._heard = False
        self.left_to_turn, self.left_omitted = (), 0
        self.turn_told = _UNTOLD
        self.turn_block = _NO_BLOCK
        self._reported.clear()
        self._host_disabled.clear()
        self._host_pending.clear()
        self._started = True
        self._ready.clear()
        self._failed.clear()
        self._awaiting_auth.clear()
        self._sign_in_suspected.clear()
        self._failures.clear()
        self._blocked = {}
        self._identity_provider = ""
        self._client_credentials = ()
        self._reattempting = frozenset()
        self._start_timed_out.clear()
        self._reload_pending = ()
        self._withheld = {}
        self.withheld_omitted = 0
        self._withheld_waits = True
        self._unauthorized = frozenset()

    @property
    def left_out(self) -> int:
        """How many servers this report does not track because a list was full.

        Not zero makes the report partial: a server with no report may be one
        it left out, so having none does not mean still starting
        (:meth:`not_ready`), and no first prompt counts as told. It stays so
        until the session starts again (:meth:`begin_session`).
        """
        return sum(self._cut.values())

    def _keep(
        self, what: str, items: Iterable[str], cap: int = _STATUS_CAP
    ) -> tuple[tuple[str, ...], int]:
        """What the list *what* keeps of *items*, and how many it left out, recorded.

        THE cut for a list of server states (``mcp_report_bound.keep``). The
        recorded count never goes down before the session starts again: a later
        value of the list that fits does not bring back the name left out.
        """
        kept, more = keep(items, cap)
        if more > self._cut.get(what, 0):
            self._cut[what] = more
        return kept, more

    def set_reattempting(self, names: set[str] | frozenset[str]) -> None:
        """Record which failed servers the session still re-attempts itself."""
        self._reattempting = frozenset(names)

    def set_unauthorized(self, names: set[str] | frozenset[str]) -> None:
        """Record which servers a probe found asking for a sign-in; a failed one now awaits it.

        The answer lands outside any frame, so its move is announced through :attr:`on_change` here.
        """
        self._unauthorized = frozenset(sanitize_sink_text(name, _NAME_CAP) for name in names)
        moved = [
            self._record(_ACTION_OAUTH, name)
            for name in [name for name in self._failed if name in self._unauthorized]
        ]
        if any(moved):
            self._announce()

    def include_configured(self, names: tuple[str, ...]) -> None:
        """Add active-agent declarations without restarting this session's report."""
        left_out = self._cut.get("configured", 0)
        self.configured, more = self._keep("configured", (*self.configured, *_clean(names)))
        if left_out:
            # The names the roster left out before are still left out.
            self._cut["configured"] = left_out + more
        self._started = True

    def record_unresolved_refs(self, refs: Any) -> None:
        """Record the spec refs that named no server in Crew's projection.

        The guard's claim, not a stronger one: Crew's projection delivers none of
        them, and the harness may still mount a same-named server from its own
        configuration beyond the ``mcp.json`` files the spec opts in to, which
        neither the guard nor this report reads.

        Sanitized and capped on the same terms as a server name: a ref is
        config-derived, so an installed app chooses the text, and it reaches a log
        line, a JSON payload and a DOM node. Set rather than accumulated -- the
        guard evaluates the whole spec against the whole wire array in one pass,
        so a second call is a re-evaluation of the same question and replaces the
        answer instead of appending to it.

        Only strings are taken. The guard emits nothing else, and stringifying a
        non-string would put a row reading ``None`` or ``7`` in front of a user as
        though the spec had asked for a server by that name.
        """
        self.unresolved_refs, _ = self._keep("unresolved_refs", _clean(_listed(refs)), _BUCKET_CAP)

    def record_declared(self, spec: Any, mcp_json: Iterable[str] = ()) -> None:
        """Record the servers the agent spec *spec* declares and leaves enabled.

        Set rather than accumulated, like :meth:`record_unresolved_refs`: it is
        read from the one spec the session started on. A muted server (any
        ``disabled`` but an absent or literal ``false``, the same rule the launch
        uses) is not expected to start, so it is left out. *mcp_json* names the
        servers the spec's opt-in mounts from the user's ``mcp.json``
        (``agent_sdk.mcp_json_reach.mcp_json_server_names``), which the host starts
        and reports like the spec's own; they follow the spec's. Names
        are sanitized and capped like a frame's, so they compare equal to the
        names the frames report.
        """
        servers = spec.get("mcpServers") if isinstance(spec, dict) else None
        names = [
            str(raw)
            for raw, entry in (servers.items() if isinstance(servers, dict) else ())
            if not mcp_entry_is_muted(entry)
        ]
        self.declared, self.declared_omitted = self._keep("declared", _clean((*names, *mcp_json)))

    def record_switched_off(self, spec: Any) -> None:
        """Record the servers the agent spec *spec* declares and its owner muted.

        The other half of :meth:`record_declared`, read from the WHOLE spec: a
        muted server is never sent to the host, so a spec cut down to what was
        sent does not name it. Set, not accumulated. A server kept muted only
        because its program was not found is not switched off: the drop record
        names it as not found (``mcp_prune.spec_dropped_servers``).
        """
        servers = spec.get("mcpServers") if isinstance(spec, dict) else None
        muted = (
            raw
            for raw, entry in (servers.items() if isinstance(servers, dict) else ())
            if mcp_entry_is_muted(entry) and not is_missing_mute(entry)
        )
        self.switched_off, _ = self._keep("switched_off", _clean(muted))
        withheld = (
            raw
            for raw, entry in (servers.items() if isinstance(servers, dict) else ())
            if is_withheld_mute(entry)
        )
        self.secret_withheld, _ = self._keep("secret_withheld", _clean(withheld))

    def record_withheld(
        self, withheld: Iterable[tuple[Any, Any]], *, wait_for_host: bool = True
    ) -> None:
        """Record the servers Kiro Crew decided not to hand this session, with why.

        *withheld* is the projection's ``(server, reason code)`` pairs
        (``SessionExtras.withheld_servers``), decided before ``session/new``, so
        this is called right after :meth:`begin_session`, which clears it. Set,
        not accumulated: one projection's decisions. A code outside
        :data:`WITHHELD_REASONS`, or a name the report's cleaning would change, is
        not kept: a reader matches the spec's own name, and a name spelled another
        way would name no server of it. Every decision not kept is counted in
        :attr:`withheld_omitted`, so a reader knows the record is not whole.

        *wait_for_host* holds a ``registry`` record back until the host has reported
        anything (:meth:`withheld`). True for KAS, which may still start that server
        from a route Kiro Crew does not see. False for a harness that is handed only
        the session array (claude, codex), where nothing else can start it and the
        host may send no status frame at all.
        """
        codes: dict[str, str] = {}
        refused = 0
        for name, code in withheld:
            clean = sanitize_sink_text(name, _NAME_CAP) if isinstance(name, str) else ""
            if clean and clean == name and code in WITHHELD_REASONS:
                codes.setdefault(name, code)
            else:
                refused += 1
        # Cut without counting it in ``left_out``: a payload-only key must not make
        # every other server's state read as partial.
        kept, more = keep(codes, _STATUS_CAP)
        self._withheld = {name: codes[name] for name in kept}
        self.withheld_omitted = refused + more
        self._withheld_waits = wait_for_host

    def record_client_credentials(self, names: Iterable[Any]) -> None:
        """Record the servers this session sent with ``oauth.mode``
        ``client-credentials`` (``mcp_report_bound.client_credentials_names``),
        right after :meth:`begin_session`, which clears it. Names only, cleaned
        like every other name, at most the status cap."""
        sent: list[str] = []
        for name in names:
            clean = sanitize_sink_text(name, _NAME_CAP) if isinstance(name, str) else ""
            if clean and clean == name:
                sent.append(name)
        self._client_credentials, _ = keep(sent, _STATUS_CAP)

    def withheld(self) -> dict[str, str]:
        """``{server: reason code}`` for each recorded withhold the host has not contradicted.

        Host evidence wins: a name the session's array carries (:attr:`configured`),
        or that the host reported in any state (a bucket, a status snapshot entry,
        a registry drop), is left out, and so is one a config write put in
        ``reload_pending``. A pi handoff refusal stays though the array carries it:
        pi mounts only what its handoff file names. A registry withhold is left out
        until the host has reported anything (``_heard``): KAS may still run that
        name from a route Kiro Crew does not see, and its first frames say so. A
        record made with ``wait_for_host=False`` does not wait.
        """
        if not self._withheld:
            return {}
        seen = {*self._tracked(), *self.registry_dropped, *self._reload_pending}
        handoff = (WITHHELD_NAME_REFUSED, WITHHELD_TRANSPORT_REFUSED)
        return {
            name: code
            for name, code in self._withheld.items()
            if name not in seen
            and (code in handoff or name not in self.configured)
            and (code != WITHHELD_REGISTRY or self._heard or not self._withheld_waits)
        }

    def declared_unreported(self) -> tuple[str, ...]:
        """Declared servers that have not reported at all yet, in spec order."""
        return self.unreported(self.declared)

    def unreported(self, names: tuple[str, ...]) -> tuple[str, ...]:
        """*names* with no ready, failed, awaiting-authorization or disabled report yet, in order."""
        reported = {*self._ready, *self._failed, *self._awaiting_auth, *self._host_disabled}
        return tuple(name for name in names if name not in reported)

    def declared_never_reported(self) -> tuple[str, ...]:
        """Declared servers with no report at all, for the run's notice.

        A failed or awaiting-authorization server is already named, with its
        reason, by :meth:`problem_summary`; this names only the ones nothing else
        does. Servers past the cap are among them, counted as one entry.
        """
        missing = list(self.declared_unreported())
        if self.declared_omitted:
            missing.append(f"{self.declared_omitted} more declared server(s), not tracked")
        return tuple(missing)

    def declared_not_ready(self) -> tuple[str, ...]:
        """Declared servers this session cannot use: failed, awaiting auth, disabled or unreported.

        Servers past the cap are not tracked, so nothing can say they are ready:
        they are counted as one trailing entry rather than read as fine.
        """
        missing = [name for name in self.declared if name not in self._ready]
        if self.declared_omitted:
            missing.append(f"{self.declared_omitted} more declared server(s), not tracked")
        return tuple(missing)

    def not_ready(self) -> dict[str, tuple[str, ...]]:
        """The servers this session cannot use right now, by what is true of each.

        THE reading of "is this server usable, and if not, why", so every reader
        names a server's state in the same words. Names only, never a failure
        reason: a reason is the server's own output (see :meth:`problem_summary`).

        Each name is in exactly one state, tested in this order:

        * ``disabled``: its owner switched it off, or the host reports it disabled.
        * ``registry_dropped``: the host's registry dropped it; it will not start.
        * ``needs_sign_in``: it waits for a person to authorize it.
        * ``failed``: it reported a failed start (a server Crew left out as
          unstartable is one of these).
        * ``connecting``: the session expects it (the spec declares it, Kiro
          Crew sent it on the wire, or the host's latest snapshot lists it as
          not settled) and it has not reported a settled state. Only on a host
          that has reported something: one that never reports claims nothing.
          Once the bound kept a report out (:attr:`left_out`), only the ones
          the host lists as not settled: the rest may be the report left out.

        Empty states are left out, so a session whose servers are all usable
        answers ``{}``. The sources are each bounded already (:data:`STATUS_CAP`
        names), so they are joined whole and a name is placed by what is true of
        it. No list is cut here: a cut would leave a server out of every state
        without a word, and one made before placing would let servers that are
        ready crowd a connecting one out of the answer.
        """
        off = tuple(dict.fromkeys((*self.switched_off, *sorted(self._host_disabled))))
        settled = {*off, *self.registry_dropped}
        # With a report left out, a server that has none may be the one left out.
        own = () if self.left_out else (*self.declared, *self.configured, *self.left_to_turn)
        expected = tuple(dict.fromkeys((*own, *sorted(self._host_pending))))
        # A host that has reported nothing may be one that never reports: nothing is claimed.
        heard = self._heard
        states = {
            "disabled": off,
            "registry_dropped": tuple(n for n in self.registry_dropped if n not in off),
            "needs_sign_in": tuple(n for n in self._awaiting_auth if n not in settled),
            "failed": tuple(n for n in self._failed if n not in settled),
            "connecting": self.still_starting(expected) if heard else (),
        }
        return {state: names for state, names in states.items() if names}

    def still_starting(self, names: Iterable[str]) -> tuple[str, ...]:
        """Those of *names* that have reached no settled state, in their order.

        THE test for "still starting". :meth:`not_ready` reads it for its
        ``connecting`` row, and the first-turn hold and its decision read it for
        the servers a start left to its turn (``session_handle_mcp``): one
        function, so what is named and what is waited for cannot disagree.
        """
        settled = {*self.switched_off, *self._host_disabled, *self.registry_dropped}
        return tuple(n for n in self.unreported(tuple(names)) if n not in settled)

    def given_up(self, after_secs: float) -> tuple[str, ...]:
        """The servers this session's host is not bringing up, in report order.

        For another session on the same host and config that is about to wait for
        the same servers (a sub-agent of this session): waiting there for one of
        these only spends its bound. Two kinds, read from :meth:`not_ready`:

        * ``failed``: the host gave up on it, and does not try it again on its own
          (:meth:`set_reattempting`).
        * ``connecting``: still starting although this session began more than
          *after_secs* ago, so it is hung, or queued behind hung ones.

        Not one the host is re-attempting (it may come up now, say with a
        credential it lacked), unless its last failure was a start that ran out
        of time: a second start takes as long as the first, longer than another
        session's wait for it.

        Nothing else: a server waiting for a sign-in has reported, so no wait
        holds for it, and one switched off or dropped by a registry is never
        waited for.
        """
        states = self.not_ready()
        late = time.monotonic() - self.began_at > after_secs if self._started else False
        given_up = (*states.get("failed", ()), *(states.get("connecting", ()) if late else ()))
        retrying = self._reattempting - self._start_timed_out
        return tuple(name for name in given_up if name not in retrying)

    def note_turn_told(self, mark: str, named: Iterable[str]) -> None:
        """A block marked *mark* spells out the servers *named* as still starting."""
        self.turn_told = (mark, frozenset(named))

    def note_turn_block(self, block: str, again: Callable[[], str]) -> None:
        """A turn's context carries *block*; *again* builds it from the states as they are then."""
        self.turn_block = (block, again)

    def fold_frame(self, msg: JsonRpcMessage) -> bool:
        """Fold in one frame this session OWNS, as it arrives. True when the report changed.

        THE fold (see the module docstring): a transport calls it once for each
        frame it has established is this session's, at the point the frame first
        reaches the session. A change is announced through :attr:`on_change`,
        which must not fail the transport that called it.
        """
        changed = self.record_frame(msg, owned=True)
        if changed:
            self._announce()
        return changed

    def _announce(self) -> None:
        """Tell :attr:`on_change` the report moved. Never fails its caller."""
        if self.moved is not None:
            self.moved.set()
        if self.on_change is None:
            return
        try:
            self.on_change()
        except Exception:  # noqa: BLE001 - a reader's hook never breaks a reader loop
            logger.debug("MCP report change hook failed", exc_info=True)

    def fold_mark(self) -> int:
        """A mark for :meth:`forget_reported`: every frame read from now on is after it."""
        return self._folds

    def forget_reported(self, before: int) -> None:
        """Drop what frames read before the mark *before* reported, and nothing else.

        Called once a session's agent has really switched, with the mark taken
        just before the switch was requested: those frames described the
        previous agent's servers. A server a later frame reported stays (the
        host can report the new agent's servers before it answers the switch),
        and so does everything Kiro Crew recorded itself: a server it left out,
        a governed drop, a mount-check finding. A server dropped here that is in
        fact up reads as not reported until it reports again, which is the safe
        direction. A change is announced through :attr:`on_change`.
        """
        stale = {name for name, at in self._reported.items() if at <= before}
        dropped_stale = self._snapshot_at <= before and bool(self.registry_dropped)
        if not stale and not dropped_stale:
            return
        for bucket in (self._ready, self._failed, self._awaiting_auth):
            bucket[:] = [name for name in bucket if name not in stale]
        for name in stale:
            self._failures.pop(name, None)
            self._reported.pop(name, None)
            self.settled_at.pop(name, None)
        self._start_timed_out -= stale
        self._host_disabled -= stale
        self._host_pending -= stale
        if dropped_stale:
            self.registry_dropped = ()
        self._announce()

    def _tracked(self) -> set[str]:
        """Every name a bucket or a host set holds: what a fold mark may name."""
        named = {*self._ready, *self._failed, *self._awaiting_auth}
        return named | self._host_disabled | self._host_pending

    def _mark_reported(self, name: str) -> None:
        """Note that the frame being read reported *name*, if the report tracks it.

        A name the caps refused is tracked nowhere, so there is nothing
        :meth:`forget_reported` could drop for it: it gets no mark, and a name
        that has left every bucket and set loses the mark it had. That keeps
        the marks within the same bound as what they describe.
        """
        if name in self._tracked():
            self._reported[name] = self._folds
        else:
            self._reported.pop(name, None)
            self.settled_at.pop(name, None)

    def hand_over(self, successor: McpSessionReport) -> None:
        """Move this report's reader to *successor*, the report replacing it, and tell it.

        A session whose transport re-opens it (a fresh conversation, a changed
        server set) gets a new report; the reader that was following this one
        follows that one from here on.
        """
        successor.on_change, self.on_change = self.on_change, None
        successor._announce()

    def record_pruned(self, name: Any, reason: Any) -> bool:
        """Record a server Crew left out of this session's array before sending it.

        It lands in the FAILED bucket with *reason*, because that is what it is to
        the reader: a server this session cannot use, whose startup needs fixing.
        Sanitized and capped like a frame's name and error. Call it after
        :meth:`begin_session`, which clears the buckets. Returns True when the
        report changed.
        """
        clean = sanitize_sink_text(str(name or ""), _NAME_CAP)
        if not clean:
            return False
        changed = self._record(
            _ACTION_INIT_FAILURE, clean, sanitize_sink_text(str(reason or ""), _ERROR_CAP)
        )
        if clean in self._failed and clean not in self.crew_left_out:
            self.crew_left_out = (*self.crew_left_out, clean)
        return changed

    def record_pruned_late(self, reasons: Mapping[str, str]) -> None:
        """:meth:`record_pruned` for servers learned of after the start, announced once."""
        if any([self.record_pruned(name, reason) for name, reason in reasons.items()]):
            self._announce()

    def has_reported(self, name: Any) -> bool:
        """True when the report holds a settled state for *name* (see :meth:`unreported`)."""
        return not self.unreported((sanitize_sink_text(str(name or ""), _NAME_CAP),))

    def server_claim(self, name: str) -> str:
        """Whether this session holds the server *name*, as far as the report can tell.

        ``"held"``: a host frame for this session reported it. ``"maybe"``: the
        report is partial, has heard nothing from the host yet, or names it only
        from what Crew recorded itself (the wire roster, a pruned server).
        ``"no"``: otherwise. *name* is compared as already cleaned.
        """
        if name in self._reported:
            return "held"
        if self.left_out or not self._heard:
            return "maybe"
        if name in self.configured or name in self._tracked():
            return "maybe"
        return "no"

    def record_not_mounted(self, names: Any) -> list[str]:
        """Record servers the harness never started, as the mount check found them.

        Each lands in the FAILED bucket with :data:`NOT_MOUNTED_REASON`, so every
        reader of that bucket (the MCP panel, :meth:`problem_summary`) shows it
        with no new field. A server that already reported (:meth:`has_reported`)
        is left alone: its own frame is better evidence than the broker's silence.
        The finding lands outside any frame, after a reader may already follow
        the report, so a change is announced through :attr:`on_change` here.
        Returns the names recorded.
        """
        recorded: list[str] = []
        for raw in names if isinstance(names, (list, tuple)) else ():
            if not isinstance(raw, str):
                continue
            name = sanitize_sink_text(raw, _NAME_CAP)
            if not name or name in recorded:
                continue
            if self.has_reported(name):
                continue
            if self._record(_ACTION_INIT_FAILURE, name, NOT_MOUNTED_REASON):
                recorded.append(name)
        if recorded:
            self._announce()
        return recorded

    def record_sign_in_asked(self, names: Any) -> list[str]:
        """Note servers Crew's own credential-free probe found asking for a sign-in.

        Advisory only: they go to ``sign_in_suspected`` in the payload, never to a
        bucket or :meth:`not_ready`, because the host may already hold their
        sign-in and no reader may then call them unusable. A server that reported
        on its own is left out: its own frame is better evidence. Bounded at
        :data:`BUCKET_CAP`. Announces the change. Returns the names noted.
        """
        before = tuple(self._sign_in_suspected)
        fresh = (
            sanitize_sink_text(raw, _NAME_CAP)
            for raw in (names if isinstance(names, (list, tuple)) else ())
            if isinstance(raw, str) and not self.has_reported(raw)
        )
        kept, _more = keep((n for n in (*before, *fresh) if n), _BUCKET_CAP)
        self._sign_in_suspected = list(kept)
        noted = [n for n in kept if n not in before]
        if noted:
            self._announce()
        return noted

    def record_pruned_omitted(self, count: Any) -> bool:
        """Record how many pruned servers were past the cap and are not listed.

        Call it after :meth:`begin_session`. A non-integer or negative count reads
        as zero. Returns True when the report changed.
        """
        value = count if isinstance(count, int) and not isinstance(count, bool) else 0
        before = self.pruned_omitted
        self.pruned_omitted = max(0, value)
        return self.pruned_omitted != before

    def record_header_secret_refs(self, entries: Any, omitted: int = 0) -> None:
        """Record the remote servers whose headers carry a ``secret://`` reference.

        Set rather than accumulated, like :meth:`record_unresolved_refs`: the
        guard reads the whole roster in one pass. Strings only, each sanitized and
        bounded at :data:`_ERROR_CAP`. *omitted* is the guard's own count of
        servers it did not list; the guard caps its entries below the bucket.
        """
        self.header_secret_refs, more = keep(_clean(_listed(entries), _ERROR_CAP), _BUCKET_CAP)
        self.header_secret_refs_omitted = more + (
            omitted if isinstance(omitted, int) and omitted > 0 else 0
        )

    def record_env_placeholder_refs(self, entries: Any, omitted: int = 0) -> None:
        """Record the stdio servers whose ``env`` references an unset variable.

        The twin of :meth:`record_header_secret_refs`, for
        ``mcp_ref_guard.warn_unset_env_placeholders``.
        """
        self.env_placeholder_refs, more = keep(_clean(_listed(entries), _ERROR_CAP), _BUCKET_CAP)
        self.env_placeholder_refs_omitted = more + (
            omitted if isinstance(omitted, int) and omitted > 0 else 0
        )

    def record_no_tools(self, names: Any) -> bool:
        """Record the servers that started but gave this session no tool.

        Set rather than accumulated, like :meth:`record_unresolved_refs`: each
        call is a fresh reading of the whole inventory. Capped at the bucket
        size; names past the cap are counted in :attr:`no_tools_omitted`.
        Returns True when the answer changed.
        """
        before = (self.no_tools, self.no_tools_omitted)
        self.no_tools, self.no_tools_omitted = keep(_clean(_listed(names)), _BUCKET_CAP)
        return (self.no_tools, self.no_tools_omitted) != before

    def record_frame(self, msg: JsonRpcMessage, *, owned: bool) -> bool:
        """Fold one notification in. Returns True when the report changed.

        Non-registration frames and frames with no server name are ignored, so
        a caller can hand over every notification it drains without filtering.

        ``owned`` is the caller's answer to "is this frame provably THIS session's?", and
        it is required rather than defaulted because only the caller knows its own
        transport. On an exclusive transport every frame belongs to the one session by
        construction. On the shared multiplexed runtime it does not: a frame naming no
        session is broadcast to every registered queue, and the runtime marks it
        (``fanout_no_owner``) only once MORE THAN ONE queue is registered — correct for a
        consumer that merely measures its own activity, but not for this one. A lone
        registered session would otherwise be handed a co-tenant's sessionless frame
        unmarked and publish that server as its own, the exact wrong answer in the one
        view whose whole purpose is to be the session's own. So the multiplexed caller
        must require the frame to NAME it, not merely to be unmarked.
        """
        if not owned:
            return False
        self._folds += 1
        if msg.is_method(METHOD_MCP_GOVERNANCE_DISABLED):
            changed = not self.governance_off
            self.governance_off = True
            return changed
        if msg.is_method(METHOD_KAS_MCP_STATUS):
            snapshot = read_status_snapshot(
                msg.params,
                cap=_STATUS_CAP,
                dropped_fields=REGISTRY_FILTER_FIELDS,
                clean_name=lambda text: sanitize_sink_text(text, _NAME_CAP),
                clean_error=lambda text: sanitize_sink_text(text, _ERROR_CAP),
            )
            if snapshot is None:
                return False
            self._heard = True
            self._snapshot_at = self._folds
            whole, refused = not self._cut, self._cut.get("reports", 0)
            said_blocked = (snapshot.blocked, snapshot.identity_provider)
            changed_blocked = said_blocked != (self._blocked, self._identity_provider)
            self._blocked, self._identity_provider = said_blocked
            # A status frame is the host's whole list: its dropped, disabled, pending replace.
            said = (snapshot.dropped, snapshot.disabled, snapshot.pending)
            changed = changed_blocked or said != (
                self.registry_dropped,
                self._host_disabled,
                self._host_pending,
            )
            self.registry_dropped, self._host_disabled, self._host_pending = said
            # Each name the host lists here is the host's to describe, not the probe's.
            for listed in (*snapshot.dropped, *snapshot.disabled, *snapshot.pending):
                self._forget_sign_in_suspected(listed)
            if snapshot.omitted > self._cut.get("snapshot", 0):
                self._cut["snapshot"] = snapshot.omitted
            for name, status, needs_sign_in, error in snapshot.servers:
                if needs_sign_in or (status == "failed" and name in self._unauthorized):
                    action = _ACTION_OAUTH
                elif status == "failed":
                    action = _ACTION_INIT_FAILURE
                elif status == "connected":
                    action = _ACTION_INITIALIZED
                else:
                    # The host now speaks for this server: the probe's guess goes.
                    self._forget_sign_in_suspected(name)
                    # A reconnect is pending, not the old connection or failure. A
                    # server awaiting sign-in stays: its consent link is still open.
                    # A disabled one is switched off, not failed: ``_host_disabled``
                    # holds it (``not_ready``'s ``disabled``), so it leaves every bucket.
                    leaves: tuple[list[str], ...] = (self._ready, self._failed)
                    if status == "disabled":
                        leaves = (*leaves, self._awaiting_auth)
                        self._start_timed_out.discard(name)
                    for bucket in leaves:
                        if name in bucket:
                            bucket.remove(name)
                            changed = True
                    changed = self._failures.pop(name, None) is not None or changed
                    self._mark_reported(name)
                    continue
                changed = self._record(action, name, error, explain=True) or changed
                self._mark_reported(name)
                if action != _ACTION_OAUTH and name in self._reported:
                    self.settled_at.setdefault(name, msg.received_at)
            # A name the snapshot dropped from the host's sets keeps no mark.
            tracked = self._tracked()
            for name in [name for name in self._reported if name not in tracked]:
                del self._reported[name]
                self.settled_at.pop(name, None)
            self._start_timed_out &= tracked
            more = snapshot.omitted + self._cut.get("reports", 0) - refused
            if more:
                logger.warning(
                    "MCP status snapshot: %d server report(s) left out, past the %d a "
                    "session's report keeps",
                    more,
                    _STATUS_CAP,
                )
            return changed or whole != (not self._cut)
        action = classify_notification(msg)
        if action not in REPORT_ACTIONS:
            return False
        name = server_name_of(msg)
        if not name:
            # Without a name the frame cannot be correlated with a server, and a
            # nameless row would read as a real server that failed.
            return False
        error = ""
        if action == _ACTION_INIT_FAILURE:
            params = msg.params if isinstance(msg.params, dict) else {}
            error = sanitize_sink_text(str(params.get("error") or ""), _ERROR_CAP)
        self._heard = True
        changed = self._record(action, name, error, explain=True)
        self._mark_reported(name)
        if action != _ACTION_OAUTH and name in self._reported:
            self.settled_at.setdefault(name, msg.received_at)
        return changed

    def record_event(
        self,
        kind: str,
        server_name: str,
        error: str = "",
        *,
        fanout_no_owner: bool = False,
        from_host: bool = True,
    ) -> bool:
        """Fold in a registration signal that arrived as an ``AcpEvent``.

        The init drain consumes the raw frames, so the ones that come later —
        a server finishing init after its OAuth callback, or failing mid-session
        — only ever reach the dashboard as events. Both transports emit the same
        events, so recording them here keeps the live path single even though
        init capture has to sit in each transport's own drain.

        ``fanout_no_owner`` carries the same provenance ``record_frame`` reads off
        the frame: set it from ``AcpEvent.runtime_global``. ``from_host=False`` is
        for a record Kiro Crew makes itself (a governed drop): it is no evidence
        that the host reports its servers (:attr:`_heard`).
        """
        action = _EVENT_ACTIONS.get(kind)
        if action is None:
            return False
        if fanout_no_owner:
            # Same refusal as ``record_frame``, for the same reason: an MCP
            # notification carries no sessionId, so on a shared runtime it is
            # fanned out to every co-tenant. Recording it would credit this
            # session with a server it may not have. Kept here rather than at the
            # call site so both ownership rules live together and the event path
            # cannot miss the rule the frame path has.
            return False
        name = sanitize_sink_text(str(server_name or ""), _NAME_CAP)
        if not name:
            return False
        self._heard = self._heard or from_host
        error = sanitize_sink_text(str(error or ""), _ERROR_CAP)
        return self._record(action, name, error, explain=from_host)

    def _refuse_report(self, name: str) -> bool:
        """Count a report of *name* that a full bucket kept out. True when it made the report partial.

        What a snapshot said of *name* before it settled is stale, so *name* is
        left in no state: the report does not track it.
        """
        whole = not self._cut
        self._cut["reports"] = self._cut.get("reports", 0) + 1
        self._host_pending.discard(name)
        return whole

    def _forget_sign_in_suspected(self, name: str) -> None:
        """Drop the probe's advisory for *name* once the host reports it itself."""
        if name in self._sign_in_suspected:
            self._sign_in_suspected.remove(name)

    def _record(self, action: str, name: str, error: str = "", explain: bool = False) -> bool:
        """Move ``name`` into ``action``'s bucket; a host's failed start (*explain*) is named."""
        if explain and action == _ACTION_INIT_FAILURE and self.start_failure_reason:
            error = self.start_failure_reason(name, error, name in self._ready)
        self._forget_sign_in_suspected(name)
        target = {
            _ACTION_INITIALIZED: self._ready,
            _ACTION_INIT_FAILURE: self._failed,
            _ACTION_OAUTH: self._awaiting_auth,
        }[action]
        before = (tuple(self._ready), tuple(self._failed), tuple(self._awaiting_auth))
        prior_error = self._failures.get(name, "")
        # Whether ``name`` is already tracked decides what a full target bucket
        # means. A NEW name past the cap is dropped whole — the cap exists to
        # bound spam, and letting an unbounded stream of fresh names displace
        # tracked servers would defeat it. But a TRACKED server transitioning
        # into a full bucket must still move: removing it from its old bucket
        # and then refusing it at the full one would erase a server the report
        # was already describing (the worst direction — a real server silently
        # vanishing). For that case the oldest entry in the target is evicted
        # instead; the evicted server degrades to "no report", which is an
        # absent claim rather than the wrong one.
        tracked = any(name in bucket for bucket in (self._ready, self._failed, self._awaiting_auth))
        if not tracked and name not in target and len(target) >= _STATUS_CAP:
            return self._refuse_report(name)
        for bucket in (self._ready, self._failed, self._awaiting_auth):
            if bucket is not target and name in bucket:
                bucket.remove(name)
        if name not in target:
            if len(target) >= _STATUS_CAP:
                evicted = target.pop(0)
                self._refuse_report(evicted)
                self._failures.pop(evicted, None)
                self._start_timed_out.discard(evicted)
                if evicted not in self._host_disabled and evicted not in self._host_pending:
                    self._reported.pop(evicted, None)
                    self.settled_at.pop(evicted, None)
            target.append(name)
        if action == _ACTION_INIT_FAILURE:
            # A name that reaches this point always landed in the bucket: the
            # over-cap drop for new names happens at the early return above, and
            # a tracked transition evicts to make room. So the reason dict stays
            # bounded by the buckets it describes.
            #
            # An empty error CLEARS the stored reason rather than leaving the
            # previous one standing. A retry that fails again without saying why
            # is still the current state of that server, so keeping the earlier
            # text would present a reason this failure never gave — the same
            # stale-evidence defect, one layer in, that this view exists to
            # remove.
            if error:
                self._failures[name] = error
            else:
                self._failures.pop(name, None)
            if is_start_timeout_failure(error):
                self._start_timed_out.add(name)
            else:
                self._start_timed_out.discard(name)
        else:
            self._start_timed_out.discard(name)
            # A server that has since initialized (or gone back to asking for
            # authorization) must not keep showing the stale reason it failed
            # with, which is exactly the misleading evidence this view removes.
            self._failures.pop(name, None)
        after = (tuple(self._ready), tuple(self._failed), tuple(self._awaiting_auth))
        return after != before or self._failures.get(name, "") != prior_error

    @property
    def empty(self) -> bool:
        """True when nothing has been recorded and no roster was sent."""
        return not (
            self.configured
            or self.unresolved_refs
            or self.header_secret_refs
            or self.env_placeholder_refs
            or self.no_tools
            or self._ready
            or self._failed
            or self._awaiting_auth
        )

    def problem_summary(self, *, include_reasons: bool = True) -> str:
        """One line naming the servers this session cannot use, or ``""`` if clean.

        A METHOD rather than a module function taking a payload: a consumer that
        must not import this layer (``agent_sdk``'s boundary gate refuses any new
        ACP edge) already holds the report itself through
        ``LLMProvider.mcp_session_report()``, so reaching the summary through the
        object it has costs it no import at all. It is declared on the
        ``SessionMcpReport`` protocol beside ``payload`` for the same reason that
        one is declared: a consumer must be able to name the capability instead of
        probing for it.

        Four buckets, kept apart because the reader's next move differs: a server
        that FAILED needs its startup fixed, one AWAITING AUTHORIZATION needs a
        person to authorize it, an UNRESOLVED REF means the agent spec asked
        for a server nothing configured -- so there is no row for it to be missing
        from -- and one that GAVE NO TOOLS started fine but lost its tools, most
        often to a same-named tool on another server. ``ready`` and ``configured`` are deliberately absent: this is the
        summary a consumer prints only when something is wrong, and naming the
        healthy servers in it would make the clean case indistinguishable at a
        glance.

        Empty-on-clean, so a caller's silence-when-fine behaviour is this method's
        return value rather than a condition each caller repeats.

        ``include_reasons=False`` drops the failure text and keeps the names. A
        reason is the failing server's OWN startup output -- remote content in the
        OAuth and network cases -- and it is sanitized for credentials, URLs,
        control characters and length, none of which neutralizes a natural-language
        instruction. That is harmless in a log a person reads and is not harmless
        in a model's prompt, so the sink that feeds a model asks for the summary
        without it instead of trusting a scrubber to disarm prose. That reading
        also leaves out the env-placeholder bucket: such a server did start, and
        the model sink tells a run its servers are not mounted.
        """
        parts: list[str] = []
        if self._failed:
            described = [
                (
                    f"{name} ({self._failures[name]})"
                    if include_reasons and self._failures.get(name)
                    else name
                )
                for name in self._failed
            ]
            parts.append(
                "failed to start: "
                + _joined(described)
                + (
                    f" (+{self.pruned_omitted} more left out as unstartable, not listed)"
                    if self.pruned_omitted
                    else ""
                )
            )
        restart = self._credential_restart()
        if restart:
            parts.append(
                "missing a credential, or its credential was rejected (once the credential "
                "works, start a new session to load it): " + _joined(restart)
            )
        if self._awaiting_auth:
            parts.append("awaiting authorization: " + _joined(list(self._awaiting_auth)))
        if self.unresolved_refs:
            parts.append(
                "declared by the agent spec but not configured: "
                + _joined(list(self.unresolved_refs))
            )
        if self.header_secret_refs:
            parts.append(
                "remote server headers use a secret:// reference, which is resolved "
                "only for a stdio server's env: "
                + _joined(list(self.header_secret_refs))
                + (
                    f" (+{self.header_secret_refs_omitted} not listed)"
                    if self.header_secret_refs_omitted
                    else ""
                )
            )
        if self.env_placeholder_refs and include_reasons:
            parts.append(
                "stdio server env references a variable that is not set, so the server "
                "starts with the literal ${NAME} text: "
                + _joined(list(self.env_placeholder_refs))
                + (
                    f" (+{self.env_placeholder_refs_omitted} not listed)"
                    if self.env_placeholder_refs_omitted
                    else ""
                )
            )
        if self.no_tools:
            parts.append(
                "started but gave no tools (a tool name may clash with another server's): "
                + _joined(list(self.no_tools))
                + (f" (+{self.no_tools_omitted} not listed)" if self.no_tools_omitted else "")
            )
        return "; ".join(parts)

    def mark_restart_to_load(self, names: Any) -> tuple[str, ...]:
        """Record servers a config write changed that this running session will not load.

        Returns the names newly recorded, so a caller tells a chat about each server
        once; the caller publishes the report either way. The list is bounded at
        ``_STATUS_CAP`` like every other, and each name past the bound is added to
        ``left_out`` on every call that brings it, not recorded or returned.
        :meth:`begin_session` clears both: a new session loads them.
        """
        before = set(self._reload_pending)
        kept, more = keep((*self._reload_pending, *_clean(names)), _STATUS_CAP)
        if more:
            self._cut["reload_pending"] = self._cut.get("reload_pending", 0) + more
        self._reload_pending = kept
        return tuple(n for n in kept if n not in before)

    def restart_to_load(self) -> list[str]:
        """The servers a new session would load that this one will not.

        A failed server whose reason reads as a missing or rejected credential
        (:meth:`_credential_restart`), then each server a config write added or
        changed after this session started (:meth:`mark_restart_to_load`).
        """
        restart = self._credential_restart()
        return restart + [n for n in self._reload_pending if n not in restart]

    def _credential_restart(self) -> list[str]:
        """Failed servers whose reason reads as a missing or rejected credential.

        Such a server can work once a credential exists, but an engine
        initializes a failed server again only when Crew can ask it to (see
        :mod:`kiro_crew.acp.mcp_reattempt`), and even there only a few times. A
        new session always initializes it again, so these are the names the
        user is told to start a new session for, instead of a failure that
        reads as permanent. A server the session still re-attempts is left out
        until its budget is spent. Names only: the reason is the server's own
        output.
        """
        return [
            name
            for name in self._failed
            if name not in self._reattempting
            and is_recoverable_auth_failure(self._failures.get(name))
        ]

    def payload(self) -> dict[str, Any] | None:
        """The serialized report, or ``None`` when no session has begun.

        Three states, and collapsing any two of them is how the false all-clear gets back in:

        * No session yet → ``None``. Absence of knowledge; the consumer keeps showing config.
        * A session began and nothing has been reported → a dict of EMPTY buckets. This
          is the honest "no report from this session yet", and it is NOT the same as the
          first case: on the kiro-cli path the wire roster is empty by design (servers come
          via ``--agent``), so a session with no frames yet would otherwise be
          indistinguishable from no session at all and fall back to host-configured green dots.
        * Something was reported → populated buckets.
        """
        if self.empty and not self._started:
            return None
        out: dict[str, Any] = {
            "configured": list(self.configured),
            "unresolved_refs": list(self.unresolved_refs),
            "no_tools": list(self.no_tools),
            "no_tools_omitted": self.no_tools_omitted,
            "pruned_omitted": self.pruned_omitted,
            "ready": list(self._ready),
            "failed": list(self._failed),
            "awaiting_auth": list(self._awaiting_auth),
            # Advisory: what Crew's own probe saw, never a bucket (record_sign_in_asked).
            "sign_in_suspected": list(self._sign_in_suspected),
            "states": {state: list(names) for state, names in self.not_ready().items()},
            "states_omitted": self.left_out,
            "failures": dict(self._failures),
            "restart_to_load": self.restart_to_load(),
            # The ``restart_to_load`` names a config write put there, so a reader
            # does not describe them as a missing credential.
            "reload_pending": list(self._reload_pending),
            # A payload key only, never a ``not_ready`` state: the readers of
            # ``states`` do not know it (``withheld``).
            "withheld": self.withheld(),
            "withheld_omitted": self.withheld_omitted,
        }
        # Only when the host said so: what a failed server waits for, by name
        # (``mcp_report_bound.BLOCKED_*``), and the IdP's display name.
        if self._blocked:
            out["blocked"] = dict(self._blocked)
            # Which of them always need a client secret: a client-credentials server.
            cc = [n for n in self._client_credentials if n in self._blocked]
            if cc:
                out["client_credentials"] = cc
        if self._identity_provider:
            out["identity_provider"] = self._identity_provider
        return out

    def panel_payload(self, payload: dict[str, Any] | None) -> dict[str, Any] | None:
        """*payload* as the chat's MCP panel reads it: a copy with the row text and
        ``failure_details`` of each named start failure. Every other reader keeps the
        hint :meth:`payload` gives, so *payload* itself is never changed. *payload*
        itself when no failure is named."""
        if payload is None or not self.start_failure_reason:
            return payload
        out = {**payload, "failures": dict(payload.get("failures") or {})}
        self.start_failure_reason.shape(out)
        return out if "failure_details" in out else payload
