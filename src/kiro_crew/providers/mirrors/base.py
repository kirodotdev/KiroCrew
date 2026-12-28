"""The agent-config mirror contract: one declared projection per backend.

One agent spec (``~/.kiro/agents/<name>.json``) is the single source of truth for
every backend Kiro Crew drives, and no two backends read it the same way. kiro-cli
is handed ``--agent`` and reads the file itself; KAS takes client agents over the
wire as ``_meta.kiro.customAgents``; claude-agent-acp takes MCP servers as a
``session/new`` parameter and other settings from a file it loads on its own.

Projecting the spec onto those shapes is a thing every backend author has to do,
and until this module nothing said so. The cost was paid twice: KAS shipped with
its ``mcpServers`` block omitted, leaving a session holding
``tools: ["@kirocrew-core", ...]`` with nothing defining ``kirocrew-core`` — refs
naming nothing and every Crew tool silently absent — and claude-agent-acp arrived
later with the identical defect, diagnosed a second time by a second
investigation that did not know the first had happened.

What this module adds is not translation logic (that stays with each backend, in
its own file beside this one) but a **declaration that a reviewer can read and a
test can assert**: for every concern the spec carries, each backend states which
of four things happens to it. ``no-channel`` and ``withheld`` are the two the
previous code could not tell apart, and conflating them is the documented cause
of the ``hooks`` regression — see ``UNSUPPORTED_SPEC_KEYS`` in
:mod:`kiro_crew.acp.kas_agents`, whose comment states the rule this vocabulary
generalises: *no slot on the wire is not no such capability in the backend*.

Design: ``docs/request-for-change/rfc-agent-config-mirror.md``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping


class Concern(Enum):
    """A thing the agent spec expresses that a backend may or may not receive.

    Closed on purpose. A mirror must rule on every member, so adding one here
    obliges every backend to answer it — which is the mechanism that stops a new
    setting being silently delivered to one backend and dropped by the rest.
    """

    MCP_SERVERS = "mcpServers"
    TOOL_ALLOWLIST = "tools"
    DENIED_TOOLS = "disabledTools"
    AUTO_APPROVE = "autoApprove"
    MODEL = "model"
    MODEL_ALLOWLIST = "availableModels"
    PERMISSION_MODE = "permissions.defaultMode"
    PROMPT = "prompt"
    RESOURCES = "resources"
    HOOKS = "hooks"
    TOOLS_SETTINGS = "toolsSettings"


class Disposition(Enum):
    """What happens to one concern on one backend."""

    #: Reaches the backend in the spec's own shape.
    DELIVERED = "delivered"
    #: Reaches it under another name or in another vocabulary.
    TRANSLATED = "translated"
    #: The backend HAS this capability; this transport cannot carry it. A backlog
    #: item with a known destination, NOT a decision — ``channel`` names where it
    #: would have to go.
    NO_CHANNEL = "no-channel"
    #: Deliberately not sent. A decision, with its reason.
    WITHHELD = "withheld"


#: The ``RESOURCES`` reason for a mirror whose harness is handed no spec file. The
#: doc's class for it is ``no-reader`` (``docs/agent-spec-fields.md``), so the
#: reason opens with that name. ``skill://`` still arrives because Crew injects
#: the mapped skill directory on every backend (``context._skills_injection_plan``);
#: ``file://`` steering is not loaded from this field, because Crew's steering load
#: is gated to the ``provider=claude_code`` seam; the same file can still arrive
#: as folder steering or a crew member's essentials. A custom agent's new session is told when its
#: spec lists any (``dashboard/chat_turn/turn_spec_hooks.py``).
RESOURCES_NO_READER = (
    "no-reader: the harness is handed no spec file, so it loads neither scheme. "
    "skill:// still arrives as the skill directory Crew injects on every backend; "
    "file:// steering is not loaded from this field, since Crew's steering load "
    "serves only the default agent, on claude, codex, opencode and pi "
    "(ACP_BACKENDS_CREW_LOADS_SPEC_STEERING; folder steering and crew member "
    "context are separate routes); a custom agent's new session gets a notice "
    "naming those entries"
)


#: The ``TOOLS_SETTINGS`` channel on a mirror that does not carry the field. KAS is
#: the one backend Crew applies ``toolsSettings`` on, through ``permissions`` rules
#: and the gate tiers that read the spec's shell and write allowlists
#: (``acp/kas_agents.py``); the same tiers run on every backend's permission
#: requests, and of the mirrored sessions only claude's and opencode's are handed its
#: allowlists (``ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS``). The field's
#: ``subagent.availableAgents`` is the exception, read by Crew's spawn gate on every
#: backend (``subagent_parts/agent_policy.py``).
TOOLS_SETTINGS_GATE_CHANNEL = (
    "the spec-shell-allowlist and spec-write-allowlist tiers of Crew's own gate "
    "(hooks.py), fed this session's allowlists on its own permission requests as "
    "the KAS session handle feeds them"
)


@dataclass(frozen=True)
class Ruling:
    """A backend's answer for one concern.

    ``reason`` is required for every disposition, including ``delivered`` — the
    channel is the interesting part even when nothing is lost, and a mirror whose
    rulings are unexplained is the state this module exists to replace.
    """

    disposition: Disposition
    reason: str
    #: Required for ``NO_CHANNEL``: the delivery path that would carry it. Empty
    #: for every other disposition.
    channel: str = ""

    def __post_init__(self) -> None:
        if not self.reason.strip():
            raise ValueError("a Ruling needs a reason")
        if self.disposition is Disposition.NO_CHANNEL and not self.channel.strip():
            raise ValueError(
                "a no-channel Ruling must name the channel that would carry it — "
                "an unaddressed gap is what this vocabulary exists to prevent"
            )
        if self.disposition is not Disposition.NO_CHANNEL and self.channel:
            raise ValueError("channel is only meaningful for a no-channel Ruling")


@dataclass(frozen=True)
class SessionProjection:
    """What one ``session/new`` needs from the agent spec, wire and non-wire apart.

    ``params`` is the wire face -- exactly :meth:`AgentConfigMirror.session_params`.
    ``denied_tools`` is a CLIENT OBLIGATION the same parse produced and the wire
    must not carry: the ``(server, tool)`` pairs, server spelled as the backend
    registers it, whose calls the client refuses when the backend asks permission
    for them. Kept beside the params rather than inside them because the params
    dict is sent to the adapter verbatim, and a Crew-private key on it is one
    strict-schema release away from failing the whole request. Empty for a backend
    that honours the spec's per-tool restrictions itself or through config Crew
    writes; the codex mirror is the one that fills it.
    """

    params: dict[str, Any]
    denied_tools: frozenset[tuple[str, str]] = frozenset()
    disabled_servers: frozenset[str] = frozenset()
    """Servers this session switches off WHOLE (``disabled: true``).

    Carried for the same caller ``restricted_servers`` is carried for, and it is the
    STRONGER of the two: a per-tool narrowing may be honoured by a harness that
    refuses the call, while a whole-server disable has no per-call form at all, so no
    backend can refuse a call to a server it was handed. The spec-described half of
    the array honours it through the ``tools`` allowlist; an element a caller appends
    itself is outside that rule and reads this instead.
    """
    restricted_servers: frozenset[str] = frozenset()
    """Server names this parse did not mount because their spec narrows them PER TOOL.

    The RESTRICTION half of :func:`~kiro_crew.providers.mirrors.identity.withheld_servers`
    and not the identity half, because the two are un-withheld by different things: an
    identity-bound name is withheld from the SPEC-described element and is meant to be
    re-added as an element Crew authors, while a restricted name must not come back at
    all on a transport where withholding is the only way the restriction is honoured.

    A third client obligation, and the one a caller that appends an element of its OWN
    has to read: the member-dispatch entry carries a server name, and re-adding a name
    from this set on a backend whose ``registry.PerToolDeny`` is ``WHOLE_SERVER`` makes a
    tool the user switched off callable again, with no second channel to refuse it (see
    ``AcpClient._append_member_dispatch_server``). Empty is the honest answer for a mirror
    that keeps a narrowed server MOUNTED because its transport honours the restriction
    another way -- claude re-expresses it as ``permissions.deny`` rules.
    """
    unhonoured_servers: frozenset[str] = frozenset()
    """Narrowed servers withheld because THIS session cannot honour their restriction.

    On a backend that does carry a per-tool deny, a narrowed server normally stays
    mounted. This names the ones that still were not: the per-tool rule for one of
    their switched-off tools could not be put in force on this session. Nothing may
    re-add one of these names, whatever the backend's ``PerToolDeny`` says, because
    the second channel that would make re-adding safe is exactly what failed here.
    Empty on a mirror that has no such case.
    """
    hidden_tools: frozenset[tuple[str, str]] = frozenset()
    """``(server, tool)`` pairs kept out of the harness's tool list by Crew's relay.

    A client obligation for a backend whose array has no per-tool field and whose
    harness takes no such rule from Crew: the server stays mounted, and the client starts
    it through :mod:`kiro_crew.acp.mcp_tool_relay`, which leaves the tool out of every
    listing and answers a call that names it anyway. Server names are spelled as the
    array spells them; a tool may be a ``*``/``?`` pattern. Empty for a backend that
    honours the restriction another way.
    """
    harness_deny_rules: tuple[str, ...] = ()
    """Tool ids the HARNESS must be told to deny, in its own spelling.

    A client obligation for a backend whose per-tool deny is a rule in harness
    config Crew writes at spawn rather than a file of its own (opencode's
    ``OPENCODE_CONFIG_CONTENT``). Carried beside the params, not inside them, for
    the reason ``denied_tools`` is. Empty everywhere else.
    """
    agent_spec: dict[str, Any] | None = None
    """The exact parsed spec this projection consumed; absent when withheld."""

    derived_spec_snapshot: Any = None
    """The ``agent.DerivedSpecSnapshot`` the ``mcpServers`` array was built from.

    A second client obligation the wire must not carry: for a derived agent the
    array in ``params`` IS the spec the host consumes, so the client re-verifies this
    snapshot once the host has taken it (the ``session/new`` / ``session/load``
    response) and ends the session on a change. ``None`` for an agent that mirrors
    nothing, and for a mirror that built no array.
    """
    zero_tools: bool = False
    """Whether the spec declares ``"tools": []`` -- a third client obligation the
    wire must not carry, alongside ``denied_tools``. The MCP array and the
    allowlist already answer "which servers mount"; this answers a broader
    question the array has no opinion on: whether the agent's own native tools
    (the harness's built-in Bash/Read/Write, not an MCP server) should be
    callable at all. See ``AcpClient._spec_zero_tools`` for the refusal.
    """
    withheld_servers: tuple[tuple[str, str], ...] = ()
    """``(server, reason code)`` for each server of the spec this array leaves out.

    The array's own withholds (``SessionMcpProjection.withheld``) plus the mirror's,
    recorded on the session's MCP report after each ``begin_session``
    (``McpSessionReport.record_withheld``), so a Bot is told why its worker lacks a
    server. Empty when the mirror withholds nothing it can name.
    """
    builtin_tools: tuple[str, ...] | None = None
    """The harness built-ins this session keeps, ``None`` for all of them.

    A client obligation the array cannot carry: claude takes it as the session's
    ``tools`` option. Set for a crewmate worker whose worker spec (base plus
    crewmate file) excludes a native tool (``claude_worker_tools.claude_worker_builtin_tools``),
    and for a named agent whose spec Crew does not write and whose ``tools`` list
    leaves out a built-in (``claude_worker_tools.claude_agent_builtin_tools``).
    """


class AgentConfigMirror(ABC):
    """Projects the agent spec onto ONE backend's native configuration.

    Two faces, because the channel genuinely differs by transport rather than by
    vendor: params contributed to ``session/new`` / ``session/load``, and files
    the harness loads by itself. A backend may use either, both, or neither —
    claude-agent-acp is the existence proof that both is ordinary.

    Both faces default to a no-op, so a backend that needs only one implements
    only one. What a backend may NOT skip is :meth:`rulings`: the default is
    abstract precisely so a new backend cannot inherit silence.
    """

    #: The ``acp_backend`` id this mirror serves. Must be in ``ACP_BACKENDS_KNOWN``.
    backend: str = ""

    @abstractmethod
    def rulings(self) -> Mapping[Concern, Ruling]:
        """This backend's answer for every :class:`Concern`.

        Abstract, and checked for completeness by the parity test, so an
        unaddressed concern fails a build rather than shipping a session that is
        quietly missing something.
        """

    def session_params(self, agent: str | None, **kwargs: Any) -> dict[str, Any]:
        """Wire face: params to merge into ``session/new`` / ``session/load``.

        **Tools may only be delivered where Crew still governs their use.** A
        backend that gates tool calls natively (kiro-cli) satisfies that by
        construction. One that gates them through a file Crew may or may not own
        does NOT: delivering a tool whose calls cannot reach Crew's gate hands the
        session a capability nothing can withhold. Callers therefore pass
        ``permission_surface_owned``, and a mirror in the second class MUST fail
        closed on it rather than deliver anyway. Only Claude is in that class
        today; every other mirror may ignore the flag.

        Callers also pass ``work_dir``, the session's project checkout. A mirror
        cannot discover it, and a backend whose agent specs can live in the project
        needs it to resolve the same spec set the native harness would — resolving
        a narrower set silently drops whatever restrictions the missed spec carried.

        **The SHARED call site must stay a synchronous in-memory read** — it is
        shared with kiro-cli, and adapter work there would put a new scheduling
        and failure point on every backend's construction path, kiro-cli included
        (harness-parity H13). This method itself is allowed to block: Claude's
        implementation reads the agent spec. The obligation is therefore on the
        WIRING, not on the method — resolve it off the loop on this backend's own
        spawn path, cache the result, and serve the shared call site from that
        cache. ``AcpClient._resolve_session_mcp_servers`` /
        ``_session_mcp_servers`` are that pair.
        """
        return {}

    def session_projection(self, agent: str | None, **kwargs: Any) -> SessionProjection:
        """Structured face: the wire params PLUS what the client must enforce itself.

        The client calls THIS, not :meth:`session_params`, so it stays
        backend-agnostic at the seam: every mirror answers with one shape, and a
        mirror with nothing off-wire to say answers with the wire params alone,
        which is what this default does. A mirror that derives a client obligation
        from the same spec parse (codex's per-tool deny set) overrides it and keeps
        :meth:`session_params` as ``self.session_projection(...).params`` so the two
        faces cannot drift.

        ``stub_elements`` may arrive in ``kwargs``: the shared MCP gateway's broker
        stubs for this session, which the client holds because it owns the overlay.
        A MIRRORED backend receives its stubs only through here -- the client's
        shared append (``AcpClient._pooled_mcp_servers``) is inert for every
        mirrored backend, precisely so an unnarrowed append cannot re-add what a
        projection withheld -- so a mirror places them itself, under its own
        withhold rules. This default ignores them, and that is the fail-CLOSED
        direction: a new mirror that does not decide stub placement ships a
        backend the gateway cannot pool onto, which is visible and harmless,
        rather than one that mounts stubs no allowlist filtered.
        Same blocking allowance and the same wiring obligation as
        :meth:`session_params`.
        """
        return SessionProjection(params=self.session_params(agent, **kwargs))

    def write_files(self, agent: str | None, **kwargs: Any) -> None:
        """File face: write the native config files this backend loads itself.

        **Create-or-decline.** Crew creates a file or leaves the path entirely
        alone; it never reads, merges into, rewrites or deletes a file it did not
        author. This is not a style rule — it is what removes the whole class of
        defects that a merge-into-the-user's-file mirror carries (following a
        symlink on a path a checked-out repository controls, deleting a file the
        user created, doing blocking filesystem work on a teardown path). A mirror
        that needs to preserve a user's file wants a Crew-owned directory, not a
        merge.

        Blocking. Callers run it off the event loop.
        """
        return None
