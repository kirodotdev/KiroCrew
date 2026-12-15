"""Which backend projects the agent spec how — as a typed declaration, per backend.

The point of a registry rather than a lookup that returns ``None`` on a miss is
that **absence has to be a statement**. A backend with no entry here fails the
parity test; a backend that genuinely needs no projection says so, in a record a
test can read.

A free-text reason was not enough to carry that distinction. "Declared not to
need one" and "nobody got round to it" were both spelled as a paragraph of prose
under one name, so a selectable backend could sit there with an explanation of
why its projection had not been written and every check stayed green. That is the
structural reason the same missing-tools defect shipped on four harnesses in a
row. :class:`McpProjection` replaces the paragraph with a KIND, and the kinds
that are not finished states carry the fields that make them addressable — what
would have to exist, and where the work is tracked.

The declaration lives here rather than in :mod:`kiro_crew.agent_sdk.backends`,
which owns the capability sets, for one mechanical reason: that module is a leaf
that imports neither ``kiro_crew.acp`` nor ``kiro_crew.providers``, and
``config.loader`` reaches it from inside ``KiroCrewConfig.load()``. A table
naming this folder's mirror classes would put that cycle back. The projection
vocabulary (:class:`~kiro_crew.providers.mirrors.base.Concern`,
:class:`~kiro_crew.providers.mirrors.base.Disposition`) already lives in this
folder, so the declaration that selects between them belongs beside it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from kiro_crew.acp_backends import (
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_MISTRAL_VIBE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
    ACP_BACKEND_STRANDS,
)
from kiro_crew.providers.mirrors.antigravity import AntigravityMirror
from kiro_crew.providers.mirrors.base import AgentConfigMirror
from kiro_crew.providers.mirrors.claude_code import ClaudeCodeMirror
from kiro_crew.providers.mirrors.codex import CodexMirror
from kiro_crew.providers.mirrors.copilot import CopilotMirror
from kiro_crew.providers.mirrors.deepseek import DeepSeekMirror
from kiro_crew.providers.mirrors.goose import GooseMirror
from kiro_crew.providers.mirrors.guarantee_spec import CLAIM_ROW_LIMITS
from kiro_crew.providers.mirrors.mimocode import MimoCodeMirror
from kiro_crew.providers.mirrors.opencode import OpenCodeMirror
from kiro_crew.providers.mirrors.strands import StrandsMirror


class ProjectionKind(str, Enum):
    """How one backend's MCP surface is reached from the agent spec.

    Closed, and an enum rather than a bare ``Literal`` for the same reason
    :class:`~kiro_crew.providers.mirrors.base.Disposition` is one: the members are
    read by name at call sites and by value in the doc tables, and a misspelled
    string in a declaration must fail at import rather than resolve to a kind
    nothing handles.
    """

    #: The backend reads ``~/.kiro/agents/<name>.json`` itself. There is nothing
    #: to project, so the spec's servers reach the session by construction.
    NATIVE = "native"
    #: A mirror in this folder projects it. Must have a class in :data:`MIRRORS`.
    MIRROR = "mirror"
    #: Crew projects it, from a module outside this folder. A real projection with
    #: a real channel, named by ``projection`` so a reader can go and read it.
    EXTERNAL = "external"
    #: No transport this backend advertises can carry Crew's servers. The only
    #: kind under which a session legitimately holds none of Crew's tools, and the
    #: only one that has to name what would have to exist for that to change.
    NO_CHANNEL = "no-channel"
    #: The shared MCP broker reaches this backend on a transport it advertises, and
    #: no spec projection is written for it. So the session holds Crew's POOLED
    #: tools -- the stubs ``_pooled_mcp_servers`` appends for a backend outside
    #: :data:`MIRRORS` -- and not the servers its own agent spec declares.
    #:
    #: Distinct from ``no-channel`` because the difference is observable in a
    #: session: there the array carries nothing Crew put in it, here it carries the
    #: broker. And distinct from ``mirror`` because the spec's own servers and its
    #: per-tool deny set do not travel. Not a finished state, so it names its
    #: ``tracking`` like the two kinds above.
    BROKER_ONLY = "broker-only"


class PerToolDeny(str, Enum):
    """How far a backend can honour the spec's per-TOOL MCP restriction.

    ``mcpServers.<name>.disabledTools`` is a RESTRICTION a user writes, and the
    dashboard's ordinary tool-off action writes it. How much of it survives the trip
    to a backend is a property of the transport, and the three members below are the
    three states that exist -- each one observable in what the projection returns,
    which is what lets a test hold the declaration to the behaviour rather than to
    its own prose.

    This is a DECLARATION, not a requirement. Per-tool MCP deny is not something
    every provider can offer, and this folder's thesis is that an honest "this
    transport cannot carry it" beats a projection that quietly drops it. What a
    reader needs is to know WHICH of the three they are getting before a session
    runs.

    Three members rather than the one flag its shipped reader branches on
    (``doctor_checks.mcp`` acts on ``WHOLE_SERVER`` alone), and the reason is the
    drift test rather than a future renderer: the three states are told apart by two
    INDEPENDENT observations -- whether a narrowed server stays mounted, and whether
    the projection hands the client a deny set -- so the test catches claude
    silently ceasing to write its deny rules and codex silently ceasing to hand over
    its pairs. A boolean cannot express either: both would read false and stay
    false while the behaviour changed underneath. A reader that renders all three
    (the per-provider ability card) is a consumer this serves, not the reason it has
    three members.

    Each member also declares its COST: whether switching ONE tool off there can
    withhold a whole server (:attr:`costs_whole_server`). The cost is the second
    item of the member's definition, so a reach cannot be declared without one --
    the class refuses to build -- and a reach added here carries its own ruling
    rather than waiting on a table in ``agent_sdk`` to learn it.
    """

    #: Whether a tool-off under this reach can cost a whole server rather than the
    #: one tool it names. Set by ``__new__`` from the member's own definition.
    costs_whole_server: bool

    def __new__(cls, value: str, costs_whole_server: bool) -> "PerToolDeny":
        member = str.__new__(cls, value)
        member._value_ = value
        member.costs_whole_server = costs_whole_server
        return member

    #: The restriction reaches the harness as a per-tool rule in config Crew writes --
    #: a settings file for claude, the inline OPENCODE_CONFIG_CONTENT block for
    #: opencode -- so the narrowed server stays MOUNTED and the harness itself
    #: refuses the tool. The one reach that costs exactly the tool it names.
    SETTINGS_FILE = ("settings-file", False)
    #: No per-tool slot on the wire, but the backend asks permission per MCP call
    #: with an identity Crew can match, so Crew refuses the call itself. The narrowed
    #: server may stay mounted where that channel is complete. Costly all the same:
    #: it stays per tool on Crew's OWN servers and withholds any other server whole,
    #: so a reader with a third-party server meets the whole-server accident.
    PER_CALL = ("per-call", True)
    #: No channel at all -- neither a rule the harness reads nor a per-call identity
    #: Crew can match. The only faithful action is WITHHOLDING the whole server, so
    #: the restriction costs availability rather than being silently dropped.
    WHOLE_SERVER = ("whole-server", True)


@dataclass(frozen=True)
class McpProjection:
    """One backend's declared answer to "how do Crew's MCP servers get here?".

    ``reason`` is required for every kind. The two kinds that are not finished
    states additionally have to be ADDRESSABLE, and the constructor enforces it
    rather than a reviewer: a ``no-channel`` names the ``channel`` that would have
    to exist and the ``tracking`` that carries the decision, and an ``external``
    names the ``projection`` module a reader goes to. That is the whole difference
    between this record and the prose it replaces — a paragraph can explain a gap
    without ever giving it an address, and a gap with no address is
    indistinguishable from a decision.
    """

    kind: ProjectionKind
    reason: str
    #: ``no-channel`` only: the delivery path that would carry Crew's servers.
    channel: str = ""
    #: ``no-channel`` and ``external`` only: issue URL or repo-relative doc anchor.
    tracking: str = ""
    #: ``external`` only: the dotted module path holding the projection.
    projection: str = ""
    #: ``mirror`` only: how far this backend honours a per-TOOL MCP restriction.
    #: Required there and refused elsewhere, because a mirror is what performs the
    #: projection and so is the only kind that can answer -- a ``native`` backend
    #: reads the spec itself, and an ``external`` projection's answer belongs with
    #: its own module when that moves into this folder (RFC section 5).
    per_tool_deny: PerToolDeny | None = None

    def __post_init__(self) -> None:
        if not self.reason.strip():
            raise ValueError("an McpProjection needs a reason")
        if self.kind is ProjectionKind.BROKER_ONLY and not self.tracking.strip():
            raise ValueError(
                "a broker-only projection must name its tracking issue or doc anchor "
                "for the spec projection it still lacks"
            )
        if self.kind is ProjectionKind.NO_CHANNEL:
            if not self.channel.strip():
                raise ValueError(
                    "a no-channel projection must name the channel that would carry "
                    "Crew's servers — an unaddressed gap reads as a decision"
                )
            if not self.tracking.strip():
                raise ValueError(
                    "a no-channel projection must name its tracking issue or doc "
                    "anchor — 'not written yet' is not a kind"
                )
        elif self.channel:
            raise ValueError("channel is only meaningful for a no-channel projection")
        if self.kind is ProjectionKind.EXTERNAL:
            if not self.projection.strip():
                raise ValueError("an external projection must name the module that holds it")
            if not self.tracking.strip():
                raise ValueError(
                    "an external projection must name the tracking issue or doc "
                    "anchor for folding it into providers/mirrors/"
                )
        elif self.projection:
            raise ValueError("projection is only meaningful for an external projection")
        if self.kind in (ProjectionKind.NATIVE, ProjectionKind.MIRROR) and self.tracking:
            raise ValueError("tracking is only meaningful for a kind that is not a finished state")
        if self.kind is ProjectionKind.MIRROR and self.per_tool_deny is None:
            raise ValueError(
                "a mirror must declare how far it honours a per-tool MCP restriction "
                "(per_tool_deny) — leaving it unsaid puts a reader back to inferring "
                "it from source, which is the state this record replaced"
            )
        if self.kind is not ProjectionKind.MIRROR and self.per_tool_deny is not None:
            raise ValueError("per_tool_deny is only meaningful for a mirror projection")


#: Backends whose spec projection lives in this folder.
MIRRORS: dict[str, type[AgentConfigMirror]] = {
    ACP_BACKEND_ANTIGRAVITY: AntigravityMirror,
    ACP_BACKEND_CLAUDE: ClaudeCodeMirror,
    ACP_BACKEND_CODEX: CodexMirror,
    ACP_BACKEND_OPENCODE: OpenCodeMirror,
    ACP_BACKEND_GOOSE: GooseMirror,
    ACP_BACKEND_DEEPSEEK: DeepSeekMirror,
    ACP_BACKEND_COPILOT: CopilotMirror,
    ACP_BACKEND_STRANDS: StrandsMirror,
    ACP_BACKEND_MIMOCODE: MimoCodeMirror,
}

#: Every backend this build can spell, and how its MCP surface is reached.
#:
#: Read as a claim to be checked, not as a backlog. The parity test holds every
#: selectable backend to exactly one entry here, so a new harness cannot reach the
#: dashboard switch without one of these four answers being written down.
PROJECTIONS: dict[str, McpProjection] = {
    ACP_BACKEND_ANTIGRAVITY: McpProjection(
        kind=ProjectionKind.MIRROR,
        reason="antigravity.py -- the session/new mcpServers array, with a stdio server "
        "observed reaching Antigravity 1.4.4 and being asked server/discover and "
        "tools/list. A completed authenticated tool call was not available on the "
        "recording host, so no narrower per-call deny claim is made",
        per_tool_deny=PerToolDeny.WHOLE_SERVER,
    ),
    ACP_BACKEND_KIRO: McpProjection(
        kind=ProjectionKind.NATIVE,
        reason=(
            "kiro-cli is handed --agent and reads ~/.kiro/agents/<name>.json itself, so "
            "the spec needs no projection at all. Its only native-config write is the "
            "<work_dir>/.kiro/settings/cli.json overlay (providers/acp.py "
            "_write_cli_overlay / _write_tool_search_overlay) carrying model, effort and "
            "tool-search settings — a small overlay rather than a projection, which is "
            "why folding it into this folder is a separate decision and not assumed here"
        ),
    ),
    ACP_BACKEND_CLAUDE: McpProjection(
        kind=ProjectionKind.MIRROR,
        reason="claude_code.py — both faces: the session/new mcpServers array and "
        "<work_dir>/.claude/settings.local.json",
        # The narrowed server stays MOUNTED: session_mcp_deny_rules re-expresses
        # disabledTools as permissions.deny rules in the settings file the adapter
        # reads, so the restriction survives as a per-tool rule.
        per_tool_deny=PerToolDeny.SETTINGS_FILE,
    ),
    ACP_BACKEND_CODEX: McpProjection(
        kind=ProjectionKind.MIRROR,
        reason="codex.py — the wire face alone. Crew writes no codex file, so the "
        "session/new array is this backend's whole MCP channel",
        # No wire slot and no file of Crew's, but codex asks session/request_permission
        # per MCP call carrying rawInput.server/tool, so the CLIENT refuses a
        # switched-off tool (AcpClient._deny_spec_disabled_tool). Complete for Crew's
        # control plane, which is why that stays mounted; a third-party server is
        # withheld instead, since its readOnlyHint tools are approved inside codex
        # without ever asking.
        per_tool_deny=PerToolDeny.PER_CALL,
    ),
    ACP_BACKEND_KAS: McpProjection(
        kind=ProjectionKind.EXTERNAL,
        reason=(
            "KAS has the most complete projection of any backend — prompt inlined from "
            "file://, tools always explicit, mcpServers minus broker stubs, permissions "
            "derived from allowedTools through KAS's own capability vocabulary — and it "
            "travels as _meta.kiro.customAgents on session/new rather than as an "
            "mcpServers array. A real projection down a real channel, so this is not a "
            "gap: what is outstanding is only WHERE the code sits, and the RFC schedules "
            "that as a pure relocation of its own so a live harness's projection is not "
            "moved and changed in one diff"
        ),
        projection="kiro_crew.acp.kas_agents",
        tracking="docs/request-for-change/rfc-agent-config-mirror.md#5-migration",
    ),
    ACP_BACKEND_OPENCODE: McpProjection(
        kind=ProjectionKind.MIRROR,
        reason="opencode.py -- the wire face alone, and the entry that shows why a "
        "no-channel claim has to be measured rather than inferred. opencode's "
        "initialize advertises mcpCapabilities of http and sse and no stdio, and "
        "that is not evidence of a missing channel: ACP's McpCapabilities schema "
        "has exactly two boolean fields, http and sse, and no stdio field at all, "
        "so a conforming agent cannot advertise stdio and that answer is what FULL "
        "support looks like. Driven against opencode 1.18.30, the element "
        "acp.session_mcp.acp_server_element already emits is accepted, the child "
        "is spawned, its tools are listed and the element's env reaches it. Crew "
        "declares no opencode MCP server there: OPENCODE_CONFIG_CONTENT (which Crew "
        "seeds for the permission routing and, on a conductor's or a Bot's own chat "
        "and a sub-agent, with a switch-off of the servers opencode's own config "
        "mounts) MERGES rather "
        "than replaces, and declaring one "
        "server in both that block and the array double-mounts it, so the array is "
        "this backend's whole MCP channel",
        # SETTINGS-FILE, where the "file" is the inline config block Crew already seeds
        # for the permission routing (OPENCODE_CONFIG_CONTENT). Each switched-off tool
        # becomes a `deny` rule under the harness's own tool id, placed after the seed's
        # `"*": "ask"`; measured on opencode 1.18.30, that hides the one tool while its
        # siblings stay listed and still ask. The routing read-back then evaluates the
        # resolved rules the way the harness does (last match wins), and a server whose
        # rule a lower config source outranked is withheld whole
        # (providers/mirrors/opencode.py::opencode_projection).
        per_tool_deny=PerToolDeny.SETTINGS_FILE,
    ),
    ACP_BACKEND_MISTRAL_VIBE: McpProjection(
        kind=ProjectionKind.BROKER_ONLY,
        reason=(
            "vibe-acp consumes the ``session/new`` ``mcpServers`` array itself "
            "(``vibe.acp.agent`` hands it to the session as "
            "``SessionOptions.mcp_servers``), so the array IS the channel and "
            "carries Crew's pooled broker stubs -- captured live on mistral-vibe "
            "3.0.3: a stdio element in the array was spawned and asked "
            "``initialize``, ``notifications/initialized`` and ``tools/list`` "
            "(``test/fixtures/acp_frames/mistral-vibe/routing-live.jsonl``). What does not "
            "travel is the agent spec's own server list or its per-tool deny set: "
            "no mirror translates them for this harness, so a dashboard tool-off "
            "withholds the whole server stub rather than one tool of it"
        ),
        tracking="docs/system-specs/modules/providers.md#mcp-server-registration",
    ),
    ACP_BACKEND_PI: McpProjection(
        kind=ProjectionKind.BROKER_ONLY,
        reason=(
            "pi-acp accepts the session/new mcpServers array, stores it on its session "
            "state, and never hands it to the pi process, so the array is not the "
            "channel. Crew's own gate extension is: the launch writes the session's "
            "composition -- the member mounts, the pooled broker stubs "
            "_pooled_mcp_servers appends for a backend outside MIRRORS, and, for a "
            "crewmate DM session or a crewmate's worker session, the servers the "
            "agent spec declares (_broker_only_spec_mounts), of which any other "
            "session takes only Crew's control plane -- to an "
            "owner-only handoff file bound to the session nonce and sealed with a key only "
            "that spawn's environment carries "
            "(acp.harness.pi.pi_mcp_handoff_payload), and the extension registers each "
            "entry with pi's built-in MCP support (pi.registerMcpServer; the release "
            "that carries it is PI_MIN_VERSION). Captured end to end rather than inferred: "
            "test/fixtures/acp_frames/pi/mcp-stdio-mount-live.jsonl shows the server "
            "asked initialize/tools/list/tools/call, the call gated by "
            "session/request_permission first, and the result reaching the turn. So a pi "
            "crewmate session holds Crew's pooled tools and the spec's own servers, "
            "reachably, held to the spec's tools allowlist. What it does not hold is a "
            "server with a switched-off tool: pi has no per-call deny channel, so such a "
            "server is withheld whole rather than narrowed. Any other server the handoff "
            "carries, an ordinary session's pooled stubs included, has each switched-off "
            "tool set hidden in its toolExposure, which pi registers but neither declares "
            "nor lets a call reach, or is left out whole when pi cannot spell the entry "
            "(pi_mcp_handoff_payload). A same-named server in pi's "
            "own mcp.json outranks an extension's registration; the extension refuses "
            "that name's tools"
        ),
        tracking="docs/request-for-change/rfc-agent-config-mirror.md#5-migration",
    ),
    ACP_BACKEND_GOOSE: McpProjection(
        kind=ProjectionKind.MIRROR,
        reason="goose.py -- the second single-binary spec harness to carry a session "
        "array, and the entry that shows what a MEASURED channel claim costs versus an "
        "inferred one. Its initialize advertises mcpCapabilities of http and sse with no "
        "stdio flag, the same shape opencode advertises, and it "
        "is the same non-evidence: ACP's McpCapabilities schema has exactly two boolean "
        "fields and no stdio field, so a conforming agent cannot advertise stdio. Rather "
        "than infer either way this was driven end to end against goose 1.62.0: the "
        "element acp.session_mcp.acp_server_element already emits is accepted, and the "
        "named stdio child is asked initialize, notifications/initialized, tools/list AND "
        "tools/call by goose itself, with the tool's own result arriving on "
        "tool_call_update -- so the transport is mounted, the tools are enumerated and the "
        "tool is REACHABLE, which is the claim pi's entry above cannot make. Crew writes "
        "no goose MCP config: the only other thing it supplies is GOOSE_MODE in the "
        "child's environment, carrying the permission mode and nothing else. One hazard "
        "rides along and it is the inverse of opencode's whole-session strictness: an "
        "element whose command cannot start is DROPPED rather than failing session/new, so "
        "an unstartable pooled broker stub costs no session and leaves a healthy-looking "
        "one carrying none of Crew's tools. Crew answers the commonest cause, a command "
        "that does not exist, before the request: acp.mcp_startable leaves the element "
        "out and the session's MCP report names it as failed "
        "(ACP_BACKENDS_PRUNE_UNSTARTABLE_MCP)",
        # WHOLE-SERVER, and it stays that way until two things hold. goose puts the pair
        # on the wire as _meta.goose.toolCall.{extensionName,toolName}, and asks for
        # every MCP call under GOOSE_MODE=approve, so a per-call refusal is reachable.
        # It is not SAFE yet: (a) the refusal must trust only that _meta pair and refuse
        # when it is absent, never the model-authored rawInput; and (b) goose's own
        # permission.yaml can pre-approve a tool so it never asks, and the agent's shell
        # can write that file mid-session, so the sandbox must deny writes to goose's
        # config directory. Until both land, a narrowed server is withheld whole, Crew's
        # own control plane included (providers/mirrors/goose.py::goose_projection).
        per_tool_deny=PerToolDeny.WHOLE_SERVER,
    ),
    ACP_BACKEND_DEEPSEEK: McpProjection(
        kind=ProjectionKind.MIRROR,
        reason="deepseek.py -- the session/new mcpServers array, on the stdio element "
        "shape measured end to end in test/fixtures/acp_frames/deepseek/"
        "mcp-stdio-mount-live.jsonl (mounted, then initialize, tools/list and tools/call "
        "asked by dsh itself). Until this mirror the backend was BROKER_ONLY: it held "
        "Crew's pooled stubs but not the servers its own agent spec declares. One hazard "
        "rides along, in mcp-stdio-rollback-live.jsonl: an element whose command cannot "
        "start fails the WHOLE session rather than being dropped. Crew answers the "
        "commonest cause, a command that does not exist, before the request: "
        "acp.mcp_startable leaves the element out and the session's MCP report names it "
        "as failed (ACP_BACKENDS_PRUNE_UNSTARTABLE_MCP)",
        # No per-call deny path is verified for this harness, so a narrowed server is
        # withheld whole, the direction that cannot leave a switched-off tool reachable.
        per_tool_deny=PerToolDeny.WHOLE_SERVER,
    ),
    ACP_BACKEND_COPILOT: McpProjection(
        kind=ProjectionKind.MIRROR,
        reason="copilot.py -- the session/new mcpServers array, whose stdio half is "
        "mounted from the launch instead: Copilot CLI 1.0.100 drops a stdio element sent "
        "on session/new and serves one named in --additional-mcp-config, so the spawn "
        "writes that half to an owner-only launch file (acp/harness/copilot.py). Measured "
        "end to end in test/fixtures/acp_frames/copilot/mcp-stdio-mount-live.jsonl "
        "(initialize, tools/list and tools/call asked by the harness itself, the call "
        "gated by session/request_permission first)",
        # No per-call deny path is verified for this harness, so a narrowed server is
        # withheld whole, the direction that cannot leave a switched-off tool reachable.
        per_tool_deny=PerToolDeny.WHOLE_SERVER,
    ),
    ACP_BACKEND_STRANDS: McpProjection(
        kind=ProjectionKind.MIRROR,
        reason="strands.py -- the session's projected mcpServers array, mounted from the "
        "launch instead of the wire: the Strands CLI refuses a non-empty session/new array "
        "in its Python-project mode and mounts the servers its --mcp-config file names, so "
        "the spawn writes the whole array to an owner-only launch file "
        "(acp/harness/strands.py) with the CLI's own MCP discovery off. Measured end to end "
        "in test/fixtures/acp_frames/strands/mcp-stdio-mount-live.jsonl (the call gated by "
        "session/request_permission first)",
        # No per-call deny path is verified for this harness, so a narrowed server is
        # withheld whole, the direction that cannot leave a switched-off tool reachable.
        per_tool_deny=PerToolDeny.WHOLE_SERVER,
    ),
    ACP_BACKEND_MIMOCODE: McpProjection(
        kind=ProjectionKind.MIRROR,
        reason="mimocode.py -- MiMo Code's own projection, measured on 0.1.15: the element "
        "acp.session_mcp.acp_server_element emits was mounted, its server was asked "
        "initialize, tools/list and tools/call, and the call came back under the "
        "fused <server>_<tool> title after a permission request. Crew writes no "
        "MiMo Code MCP config; MIMOCODE_CONFIG_CONTENT carries the permission routing "
        "alone, so the array is this backend's whole MCP channel",
        # SETTINGS-FILE on opencode's terms, the "file" being the inline block Crew
        # seeds for the routing (MIMOCODE_CONFIG_CONTENT): a deny rule under the fused
        # tool id, after the seed's "*": "ask", hid that tool from the model while its
        # sibling stayed listed and still asked.
        per_tool_deny=PerToolDeny.SETTINGS_FILE,
    ),
}


class HarnessGuarantee(str, Enum):
    """A property an app run may require of the harness it starts on.

    Closed, like :class:`ProjectionKind`: a name an app sends that is not a member
    is refused, never resolved to a near match. Design:
    ``docs/request-for-change/rfc-app-run-tool-enforcement.md``.
    """

    #: FROZEN MEANING. The model is offered only tools in the harness's own
    #: projection of the spec's `tools` list, and nothing outside Kiro Crew's
    #: control (a user settings file, a plugin, a Powers pack) can add one.
    #: A change to this meaning is a new member, never an edit to this one.
    TOOLS_ALLOWLIST = "tools_allowlist"


#: The KAS route through Kiro Crew's own engine bundle, and through kiro-cli's
#: relay (``acp.kas_route.KasRoute.bundle``). Separate keys, because the two run
#: different engine builds and only the bundle's version is known before spawn.
ROUTE_BUNDLE = "bundle"
ROUTE_RELAY = "relay"
#: A harness Crew spawns one way only (Claude Code's adapter): the route
#: ``required_harness.route_for`` reads off KAS.
ROUTE_DEFAULT = ""


@dataclass(frozen=True)
class GuaranteeClaim:
    """One harness route's declaration that it holds a :class:`HarnessGuarantee`.

    A claim is evidence, not prose: it names the committed live captures it rests
    on and the lowest engine version they passed on. ``test/test_harness_guarantees.py``
    replays the captures and holds ``min_version`` to their headers, so a claim
    cannot outlive its evidence.
    """

    guarantee: HarnessGuarantee
    #: Lowest engine version a live capture passed on, as ``parse_kiro_cli_version``
    #: reads it.
    min_version: tuple[int, int, int]
    #: Committed captures under ``test/fixtures/acp_frames/``, repo-relative to it.
    fixtures: tuple[str, ...]
    #: Exclusive ceiling, or ``None`` for none: a newer engine is trusted until it is
    #: re-captured. Set where the owner, not Crew, moves the engine's version.
    max_version: tuple[int, int, int] | None = None
    #: Spec shapes this harness does not bound, by ``guarantee_spec.CLAIM_ROW_LIMITS``
    #: id: a spec showing one leaves this harness out of the run's candidates.
    refuses_rows: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.fixtures:
            raise ValueError("a GuaranteeClaim must name the live captures it rests on")
        if self.max_version is not None and self.max_version <= self.min_version:
            raise ValueError("a GuaranteeClaim's ceiling must be above its floor")
        known = {rule_id for rule_id, _ in CLAIM_ROW_LIMITS}
        unknown = [r for r in self.refuses_rows if r not in known]
        if unknown:
            raise ValueError(f"refuses_rows names no CLAIM_ROW_LIMITS id: {unknown}")


#: Keyed by (harness id, route). Empty is the default: a route nobody has captured
#: holds nothing. The KAS bundle route and Claude Code are claimed. The KAS relay,
#: kiro-cli, Pi and every other harness have no entry, each for the reason in the
#: RFC's claims table. The order is the pick order when the owner's harness does
#: not qualify.
#:
#: The PR that bumps ``acp.kas_pin.KAS_PIN_VERSION`` must re-run
#: ``scripts/capture_tools_allowlist.py`` and update these fixtures: a test fails
#: when a pin in ``KAS_PIN_MANIFESTS`` has no capture at or below it. The PR that
#: moves ``CLAUDE_ACP_TESTED_RANGE`` must re-run
#: ``scripts/capture_tools_allowlist_claude.py`` on the new adapter: a test holds the
#: Claude claim's floor and ceiling to that range and the tested version to a capture.
#:
#: Only BOUNDED captures whose spec passes every ``spec_not_bounded`` rule back a
#: claim. The others (wildcard, sub-agent, a chat key under the ``kas_subagents``
#: preview, a Claude warm-pool child's envelope, a one-tool row on Claude Code) are
#: why those rules, the sent-entry checks, the pool's ``bypass_required_run`` arm
#: and the Claude claim's ``refuses_rows`` refuse.
HARNESS_GUARANTEES: dict[tuple[str, str], tuple[GuaranteeClaim, ...]] = {
    (ACP_BACKEND_KAS, ROUTE_BUNDLE): (
        GuaranteeClaim(
            guarantee=HarnessGuarantee.TOOLS_ALLOWLIST,
            min_version=(0, 66, 173),
            fixtures=(
                "kas/tools-allowlist-default-live.jsonl",
                "kas/tools-allowlist-mcp-json-files-live.jsonl",
                "kas/tools-allowlist-kas-subagents-run-live.jsonl",
            ),
        ),
    ),
    # The claude-agent-acp adapter's version. A required run runs the Claude Code
    # build the adapter ships, never the owner's ``claude``, so this version fixes the
    # engine's too (``acp.harness.claude.required_run_claude_code``). The owner
    # installs the adapter, so the claim stops at the tested range's ceiling.
    (ACP_BACKEND_CLAUDE, ROUTE_DEFAULT): (
        GuaranteeClaim(
            guarantee=HarnessGuarantee.TOOLS_ALLOWLIST,
            min_version=(0, 113, 0),
            max_version=(0, 114, 0),
            fixtures=(
                "claude/tools-allowlist-default-live.jsonl",
                "claude/tools-allowlist-user-files-live.jsonl",
                "claude/tools-allowlist-tool-search-reach-live.jsonl",
                "claude/tools-allowlist-builtins-row-live.jsonl",
            ),
            # Claude Code mounts the whole server for an ``@server/<tool>`` row.
            refuses_rows=("mcp_tool_row",),
        ),
    ),
}


def guarantee_claim(backend: str, route: str, guarantee: HarnessGuarantee) -> GuaranteeClaim | None:
    """The claim (*backend*, *route*) makes for *guarantee*, or ``None`` when it makes none."""
    for claim in HARNESS_GUARANTEES.get((backend, route), ()):
        if claim.guarantee is guarantee:
            return claim
    return None


def pick_required_backend(candidates: frozenset[str] | set[str], preferred: str) -> str | None:
    """The harness a required run starts on, from *candidates* that already qualify.

    *preferred* is ``agent.acp_backend`` after a Kiro CLI pick is moved onto KAS;
    it wins when it is a candidate. Otherwise the first candidate in
    :data:`HARNESS_GUARANTEES` order, the claim registry. ``None`` when there is
    no candidate, which the caller refuses as ``no_enforcing_harness``. Pure: the
    caller filters by governance, probe, claim and version first.
    """
    if preferred in candidates:
        return preferred
    for backend, _route in HARNESS_GUARANTEES:
        if backend in candidates:
            return backend
    return None


def projection_for(backend: str) -> McpProjection:
    """*backend*'s declared MCP projection.

    Raises for a backend with no entry: an undeclared backend is the failure this
    module exists to catch, so it is loud rather than silently projection-less.
    """
    declared = PROJECTIONS.get(backend)
    if declared is None:
        raise KeyError(
            f"backend {backend!r} has no agent-config mirror and no PROJECTIONS entry — "
            "add one of the two; see providers/mirrors/README.md"
        )
    return declared


def has_mirror(backend: str) -> bool:
    """Does *backend*'s projection live in THIS folder?

    The one bit of provenance a caller cannot recover from a projected array
    alone: "no mirror registered" and "a mirror that dropped this server" are
    different problems with different remedies, and so is "a projection that
    lives elsewhere". False rather than raising for an unknown backend, because
    the callers are diagnostics.
    """
    return backend in MIRRORS


def mirror_for(backend: str) -> AgentConfigMirror | None:
    """The mirror for *backend*, or ``None`` when its projection is not in this folder.

    Raises for a backend that is in neither table: see :func:`projection_for`.
    ``None`` covers all three of the other kinds, and a caller that needs to tell
    them apart asks :func:`projection_for` — which is the whole reason the kind is
    typed rather than inferred from this returning ``None``.
    """
    cls = MIRRORS.get(backend)
    if cls is not None:
        return cls()
    projection_for(backend)
    return None
