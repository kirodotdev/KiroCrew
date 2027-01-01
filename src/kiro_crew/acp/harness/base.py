"""The backend-neutral harness contract both ACP drivers talk to.

A :class:`HarnessAdapter` is the answer to "what does this host do differently".
Each implementation answers every question in one file, so onboarding a host is
writing that file. The runtime reads answers rather than testing identities.

Its spawn half, :class:`LaunchAdapter`, is the part BOTH drivers share: the shared
runtime asks a :class:`HarnessAdapter` for its plan, and ``AcpClient`` asks a
:class:`ProcessAdapter` -- a host it starts one process per session for -- through
``process_adapter_for``. Either way the plan goes to the one launch tail in
:mod:`kiro_crew.acp.launch`.

That matters because the questions are unrelated to each other and scattered
across the runtime's 3700 lines. An answer per host per question, all in one
place, is what makes the set enumerable: a host is complete when its file has no
abstract member left, and the base class supplies no defaults precisely so that
"complete" and "correct on every seam" are the same condition.

Three rules keep the layer honest.

**It re-declares no membership.** Every capability question resolves through the
``ACP_BACKENDS_*`` frozensets in :mod:`kiro_crew.agent_sdk.backends`, which stay
the single owner of who-can-do-what. A harness that hardcoded its own answer
would be a second copy to drift.

**It holds no runtime.** Everything a harness reads arrives as an argument --
:class:`SpawnContext` for the spawn, explicit keywords for the per-session
projection. Nothing here can reach back into the runtime's state, so a harness
cannot grow a hidden coupling that the next backend then has to reproduce.

**It decides, it does not act.** The runtime keeps ownership of the socket, the
process and the session table; the harness only says what to put in them.
"""

from __future__ import annotations

import abc
import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Protocol, Sequence

from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mcp_server_policy import note_session_servers

logger = logging.getLogger(__name__)

__all__ = [
    "HarnessAdapter",
    "HarnessReadBack",
    "LaunchAdapter",
    "NotificationAliases",
    "ProcessAdapter",
    "ProcessSession",
    "ReclaimPolicy",
    "SessionExtras",
    "SpawnContext",
    "SpawnPlan",
    "TeardownPolicy",
    "UnroutablePermissionRelay",
]


# ── Seam 1: spawn ──


@dataclass(frozen=True)
class SpawnContext:
    """Everything a harness may read while building its spawn argv.

    Passed in rather than reached for, so the argv a harness produces is a
    function of its arguments and can be asserted without a runtime.
    """

    agent: str
    """The Kiro Crew agent this process runs. Empty when the host has no notion."""

    work_dir: str | Path | None
    """The cwd the spawn resolves relative paths against.

    Carried as the caller holds it. The pre-spawn gates accept either shape,
    and coercing here would silently change what they are handed."""

    model: str | None
    """A model to pin at process start, when the host accepts one on the CLI."""

    environ: Mapping[str, str]
    """One snapshot of the environment. Shared by the binary search and the
    "not found (searched ...)" message, so the message can never name a
    directory the search did not walk."""

    home: Path
    """One snapshot of the home directory, for the same reason."""

    member_context: bool = field(default=False, kw_only=True)
    """Capture native member context sources for session delivery deduplication."""

    harness_pin: str = field(default="", kw_only=True)
    """The session's own Bot pin as stored (``agents.<name>.acp_backend``), ``""`` for none."""

    sandbox_mode: str = "auto"
    """The sandbox tier this spawn will use, as configured.

    Load-bearing for a host whose privileged tools this core ENFORCES, and inert
    for every other. Two tiers hand back an UNWRAPPED child and drop
    :attr:`SpawnPlan.extra_hidden_dirs` on the floor -- the ``off`` tier, and a
    host with no sandbox backend where unsandboxed exec is opted in. An enforced
    host that spawned there would run a third-party binary with the operator's
    credential homes readable and nothing compensating for it, so it must REFUSE
    instead, and it cannot tell without knowing the tier.

    Hand it to ``acp_tool_gate.enforce_sandbox_floor(backend, mode)`` rather than
    reasoning about tiers here. That call IS the refusal: it returns for a harness
    this core does not enforce, it asks whether the mask will be APPLIED instead of
    which tier was named -- the distinction a no-backend host with the opt-in set
    gets wrong -- and it raises with an operator-facing remedy otherwise. It is
    also what ``AcpClient``'s own spawn preflight calls, so the two drivers refuse
    on the same grounds instead of each carrying a copy of them.
    """

    session: ProcessSession | None = field(default=None, kw_only=True)
    """The per-process session this launch serves, or ``None`` on the shared runtime.

    Only a :class:`ProcessAdapter` reads it. It is how such a host takes the session's
    own steps at the point its launch needs them (the MCP array warm, a settings
    seed) and records there the facts the session's turn-time code reads back (a
    gate nonce, a resolved adapter version)."""

    extra_env: Mapping[str, str] = field(default_factory=dict, kw_only=True)
    """The shared runtime's own ``extra_env``, which its child is launched with on
    top of the gateway's environment and ``agent.env``. Read by a host that boots a
    probe child before the real one (the DeepSeek Harness gate read-back), so the
    probe composes what the child will."""

    agent_env: Mapping[str, str] | None = field(default=None, kw_only=True)
    """The ``agent.env`` snapshot the shared runtime launches with, or ``None`` when
    it reads ``agent.env`` at launch. Read for the same probe."""

    codex_external_sandbox: bool | None = field(default=None, kw_only=True)
    """``agent.codex_external_sandbox`` as a shared chat placement keyed on it, or
    ``None`` when the launch reads the setting. Only the codex harness reads it."""


@dataclass
class HarnessReadBack:
    """What a host's read-back of its own resolved config found, for one spawn.

    A :class:`ProcessAdapter` owns one, and the session reads it through
    :meth:`ProcessSession._harness_read_back` for as long as it keeps that adapter.
    Every default is "nothing known", which is also the answer for a session that
    keeps no adapter.
    """

    denies_in_force: frozenset[str] | None = None
    """Crew's deny rules the read-back found in force, handed to every later
    projection so it withholds a server whose rule is not. ``None`` until this spawn
    has seeded any."""

    denies_unenforced: frozenset[str] = frozenset()
    """The seeded deny rules the read-back found outranked by another rule."""

    native_mounts: frozenset[str] = frozenset()
    """Servers the host mounts from its own config."""

    config_mcp_servers: tuple[str, ...] = ()
    """MCP server names in the host's own config that it rewrites, so a fused tool
    title from one of them splits back exactly."""

    disabled_servers: frozenset[str] = frozenset()
    """Servers switched off in Crew, recorded by the projection, which the read-back
    refuses when the host mounts one itself."""

    config_model: str = ""
    """The ``model`` the host's own resolved config names, or ``""`` when it names
    none. The start-time model check reads it to tell a model the operator chose
    from one the host fell back to."""

    hosted_credential: bool = False
    """Whether the host's own sign-in for its hosted models is present, read by
    presence only (a file that exists, a variable that is set), never by opening it.
    Only MiMo Code's read-back sets it: its signed-in and signed-out hosts advertise
    the same models."""


class ProcessSession(Protocol):
    """What a :class:`ProcessAdapter` may read, write and ask of the session it launches.

    ``AcpClient`` is the production implementation; a test hands in a plain object
    carrying these members. The attributes are the session's own state, named as the
    session names them, because the session's turn-time code reads them after the
    launch: the gate tripwires read the nonces. A harness whose session carries more
    declares a protocol of its own over this one (``harness.claude.ClaudeProcessSession``). A config read-back is the adapter's own
    (:class:`HarnessReadBack`), reached through :meth:`_harness_read_back`.
    """

    _spawn_work_dir: str
    memory_mode: str
    _extra_env: dict[str, str]
    _session_key: str | None
    _model: str
    model_pin_scoped_out: str
    _agent_version_read: bool
    _session_harness_deny_rules: tuple[str, ...]
    _session_mcp_unhonoured: frozenset[str]
    _mimocode_governed_stop: tuple[str, str] | None
    _session_mcp_cache: list[dict[str, Any]] | None
    _pi_gate_nonce: str
    _pi_mcp_handoff: tuple[str, bytes]
    _pi_mcp_server_names: tuple[str, ...]
    _pi_mcp_refused: tuple[tuple[str, str], ...]
    _pi_switched_off_tools: frozenset[tuple[str, str]]
    _pi_steer_channel: Any
    _unasked_shell_tripwire: bool
    _copilot_mcp_config_path: str
    _launch_mcp_servers: list[Any] | None
    _mcp_launch_left_out: tuple[Any, ...]
    _mcp_relaunch_pending: bool

    @property
    def work_scratch_dir(self) -> Path | None:
        """The child scratch window allocated by the shared launch tail."""

    def _agent_env_for_spawn(self) -> dict[str, str]:
        """``agent.env`` for the spawn in progress, read at most once per spawn: a
        tool-gate read-back and the launch tail see the same values."""

    def _scrub_observed(self, value: object) -> object:
        """*value*, a string the harness reported back, with credentials and exfil URLs
        redacted, before a refusal quotes it or a log line records it."""

    async def _prepare_session_mcp(self) -> None:
        """Warm the session's ``mcpServers`` array off the loop."""

    def _resolve_session_mcp_servers(self) -> list[dict[str, Any]]:
        """Translate the agent spec into this session's ``mcpServers`` array (blocking)."""

    def _session_mcp_servers(self) -> list[dict[str, Any]]:
        """The warmed array, in memory: empty for a harness outside the array set."""

    def _harness_read_back(self) -> HarnessReadBack:
        """The kept adapter's :class:`HarnessReadBack`, or an empty one when none is kept.

        The session keeps its adapter before :meth:`ProcessAdapter.resolve_spawn`
        runs, so what the launch records here is what the session reads after it."""

    def _mimocode_session_mcp_servers(self) -> list[dict[str, Any]]:
        """The MiMo Code session's ``mcpServers`` entries."""

    def _copilot_session_mcp_servers(self) -> list[dict[str, Any]]:
        """The Copilot CLI session's ``mcpServers`` entries."""

    def _antigravity_session_mcp_servers(self) -> list[dict[str, Any]]:
        """The Antigravity session's ``mcpServers`` entries."""

    def _pi_session_mcp_servers(self) -> list[dict[str, Any]]:
        """The pi session's ``mcpServers`` entries."""

    def _pooled_mcp_servers(self) -> list[dict[str, Any]]:
        """The pooled broker stubs the session/new array appends (blocking)."""

    async def _discard_copilot_mcp_config(self) -> None:
        """Remove this session's Copilot CLI launch MCP config, if one was written."""

    def _install_idle_reader(self) -> None:
        """Have the session read stdout between turns (idempotent)."""


def wrap_as_is(
    wrap: Callable[..., Awaitable[tuple[list[str], str | None]]], argv: list[str], **options: Any
) -> Awaitable[tuple[list[str], str | None]]:
    """``SpawnPlan.wrap_child`` of every host but one with a wrap of its own."""
    return wrap(argv, **options)


@dataclass(frozen=True)
class SpawnPlan:
    """The argv to spawn, plus what the spawn decided about itself."""

    argv: list[str]

    spawn_label: str = field(default="", kw_only=True)
    """The name the spawn is logged under, and the label the Windows resume reports."""

    stderr_label: str = field(default="", kw_only=True)
    """The name the child's stderr lines are forwarded under."""

    rss_depth: int | None = field(default=None, kw_only=True)
    """Resolved RSS generations below the pid Crew launches.

    ``None`` measures the whole descendant subtree. A bounded value is already
    relative to the launched pid, including any resident sandbox launcher, so the
    shared spawn path only copies it and performs no host-specific probe.
    """

    native_context_documents: tuple[tuple[str, str], ...] = field(default=(), kw_only=True)
    """Admitted sources owned by this exact native launch configuration."""

    engine_bundle: bool = field(default=False, kw_only=True)
    """This spawn runs Crew's own installed KAS engine bundle, with no kiro-cli.

    Set only by the KAS harness's bundle route. A gate that asks whether a LIVE
    session's next turn needs kiro-cli reads this from the process that is
    running, not from the configuration, which may have changed since the spawn.
    """

    machine_auth: Any = field(default=None, kw_only=True)
    """The KAS machine-mode settings this spawn runs under (``agent_sdk/kas_machine.py``).

    ``None`` for Crew's own sign-in, the only value off the ``crew_client`` preview.
    The runtime keeps it, so a live session's turn gate judges the token file the
    running process reads, not the current configuration.
    """

    sandbox_mode: str | None = field(default=None, kw_only=True)
    """The tier this plan's process is wrapped at, when the harness sets one.

    ``None``, the default, is the session's own ``sandbox_mode``. KAS never sets it:
    its engine runs at the session's tier, ``"off"`` included.
    """

    kiro_cli_internal_sandbox: bool = field(default=False, kw_only=True)
    """kiro-cli's internal sandbox confines this spawn.

    Stated by the harness that built the argv: the argv runs kiro-cli's ACP relay
    AND that sandbox confines it on this host. KAS runs no kiro-cli, so its plans
    leave it False. A relay Crew still wraps
    leaves it False, so no delegated-only guard refuses a workspace Crew's own layer
    would have sealed. It moves the sandbox only for
    a harness in ``ACP_BACKENDS_RELAY_INTERNAL_SANDBOX``
    (``spawn_delegates_to_internal_sandbox``); any other harness is unaffected.
    """

    engine_is_child: bool = field(default=False, kw_only=True)
    """The launched process relays to an engine that runs the tools.

    Stated by the harness that built the argv (KAS's kiro-cli relay): the engine
    is the launched process's sole direct child and spawns the tool processes, so
    a shell tool's parent is that engine, one level below the harness. The
    stalled-shell cleanup pins that hop by identity. The bundle route launches
    the engine itself and leaves it False.
    """

    host_auth: bool = False
    """Crew answers this process's credential callbacks.

    Decided per spawn (a dashboard sign-in or sign-out takes effect on the next
    process) and carried here rather than written onto the runtime, so the
    reader loop answers a callback only on a process started expecting it to.
    """

    extra_hidden_dirs: tuple[str, ...] = ()
    """Credential homes the sandbox must deny this process.

    Empty for a host whose privileged tools already ask by construction. For a
    host this core's tool gate ENFORCES, this mask IS the compensating control:
    ACP cannot make such a host ask about a passive read, so the only thing
    standing between a third-party binary and the operator's credentials is the
    OS boundary. A harness that resolves an empty mask for an enforced host has
    not simplified anything -- it has removed the control.

    Carried on the plan rather than resolved by the runtime because resolving it
    is the same blocking filesystem work as the argv search, and one thread hop
    should pay for both.
    """

    extra_expose_files: tuple[str, ...] = ()
    """Individual files handed back read-only from inside a hidden directory.

    The other half of the mask: a host may legitimately need one file under a
    denied home. Every entry must sit inside a directory :attr:`extra_hidden_dirs`
    hides, or it re-exposes something nothing denied.
    """

    private_state_env: str | None = None
    """Environment variable this host needs pointed at a per-process directory.

    ``None`` for a host whose state tolerates concurrent processes. Otherwise the
    runtime sets the named variable to a scratch allocation of its own, apart from
    the process's ``TMPDIR`` directory (which can be the session tree's shared work
    directory), handed to no other process and reclaimed once this one is dead.
    A value already in the child's environment is left as set.
    """

    private_state_seed: Callable[[Mapping[str, str], Path], None] | None = None
    """Optional preparation of the private directory before the child exists.

    Runs on the spawn worker with the merged environment. An explicit private
    state location skips preparation, preserving the operator's override.
    """

    private_state_build: Callable[[dict[str, str], Path | None], None] | None = None
    """Builds the private state and points the child's environment at it, itself.

    Runs in place of :attr:`private_state_seed`, with the merged environment and the
    allocation :attr:`private_state_env` asked for (``None`` when none could be made).
    For a host whose own location for that variable is an input to build from, not a
    place its child may run on: it overrides a value already set, and raises
    ``AcpRuntimeError`` to refuse the spawn. ``None`` for every other host.
    """

    child_env: Mapping[str, str] = field(default_factory=dict)
    """Variables this spawn decided its child must carry, set on the child's
    environment just before :meth:`HarnessAdapter.apply_spawn_env` runs.

    For a value the spawn itself minted, which a harness keeps no state to hand on
    (the DeepSeek Harness gate nonce its read-back was booted with, and the
    permission mode it pinned). Empty for every other host.
    """

    wrap_child: Callable[..., Awaitable[tuple[list[str], str | None]]] = field(default=wrap_as_is)
    """How this spawn's argv reaches the sandbox wrap: ``wrap_child(wrap, argv, **options)``.

    The default calls the wrap with what it was given, and every host but the ones
    below keeps it. A harness the Windows harness mask covers hands over
    ``launch.wrap_harness_session`` bound to its backend, which starts the child
    through that mask's launcher on native Windows.
    """


# ── Seam 3: session/new and session/load extras ──


@dataclass(frozen=True)
class SessionExtras:
    """Per-session payload a host needs beyond ``cwd`` and ``mcpServers``.

    ``custom_agents`` is the wire-registered agent definition list for a host
    with no ``--agent`` spawn flag; ``None`` means the host took its agent at
    spawn time and must not be handed one again.
    """

    custom_agents: list[dict[str, Any]] | None = None

    derived_spec_snapshot: Any = None
    """The ``agent.DerivedSpecSnapshot`` the payload above was built from.

    Carried out of the projection because THIS payload is where a wire-registered
    host consumes the spec: ``session/new`` hands the definition over and a later
    ``session/set_mode`` only ACTIVATES what is already registered, re-reading
    nothing. So the check that proves the consumed spec did not change has to
    compare against this snapshot -- one snapshot per consumed load. A fresh read
    at activation would validate the file instead of the payload, and pass while
    the registered definition still carried grants a revocation had removed.

    Typed loosely so this module stays free of :mod:`kiro_crew.agent`, whose
    import chain reaches the config loader. ``None`` when the host mirrors
    nothing, or takes its agent at spawn time.
    """

    vault_identity: str = ""
    """The Crew vault identity fingerprint read as this payload was built.

    For a host that takes its credential from Crew's own vault per call (KAS):
    the account the session's request goes out under, which the KAS catalog
    recorder keeps with the response's ``model`` select
    (``agent_sdk/kas_model_catalog.py``). ``""`` for every other host, which
    records nothing; read here so no other host's session start gains a step.
    """

    managed_entries: Mapping[str, Any] | None = None
    """The managed invocation per Crew-managed server the payload declares.

    For a host whose payload carries agent-declared managed servers that the
    runtime hoists and tokens (KAS): resolved in the same off-loop step as the
    payload, because resolving the ``kirocrew`` launcher is filesystem and
    ``PATH`` I/O that must not run on the event loop. Handed to
    ``kas_agents.hoist_servers_for_session``. ``None`` on every other host.
    """

    app_launches: Mapping[str, Mapping[str, Any]] | None = None
    """The shipped launch per builtin app server that gets a session identity.

    Resolved off the loop with the payload by
    ``kas_app_identity.resolve_app_identity_launches`` and handed to the same
    hoist, which tokens those servers as it tokens the managed ones. ``None`` on
    every other host.
    """

    hoist_user_servers: bool = False
    """Whether the hoist moves the agent's own stdio servers to the session-level array.

    Set by the runtime (``runtime_session_setup._kas_custom_agents``) for a host
    that registers its agents on the wire, when the engine the harness spawned is
    known to read a session-level server's ``_meta.kiro.timeout``
    (``kas_engine_features.engine_reads_session_mcp_timeout``) and the session has
    no remote workspace, whose ``"*"`` grant becomes the array's servers. Handed to
    ``kas_agents.hoist_servers_for_session``. ``False`` on every other host.
    """

    hoist_registry_pointers: bool = False
    """Whether the hoist moves Crew's own registry-marked servers to that array too.

    Set beside ``hoist_user_servers`` from ``kas_registry_loopback.harness_marks_pointers``:
    true only while this gateway serves the loopback site. ``False`` on every other host.
    """

    withheld_servers: tuple[tuple[str, str], ...] = ()
    """``(server, reason code)`` for each server of the agent's spec this start withholds.

    Decided by the projection before ``session/new`` (``kas_spec_projection.withheld_servers``),
    and recorded on the session's MCP report right after each ``begin_session``
    that uses this payload (``McpSessionReport.record_withheld``). Empty on every
    other host.
    """

    withdrawn_stub_names: frozenset[str] = frozenset()
    """Session-level stubs the caller selected that this payload does not mount.

    For a KAS crewmate worker: the names in ``worker_stub_names`` whose server the
    projected worker spec drops or mutes. That spec is read after the stubs were
    selected, so a mute saved in between shows here, and the caller removes those
    stubs from the session-level array. Empty on every other host.
    """

    shipped_helper_parent: str = ""
    """The agent this projection mounted Kiro Crew's shipped helper for, or ``""``.

    Host memory only: set from the call that built and appended the helper
    (``kas_engine_subagents.with_engine_subagents``), never read from an agent
    entry or file and never sent to the engine. ``""`` on every other host.
    """

    mcp_prereg_clients: Mapping[str, Any] = field(default_factory=dict, repr=False)
    """Each confidential client's secret by server name, for the request
    ``kas_client_secret.deliver_prereg_clients`` sends after the session starts.

    KAS only, and only from an engine that announced ``mcpOAuthClientSecret``:
    the projection sent those servers' ``oauth`` blocks without the secret. Kept
    out of ``repr`` so a logged payload never carries a value. Empty on every
    other host.
    """

    withheld_credentials_notice: str = ""
    """The session-start notice naming MCP servers that start without part of
    their declared ``env`` or ``headers``, by server and key name, never a value.

    For a host whose payload carries the agent's servers over the ACP wire, where
    Crew withholds credential-bearing fields
    (``kas_agents.withheld_credentials_notice``). ``""`` on every other host and
    when nothing was withheld. On KAS it also carries the line for a ``file://``
    prompt the session runs without (``kas_prompt.prompt_unread_notice``).
    """

    shell_refused_notice: str = ""
    """The part of that notice saying the agent's own file refuses every shell
    command (``kas_shell_refused``), for a sub-agent run, which carries no other
    part. ``""`` on every other host and when no such rule was found."""

    notice_names_refusal: bool = False
    """Whether a line of ``withheld_credentials_notice`` says a tool, or a setting a
    tool server needs, was refused or withheld from the agent. The dashboard keeps
    that row out of a turn's folded steps; a row that only informs folds."""


# ── Seam 5: notification aliases ──


@dataclass(frozen=True)
class NotificationAliases:
    """Which inbound method names a host uses for the same three events.

    Hosts that fork the ACP vocabulary send their own spelling alongside (or
    instead of) the standard one. The runtime's demux accepts the union, so an
    alias a harness forgets is a frame silently counted as ``other`` and dropped.
    """

    session_update: tuple[str, ...] = ()
    """Every method name that carries a session update."""

    subagent_list_update: str = ""
    """The method announcing the child-session roster. Empty when the host has
    no subagents to announce."""

    mcp_init: tuple[str, ...] = ()
    """Methods that arrive while a session is initializing and must be staged
    until the session exists, rather than dropped as ownerless."""

    mcp_readiness: bool = False
    """Opt into the session-scoped status/catalog barrier. Hosts without these
    snapshots keep their existing best-effort initialization drain."""


# ── Seam 6: teardown ──


@dataclass(frozen=True)
class TeardownPolicy:
    """How a session ends on this host.

    A dataclass rather than a bare string because ending a session is not the same
    act on every host and the difference is not expressible as a verb. kiro-cli
    EVICTS: the record stays on disk and a later resume finds it. KAS DELETES: the
    record is gone, so every local transcript-retention choice is a no-op there and
    a resume degrades to "conversation gone". A caller that offers to keep a
    transcript is offering something one of those hosts cannot honour, and this is
    the type that gives that fact somewhere to live once a caller needs to ask.
    """

    method: str
    """The JSON-RPC method that ends one session."""

    notification: bool
    """Whether that method is a NOTIFICATION rather than a request.

    A verb the host answers and a verb it does not are not interchangeable, and the
    difference is invisible in the method name -- which is why it is declared here
    rather than inferred. Sending a notification as a request costs the caller the
    whole teardown budget waiting for a reply that the host is correct never to send,
    and it logs that wait as a control-plane timeout, so a routine eviction reads as
    an unhealthy process.

    No default, deliberately. A harness that inherited "request" would inherit the
    stall silently, and this layer exists so a per-host fact is stated once by the
    host that knows it.
    """

    local_only: bool = False
    """Unregister without the destructive verb unless privacy requires deletion."""

    delete_disposable_record: Callable[[str, Mapping[str, str] | None], bool] | None = None
    """Crew's own delete of a disposable session's record, for a host whose verb keeps it.

    ``None`` means the verb, or the kiro-cli transcript sweep the shared runtime
    already runs, answers for the record. codex evicts and keeps the rollout under
    ``CODEX_HOME``, so its harness names the rollout delete here. The shared
    runtime calls it for an incognito or temporary session, and for Crew's own
    background one-liner (``crew_background``), with the session id and the
    runtime's ``extra_env``, which can move the store the child wrote.
    Returns whether the cleanup completed.
    """


# ── Unroutable permission answer ──


class UnroutablePermissionRelay(Protocol):
    """The runtime's audited fail-closed answer for an unroutable permission request."""

    async def _answer_unroutable_permission(
        self, msg: Any, session_id: str, *, reason: str
    ) -> None: ...


# ── Seam 9: reclaim ──


@dataclass(frozen=True)
class ReclaimPolicy:
    """When a warm process is recycled.

    The two numbers are already per-instance on the runtime, so a host with a
    different memory profile needs no branch -- only different values. The process
    scope belongs to :class:`SpawnPlan`, where the harness can resolve it against
    the exact spawn configuration before this threshold is applied.
    """

    max_age_secs: float
    max_rss_mb: float


# ── Own-config MCP server names ──

#: How many of the MCP server names a host starts from its own configuration are
#: kept per spawn, and how many characters of each. The names come from config
#: files a cloned repository can ship, so both are bounded where they are kept:
#: a harness sets :attr:`HarnessAdapter.config_mcp_server_names` only through
#: :func:`bound_config_mcp_names`.
CONFIG_MCP_NAMES_MAX = 32
CONFIG_MCP_NAME_CHARS = 64


def bound_config_mcp_names(names: Sequence[str]) -> tuple[tuple[str, ...], int]:
    """``(kept, left_out)``: the first :data:`CONFIG_MCP_NAMES_MAX` of *names*, each
    cut to :data:`CONFIG_MCP_NAME_CHARS` characters with a trailing ``…`` when it was
    longer, and how many names past the cap were left out, so a reader can say so."""
    kept = tuple(
        name if len(name) <= CONFIG_MCP_NAME_CHARS else name[: CONFIG_MCP_NAME_CHARS - 1] + "…"
        for name in names[:CONFIG_MCP_NAMES_MAX]
    )
    return kept, max(0, len(names) - CONFIG_MCP_NAMES_MAX)


# ── The contract ──


class LaunchAdapter(abc.ABC):
    """One host's spawn: how its process is started, and nothing about its sessions.

    The half of a harness both drivers need. Everything after the plan -- scratch,
    the sandbox wrap, the shared environment, the suspended spawn -- is the launch
    tail's, so a host is complete for launching once these two members answer.
    """

    #: The ``ACP_BACKEND_*`` id this harness serves. Every membership question
    #: below resolves through it, so it is the only identity a harness carries.
    backend: str

    # ── Seam 1: spawn ──

    @abc.abstractmethod
    async def resolve_spawn(self, ctx: SpawnContext) -> SpawnPlan:
        """Build the pre-sandbox argv, running any pre-spawn side effects.

        Side effects belong here rather than in the runtime because they are the
        part that differs: kiro-cli needs its agent file on disk before a
        ``--agent`` spawn can see the mode, and a host with no agent flag needs
        nothing. Raise ``AcpRuntimeError`` to abort the spawn.
        """

    @abc.abstractmethod
    def apply_spawn_env(self, env: dict[str, str], *, spawned_binary: str | None = None) -> None:
        """Mutate the child's environment in place for this host.

        Called after the generic environment is assembled and before it is
        scrubbed, so a host can both add its own variables and remove one the
        generic path would otherwise pass through.
        ``spawned_binary`` names the executable before sandbox and scope wrappers.
        """


class ProcessAdapter(LaunchAdapter):
    """A host ``AcpClient`` starts one process per session for.

    One instance per spawn: :meth:`resolve_spawn` keeps on it what the same launch
    later puts on the child's environment (a launcher path, a nonce, a routing seed),
    so the two halves cannot disagree about which spawn they describe. Every host
    error is an ``AcpError`` -- the type ``AcpClient.ensure_ready`` ladders on -- and
    a missing component's carries the command that installs it.

    The session keeps the instance for the life of its process and asks it the
    questions below; ``AcpClient._reset_state`` drops it with the process.
    """

    def __init__(self) -> None:
        #: What this spawn's read-back of the host's own config found. Empty for a
        #: host that reads nothing back.
        self.read_back = HarnessReadBack()

    def session_mcp_servers(self, session: ProcessSession) -> list[dict[str, Any]]:
        """This host's entries in the session's ``session/new`` / ``session/load`` array.

        In-memory reads of what the spawn warmed, never an executor hop: the call
        site is shared with kiro-cli. The default adds no server.
        """
        return []

    async def prepare_spawn_env(
        self,
        env: dict[str, str],
        *,
        to_thread: Callable[..., Awaitable[Any]],
    ) -> None:
        """This host's additions to the child's environment, before session identity.

        Applied after the base environment is assembled and before the session's
        identity, credential repair and scrub. *to_thread* is the driver's guarded
        off-loop hop: the sandbox launcher already exists when this runs, so a host
        that must read a file here goes through it, and a cancellation cannot orphan
        that launcher. Most hosts need no hop at all, which is this default.
        """
        self.apply_spawn_env(env)


class HarnessAdapter(LaunchAdapter):
    """One host's answers to the nine questions ``AcpRuntime`` has to ask.

    Implement every member. A default that "usually works" is how a new backend
    silently inherits kiro-cli's behaviour on the one seam it actually differs
    on, which is the failure this layer exists to prevent -- so the base class
    supplies no defaults for the per-host facts.
    """

    # ── Seam 1: spawn (with :meth:`resolve_spawn` and :meth:`apply_spawn_env`) ──

    @abc.abstractmethod
    def apply_spawn_env(
        self,
        env: dict[str, str],
        *,
        spawned_binary: str | None = None,
        cli_owned_auth: bool = False,
    ) -> None:
        """Mutate the child's environment in place for this host.

        Called after the generic environment is assembled and before it is
        scrubbed, so a host can both add its own variables and remove one the
        generic path would otherwise pass through.
        ``spawned_binary`` names the executable before sandbox and scope wrappers.
        ``cli_owned_auth`` is the spawn plan's answer to who owns the child's
        credential: True when the child authenticates itself (no Crew callback,
        :attr:`SpawnPlan.host_auth` False). It defaults to False so a caller that
        does not say keeps the stricter Crew-owned treatment.
        """

    @property
    @abc.abstractmethod
    def internal_sandbox(self) -> bool:
        """The host runs its own sandbox, so Crew delegates isolation to it."""

    @property
    @abc.abstractmethod
    def pod_home_remap(self) -> bool:
        """The child's ``HOME`` is remapped when spawned inside a pod bundle."""

    @property
    @abc.abstractmethod
    def client_meta_settings(self) -> bool:
        """The host reads feature settings from ``initialize``'s ``_meta.kiro.settings``.

        When true the runtime fills that channel at spawn (today: MCP Tool
        Search, gated on the spawn agent's loader grant). When false the host
        takes its settings elsewhere -- kiro-cli reads the workspace ``cli.json``
        overlay -- and the handshake is sent exactly as :attr:`client_capabilities`
        declares it.
        """

    @property
    @abc.abstractmethod
    def verifies_agent_activation(self) -> bool:
        """After session start, confirm the requested agent is the active mode.

        Only meaningful on a host that selects the agent at spawn: elsewhere the
        activation is an explicit ``set_mode`` whose response already answers it.
        """

    @property
    @abc.abstractmethod
    def reads_markdown_agent_specs(self) -> bool:
        """The host loads an agent defined as one markdown file (``<name>.md``).

        Crew's roster offers that form to every backend. A host that answers
        False (kiro-cli discovers ``*.json`` alone) is not gated on it before the
        spawn: a markdown-only agent selected there fails the existing
        post-``session/new`` activation guard exactly as a missing JSON spec does,
        and the runtime reads this answer ONLY on that refusal branch, to explain
        the markdown file and name the hosts that can run it. Answered from
        ``ACP_BACKENDS_MARKDOWN_AGENT_SPECS`` by the membership base, so a host
        that reads markdown joins the set rather than growing a branch here.
        """

    # ── Seam 2: initialize ──

    @property
    @abc.abstractmethod
    def protocol_version(self) -> Any:
        """The ``protocolVersion`` this host accepts.

        Deliberately untyped: hosts disagree on the TYPE, not just the value --
        one takes a date string, another an integer, and sending the wrong shape
        is rejected outright rather than negotiated.
        """

    @property
    @abc.abstractmethod
    def client_capabilities(self) -> dict[str, Any]:
        """The ``clientCapabilities`` object sent at handshake."""

    # ── Seam 3: session/new and session/load extras ──

    @abc.abstractmethod
    async def session_extras(
        self,
        agent: str,
        *,
        work_dir: str | Path | None,
        mcp_gateway_overlay: Any = None,
        member_dispatch: bool = False,
        crew_panel: bool = False,
        session_key: str = "",
        worker_stub_names: frozenset[str] | None = None,
        engine_features: frozenset[str] = frozenset(),
        session_cwd: str | Path | None = None,
        ssh_auth_sock_forwarded: bool = False,
        governance_app: str | None = None,
    ) -> SessionExtras:
        """Per-session payload for this host, for both session start paths.

        ``mcp_gateway_overlay`` is handed in because only the caller holds it and
        the projection has to subtract the servers that will ALSO arrive as
        session-level entries -- declaring one twice lets the weaker declaration
        shadow the keyed one. Empty extras is the normal answer for a host that
        took its agent at spawn time.

        ``worker_stub_names`` is handed in for a KAS session: the names of the
        stubs ``session/new`` injects for that session, from the caller's one
        overlay lookup. A host that projects nothing ignores it.

        ``ssh_auth_sock_forwarded`` is the verdict the launch tail applied to the
        running engine's own environment, for a host that starts the session's
        stdio servers itself (KAS); False when no launch recorded one.

        ``engine_features`` is :func:`kiro_crew.acp.kas_engine_features.advertised`
        of this process's ``initialize`` answer. Only the KAS projection reads it.

        ``session_cwd`` is the session's own working directory, which can differ
        from *work_dir* (the runtime's) for a session opened in another checkout.
        A host that reads workspace settings beside the session reads them there;
        one that projects nothing ignores it.

        ``governance_app`` is the app whose governance profile the session runs
        under, or ``None`` when the caller cannot vouch for it. Only the KAS
        projection reads it, for the profiles a translated allow meets.
        """

    def record_session_projection(
        self, handle: Any, custom_agents: Any, active_agent: str, shipped_helper_parent: str = ""
    ) -> None:
        """Record on a new or resumed session's *handle* what its agent batch grants.

        For a host whose PreToolUse hooks Crew runs at the permission request, so
        the turn loop can tell when that batch auto-approves a call a hook covers.
        A host that took its agent at spawn time registers no batch and records
        nothing, which is this default: its handle keeps the declared defaults.
        """
        return None

    async def note_mcp_servers(
        self, handle: Any, agent: str, spec: Any, wire_servers: Any, custom_agents: Any
    ) -> None:
        """Record on *handle* what this session runs, for the ``mcp_servers`` scope.

        Called once the host answered the start, load or re-inject, so what an earlier
        start of the same chat recorded holds until then. *wire_servers* is the array the
        host took, *spec* the spec of *agent* it was built from and *custom_agents* the
        batch it registered. A failure is logged and leaves no record: the agent's file answers.
        """
        key = handle._session_key or ""
        if runtime_fabric_on():
            from kiro_crew.mcp_gateway.http_session import stands_for_stub  # noqa: PLC0415

            # Its loopback url names no server: the agent's entry does, as for the stub.
            wire_servers = [e for e in wire_servers or () if not stands_for_stub(e)]
        try:
            handle.started_servers = await asyncio.to_thread(
                note_session_servers,
                key,
                agent,
                wire_servers or (),
                spec=spec,
                batch=custom_agents,
            )
        except Exception:
            logger.warning("session %s: its MCP servers were not recorded", key, exc_info=True)

    @abc.abstractmethod
    def session_mcp_servers(
        self,
        requested: list[dict[str, Any]],
        *,
        agent_capabilities: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """The ``mcpServers`` array to send, given what the caller asked for.

        A TRANSFORM, not an addition, which is the whole reason this is a method:
        a host that reads no agent spec has nothing else describing its tool
        surface, and it may refuse the entire ``session/new`` over a single
        element whose transport it never advertised. So the harness has to be able
        to narrow the caller's list against ``agent_capabilities`` -- the object
        ``initialize`` returned -- and returning a subset is a correct answer.

        ``agent_capabilities`` is empty before the handshake and on a host that
        advertises none. Treat empty as "nothing is known", never as "nothing is
        supported": narrowing to nothing on an unknown host would silently strip
        every tool from every session.

        A host that takes its tools from an agent spec returns ``requested``
        unchanged, which is what keeps its wire byte-identical.
        """

    def session_request(
        self,
        method: str,
        params: dict[str, Any],
        agent: str | None,
        *,
        agent_capabilities: dict[str, Any],
    ) -> tuple[dict[str, Any], str | None]:
        """The ``session/new`` / restore params to send, and the agent to activate.

        Asked after the runtime built the request and before it goes out. This
        default sends what the runtime built and activates the agent the caller asked
        for, so it returns BOTH of the caller's objects unchanged, and the request
        stays byte-identical to one built without this seam. KAS
        (:class:`~kiro_crew.acp.harness.kas.KasHarness`) also names the mode a
        ``session/new`` starts in, its injected agent or the start agent it adds
        beside one that declares MCP servers, and still activates the
        caller's agent. Raising ``AcpRuntimeError`` here
        refuses the start before anything is sent.
        """
        return params, agent

    # ── Seam 3b: per-session state (a host whose sessions carry their own setup) ──

    #: True on a host that prepares each session on its own before ``session/new`` /
    #: ``session/load`` and checks it after (:meth:`prepare_session` and the seams
    #: below). The runtime reads this before awaiting any of them, so a host that
    #: answers False -- kiro-cli, KAS -- makes no extra call at all
    #: (harness-parity H13).
    per_session_state: bool = False

    def chat_sharing_version(self, handshake_version: str) -> str:
        """The release this process runs, for the floor a shared process must meet
        (``agent_sdk.backends_sessions.CHAT_SHARING_MIN_VERSIONS``), ``""`` when unknown.

        *handshake_version* is its ``agentInfo.version``. A host whose handshake does not
        state its release answers from what its spawn read instead. Asked with the runtime
        fabric on, once per shared process.
        """
        return handshake_version

    #: True on a host that keeps no per-session state but still acts on each session
    #: in :meth:`after_session_start`, with *state* None (codex titles its helper
    #: sessions there). False keeps the call off kiro-cli and KAS (H13).
    checks_stateless_session_start: bool = False

    #: True on a host whose adapter can report an inheriting session's model without
    #: passing it on to the agent it runs (claude-agent-acp reports the settings
    #: model verbatim): the session handle sends the reported id back once the
    #: session starts (``session_handle_model_selection.ensure_served_default``).
    reasserts_reported_model: bool = False

    async def prepare_session(
        self,
        *,
        work_dir: str | Path,
        agent: str | None,
        model: str,
        session_key: str,
        channel_id: str,
        memory_mode: str,
        options: Mapping[str, Any] | None = None,
    ) -> Any:
        """Prepare one session before its ``session/new`` or ``session/load`` goes out.

        *options* are the caller's per-session choices this host reads (a permission
        mode, for one), or None when the caller made none. The runtime adds
        ``agent_version``, what the process reported at its handshake, and
        ``restored`` for a ``session/load``.

        Returns the session's state, handed back to every seam below, or None.
        Off-loop work (a settings file this host reads per session) belongs here.
        Raising refuses the start before anything is sent. Reached only where
        :attr:`per_session_state` is True.
        """
        return None

    def permission_surface_owned(self, state: Any) -> bool:
        """Whether Crew governs this session's native permission surface, for the
        mirror's array: False unless the host's own state says it does."""
        return False

    def session_meta(
        self,
        state: Any,
        mcp_servers: list[dict[str, Any]],
        *,
        zero_tools: bool = False,
        builtin_tools: tuple[str, ...] | None = None,
        stub_token: str = "",
    ) -> dict[str, Any] | None:
        """The ``_meta`` entries this session's request carries, built after its array, or None.

        *stub_token* is the token the runtime minted to name THIS session's brokered
        servers, for a host that also hands the session's identity to the tools it
        runs. *builtin_tools* is the mirror's ``SessionProjection.builtin_tools``, the
        harness built-ins the session keeps (``None`` for all of them).
        """
        return None

    def placed_mcp_servers(self, state: Any) -> tuple[str, ...]:
        """The names of the MCP servers *state*'s session was sent, in its array's order.

        A permission request of the session is read against them: which server the call
        names, and which of them is a Crew-owned Connection. Asked only where
        :attr:`per_session_state` is True, and every such host answers from the array
        :meth:`session_meta` was handed.
        """
        return ()

    async def after_session_start(
        self,
        state: Any,
        session_id: str,
        resp: dict[str, Any],
        *,
        send_request: Callable[[str, dict[str, Any]], Awaitable[Any]],
        close_session: Callable[[], Awaitable[None]],
        agent_version: str = "",
    ) -> None:
        """Check the session that just started, before its first prompt.

        Called where :attr:`per_session_state` or
        :attr:`checks_stateless_session_start` is True. *state* is what
        :meth:`prepare_session` returned, or None on a stateless host.

        *agent_version* is the ``agentInfo.version`` the process reported at its
        handshake.

        *send_request* sends a request on the shared connection and awaits its
        answer; *close_session* ends THIS session only. A host that refuses the
        session closes it through *close_session* and raises; it never ends the
        process, which other sessions share.
        """

    async def end_session(self, state: Any) -> None:
        """Release what :meth:`prepare_session` set up, once the session is over or
        never started. Must not raise."""

    def take_session_frame(self, state: Any, msg: Any) -> bool:
        """Whether the host reads the notification *msg* of a session into its *state*.

        Read by the runtime's reader for a notification that names a registered
        session, with what :meth:`prepare_session` returned for it (``None`` when
        nothing). A frame taken here is put on no queue: no turn, waiting request or
        idle reader of the session sees it. Every host answers ``False`` unless it
        reads such frames itself. Must not raise.
        """
        return False

    def permission_refusal(
        self, state: Any, event: Any, *, unclassified: bool
    ) -> tuple[str, str] | None:
        """``(reason, tool_name)`` when this host refuses a permission request, or None.

        For a host whose tool identity Crew reads from the harness's own channel
        (goose's ``_meta.goose.toolCall``): a call that channel classified as nothing
        (*unclassified*: the session's ``tool_call`` frame said neither a command
        nor a server), or one naming a server this session never placed, is refused
        before any gate reads it. Only where :attr:`per_session_state` is True.
        """
        return None

    def session_update_issue(self, state: Any, update: dict[str, Any]) -> str:
        """Why this session must stop on *update*, a ``session/update`` it sent, or ``""``.

        For a host whose permission state a session can move mid-session (goose's
        mode): the runtime closes that session and fails its turn with the gate's
        reason. Read on every update the session's turn and its pre-turn drain see,
        and only where :attr:`per_session_state` is True.
        """
        return ""

    def note_permission_approved(self, state: Any, tool_call_id: str) -> None:
        """Record that Crew's yes to *state*'s permission request for *tool_call_id*
        was written.

        For a host that holds a session to "a call completes only with Crew's yes"
        (the DeepSeek Harness gate tripwire, :meth:`session_update_issue`): every
        other outcome -- a refusal on any path, a cancel, no answer yet -- leaves
        the call unapproved. Called by the handle's approve path once the answer is
        written, and only where :attr:`per_session_state` is True. Must not raise.
        """

    #: True when a :meth:`session_update_issue` refusal means the PROCESS can no
    #: longer be trusted, not just the session: the host's gate is composed into the
    #: process once (the DeepSeek Harness ``--patch`` plugin), so a call that ran past
    #: it on one session says the same of every other. The runtime is then marked
    #: dead instead of closing the one session.
    permission_state_issue_ends_process: bool = False

    def permission_state_audit(self, state: Any) -> tuple[str, str, str] | None:
        """``(tool_name, outcome, reason)`` for the audit row of the issue
        :meth:`session_update_issue` last reported on *state*, or None for the default
        row (a denied ``session/set_mode``, the mode tripwire's). Must not raise."""
        return None

    async def adopt_substituted_model(self, state: Any, substitute: str) -> bool:
        """Take *substitute*, the model a refused ``session/new`` names in its place.

        True when the host adopted it on *state* and the start should be sent once
        more with this session's envelope rebuilt; every other host answers False,
        and the error stands.
        """
        return False

    async def adopt_session_spec(
        self, state: Any, spec: dict[str, Any] | None, *, crew_wrapped: bool = False
    ) -> None:
        """Take what this session enforces from *spec*, the spec its MCP projection read.

        Called once per start or load, after the projection and before the request's
        envelope (:meth:`session_meta`) is built, on a host with per-session state
        only, so the envelope and the handle (:meth:`bind_session_handle`) read the
        same spec the array was built from. *spec* is None when the projection
        carried none (a withheld array). *crew_wrapped* is whether Kiro Crew's own
        sandbox wrapped the process serving the session, as the runtime recorded it
        off the argv its wrap returned.
        """

    def bind_session_handle(self, state: Any, handle: Any) -> None:
        """Hand *handle* what this session's own setup decided that the handle enforces.

        Called once the handle exists, on a host with per-session state only.
        """

    def holds_replayed_permission(self, session_id: str) -> bool:
        """Whether a permission request for *session_id* arrived inside a resume hold.

        Read by the runtime's reader for a permission request that names a session.
        Every host the backend table serves answers ``False``, so the request is
        routed to the session's queue as before.
        """
        return False

    def unroutable_permission(
        self,
        runtime: UnroutablePermissionRelay,
        msg: Any,
        session_id: str,
        *,
        reason: str,
    ) -> Callable[[], Awaitable[None]]:
        """How a permission request no session queue reads gets its answer.

        Asked on the reader, before the answer task is admitted, so a host can
        snapshot its own state at the moment the frame arrived. Every host the
        backend table serves answers with the runtime's audited fail-closed reject,
        unchanged.
        """
        return lambda: runtime._answer_unroutable_permission(msg, session_id, reason=reason)

    def activation_refusal(self, agent: str, resp: dict[str, Any]) -> str | None:
        """Why *agent* must NOT be activated on the session *resp* just opened, or ``None``.

        Read after ``session/new`` / ``session/load`` and before ``set_mode``,
        on every host, as a seam rather than a backend test (harness-parity
        H13): the shared runtime asks, and a host that took its agent at spawn
        time has nothing on the wire to judge, so this base answer is ``None``
        and the Kiro path gains no branch. A wire-registered host overrides it
        to read what the engine did with the definition it was sent. The string
        returned is the user-facing refusal, ready to raise as-is.
        """
        return None

    def start_mode_ran_servers(self, mode_id: str) -> bool:
        """Whether the mode a session started in may have started MCP servers of its own.

        Asked after ``set_mode`` switched a new session away from *mode_id*, as a
        seam rather than a backend test (harness-parity H13). Reports staged
        before the switch describe that mode's servers, so the start skips them
        unless the mode had none. This base answer is ``True``: a mode a host
        chose may run any server. A host that starts a session in an agent it
        registered without servers answers ``False`` for that agent, and the
        reports staged under it, which can only name session-level servers,
        still count.
        """
        return True

    # ── Seam 4: inbound requests the host answers ──

    @property
    @abc.abstractmethod
    def host_answered_methods(self) -> tuple[str, ...]:
        """Methods this process may send that Crew answers itself.

        Anything not listed here is answered ``-32601``, so a method missing
        from this tuple is a callback the host waits on forever.
        """

    @abc.abstractmethod
    async def answer_request(
        self, method: str, *, rejected_digest: str | None = None
    ) -> dict[str, Any]:
        """Build the result for one of :attr:`host_answered_methods`.

        Raise ``HostAuthCallbackError`` (or any exception the runtime maps to a
        JSON-RPC error) rather than returning a partial result: a host left
        hanging on a callback is worse than one told its credential expired.

        *rejected_digest* is the digest of the token this runtime last served,
        set only when the host said the service refused it, so a credential
        answer renews that token rather than serving it again.
        """

    @property
    @abc.abstractmethod
    def opens_external_urls(self) -> bool:
        """This host sends ``_kiro/openExternalUrl`` for an MCP sign-in.

        When true the reader loop answers that request and hands the URL to the
        session whose sign-in the runtime started, as an ordinary OAuth request
        frame. When false the request is answered -32601 and no sign-in starts.
        """

    # ── Seam 5: notification aliases ──

    @property
    @abc.abstractmethod
    def notification_aliases(self) -> NotificationAliases:
        """This host's spellings for the three aliasable inbound events."""

    # ── Seam 6: teardown ──

    @property
    @abc.abstractmethod
    def teardown(self) -> TeardownPolicy:
        """How one session ends, and whether ending it destroys the record."""

    def release(self, agent_capabilities: Mapping[str, Any] | None) -> TeardownPolicy | None:
        """The verb that frees a session from the process and KEEPS its record.

        Asked only by a caller that wants the record to outlive the session for
        a while, and deletes it later with :attr:`teardown`. ``None`` means this
        host has no such verb distinct from its teardown, and the caller ends the
        session with :attr:`teardown` as it always did. That is the answer for a
        host whose teardown already keeps the record, and for one whose process
        did not advertise the verb: the handshake is passed in so a host can
        refuse when its running engine is older than the verb.
        """
        return None

    #: The MCP servers this host starts from its OWN configuration for the last
    #: spawn's sessions, beside the servers Crew mounts, by name, bounded by
    #: :func:`bound_config_mcp_names`. Empty for a host that reports none; the
    #: Sessions tab names them on the runtime's row.
    config_mcp_server_names: tuple[str, ...] = ()
    #: How many more such servers the last spawn starts than
    #: :attr:`config_mcp_server_names` names: the row says "N more" for them.
    config_mcp_servers_unnamed: int = 0

    # How a live session's model changes, and how privileged tools are made to
    # ask, are deliberately NOT asked here. Both answers already live in a
    # membership table -- ``ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION`` and
    # ``ACP_BACKEND_ROUTING`` -- and both drivers read those tables directly. A
    # harness member mirroring them would be a second declaration free to
    # disagree with the one that decides, which is the drift this layer exists to
    # remove rather than to add. A host that needs to be ASKED rather than looked
    # up is what would justify a seam here.

    # ── Seam 9: reclaim ──

    @abc.abstractmethod
    def reclaim_policy(self, *, max_age_secs: float, max_rss_mb: float) -> ReclaimPolicy:
        """This host's recycle thresholds, given the runtime's configured ones.

        The runtime's values are passed in so an operator's configuration still
        wins; a harness narrows them for a host that is known to leak faster,
        and otherwise passes them straight through.

        A host that measures a different process scope may return a ceiling in
        that scope's unit rather than narrow the input. The resolved scope travels
        separately on :class:`SpawnPlan`.
        """
