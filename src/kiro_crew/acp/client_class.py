"""``class AcpClient``: the direct ACP client's constructor, state, properties and member table.

The class body binds each member an owner module defines (``set_model =
_client_model_selection.set_model``) and keeps the constructor, the properties, the class
defaults and the few members that stay class-resident. ``kiro_crew.acp.client`` re-exports
the class, which keeps that module as its ``__module__``: the facade is the import path
callers, pickles and reprs name.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, ClassVar

from kiro_crew import platform_compat
from kiro_crew.acp import batch_guard
from kiro_crew.acp import client_antigravity as _client_antigravity
from kiro_crew.acp import client_copilot as _client_copilot
from kiro_crew.acp import client_elicitation as _client_elicitation
from kiro_crew.acp import client_lifecycle as _client_lifecycle
from kiro_crew.acp import client_mcp_array as _client_mcp_array
from kiro_crew.acp import client_mimocode_session as _client_mimocode_session
from kiro_crew.acp import client_model_selection as _client_model_selection
from kiro_crew.acp import client_native_children as _client_native_children
from kiro_crew.acp import client_new_conversation_base as _client_new_conversation_base
from kiro_crew.acp import client_permissions as _client_permissions
from kiro_crew.acp import client_spawn_env as _client_spawn_env
from kiro_crew.acp import client_start as _client_start
from kiro_crew.acp import client_tool_commands as _client_tool_commands
from kiro_crew.acp import client_tool_events as _client_tool_events
from kiro_crew.acp import client_transport as _client_transport
from kiro_crew.acp import client_turn as _client_turn
from kiro_crew.acp import client_turn_control as _client_turn_control
from kiro_crew.acp import client_usage as _client_usage
from kiro_crew.acp._dispatch import (
    ACP_BACKENDS_META_IDENTITY,
    BackgroundLaunchRecord,
    InFlightIdSet,
    NativeCompactionStates,
    TextNotice,
)
from kiro_crew.acp.client_permissions import _scrub_observed
from kiro_crew.acp.client_start import CLIENT_NAME
from kiro_crew.acp.client_timeouts import _CANCEL_GRACE_SECS
from kiro_crew.acp.client_turn_control import _CLIENT_STEERING_REQUEST_METHODS, _ConcurrentSteerTurn
from kiro_crew.acp.compaction_summary import CompactionSummaries
from kiro_crew.acp.elicitation import ElicitationRequest
from kiro_crew.acp.engine_fallback import EngineFallbackTracker
from kiro_crew.acp.liveness import LivenessOracle
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.mcp_startable import PrunedServer
from kiro_crew.acp.mimocode_repeated_result import RepeatedResults
from kiro_crew.acp.prompt_blocks import SentImageLedger, StagedImages
from kiro_crew.acp.raw_sdk_tasks import RawSdkState
from kiro_crew.acp.runtime_models import DEFAULT_MODEL
from kiro_crew.acp.runtime_process_tree import ChildRecord
from kiro_crew.acp.skill_reads import SkillReadTracker
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import (
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
    ACP_BACKEND_STRANDS,
    ACP_BACKENDS_ADVERTISED_MODEL_SELECTION,
    ACP_BACKENDS_MEMBER_CAPABILITIES,
    ACP_BACKENDS_SEED_LOCAL_SETTINGS,
    ACP_BACKENDS_SENT_IMAGE_RECORD,
    ACP_BACKENDS_SESSION_MCP_ARRAY,
    ACP_BACKENDS_STEER,
    ACP_BACKENDS_STEER_CONCURRENT_PROMPT,
    ACP_BACKENDS_STEERING_REQUEST,
    AcpEvent,
    AcpPromptStats,
    JsonRpcMessage,
    model_registry_namespace,
)
from kiro_crew.agent import DerivedSpecSnapshot
from kiro_crew.agent_sdk.capabilities import SubagentRun, capabilities_for
from kiro_crew.config.paths import KEYLESS_WORK_DIR_NAME, config_dir
from kiro_crew.mcp_gateway.claim import mint_stub_session_token

if TYPE_CHECKING:
    from kiro_crew.acp.harness.base import ProcessAdapter
    from kiro_crew.acp.harness.pi_steer import PiSteerChannel
    from kiro_crew.acp.session_mcp import ToolsAllowlist
    from kiro_crew.acp.skill_projection import NativeSkillProjection
    from kiro_crew.computer_use.live_source import WireTurns
    from kiro_crew.mcp_server_policy import StartedServers

#: The client's own logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.client")

#: Backends whose ``session/new`` and ``session/load`` answers report the permission mode
#: the harness resolved from Crew's seed, which the session's client class reads back
#: (``_reads_back_session_mode``). ``AcpClient.__new__`` refuses one to a class that
#: reads none. goose: ``GOOSE_MODE`` (``acp.harness.goose``), read back by
#: ``client_goose``.
_SESSION_MODE_READ_BACK_BACKENDS = frozenset({ACP_BACKEND_GOOSE})

#: Backends that can ask permission for a shell call before the update carrying its
#: command, which the session's client class holds the permission back for
#: (``_defers_shell_permission``) so the command reaches the security cache first.
#: ``AcpClient.__new__`` refuses one to a class that defers none. opencode, deferred by
#: ``client_opencode``.
_SHELL_PERMISSION_DEFERRAL_BACKENDS = frozenset({ACP_BACKEND_OPENCODE})


class AcpClient:
    """JSON-RPC 2.0 client over stdio with kiro-cli acp."""

    # The facade is the class's import path, so pickles and reprs keep naming it.
    __module__ = "kiro_crew.acp.client"

    # Fields first set by a member an owner module defines, declared so the class names them.
    _entitlement_probe_inflight: asyncio.Future[tuple[list[dict[str, str]], float]] | None
    _member_dispatch_mounted: bool
    _session_mcp_excludes_local: bool
    _session_mcp_inline_settings: dict[str, Any] | None
    _stdin_lock: asyncio.Lock
    _steering_request_text_map: dict[int, tuple[int, str]]
    _steering_waiter_map: dict[int, asyncio.Future[Any]]
    _unanswered_steering_id_set: set[int]
    _windows_tree_cleanup_failed: bool
    if TYPE_CHECKING:
        _native_skill_projection: NativeSkillProjection | None
    # The scrub this session applies to what a harness reports back, handed to the
    # host adapters that quote such a value (``ProcessSession._scrub_observed``).
    _scrub_observed = staticmethod(_scrub_observed)
    # The newest ``available_commands_update``: its session id and its rows.
    _advertised_commands: tuple[str, tuple[dict[str, str], ...]] = ("", ())

    # Idle reader state (see _maybe_start_idle_reader). Class-level so a client
    # built without __init__ reads the idle defaults.
    #: Called with this client when the agent starts a turn on its own between
    #: prompts. The callee then reads that turn with ``stream_unsolicited``.
    on_agent_turn: Callable[[AcpClient], None] | None = None
    _idle_reader: asyncio.Task[None] | None = None
    # Readers currently claiming stdout; the idle reader runs only at zero.
    _stdout_claims: int = 0
    # The frame the idle reader saw an agent-started turn begin with, which it
    # left in _buffer (see _agent_turn_pending).
    _agent_turn_start: JsonRpcMessage | None = None
    # That turn's frames a claimed reader other than the turn has read, held for
    # the turn until that reader returns (see _claiming_stdout).
    _agent_turn_held: list[JsonRpcMessage] | None = None
    # Set when that reader has put the held frames back; stream_unsolicited waits on it.
    _agent_turn_hold_end: asyncio.Event | None = None
    # Numbers the turns the agent starts, for the Computer Use live view
    # (see _install_idle_reader).
    _live_wire: WireTurns | None = None
    # _install_idle_reader has bound its steps on this client.
    _idle_reader_installed: bool = False
    # Held by stream_unsolicited while it reads; a prompt waits on it (see
    # _install_idle_reader).
    _agent_turn_gate: asyncio.Lock | None = None
    # Prompts past that gate and not yet finished.
    _prompts_in_flight: int = 0
    # The prompt written last, until the engine answers it, an error included.
    _owed_prompt: int | None = None

    #: The subclass that serves a backend whose session contract lives in a client
    #: class of its own, keyed by backend and filled by ``__init_subclass__`` when
    #: that class's module is imported (the facade imports ``client_claude``). A
    #: backend that is not a key here is served by this class.
    _client_class_by_backend: ClassVar[dict[str, type[AcpClient]]] = {}

    def __init_subclass__(cls, *, serves: str = "", **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if serves:
            AcpClient._client_class_by_backend[serves] = cls

    def __new__(cls, *args: Any, **kwargs: Any) -> AcpClient:
        """Build the client class that serves the requested backend.

        Building ``AcpClient`` with an ``acp_backend`` stays the one construction call: a backend
        with a client class of its own gets an instance of that class, and every
        other backend gets this one. A backend whose settings file Crew seeds
        (``ACP_BACKENDS_SEED_LOCAL_SETTINGS``) is refused by a class that seeds
        none -- its own class not imported, or an edition's subclass of this one
        -- rather than started without its session contract.
        ``AcpClient.__new__(AcpClient)`` with no arguments builds this class, as before.
        """
        backend = kwargs.get("acp_backend", args[7] if len(args) > 7 else "")
        if cls is AcpClient:
            cls = AcpClient._client_class_by_backend.get(backend, AcpClient)
        if backend in ACP_BACKENDS_SEED_LOCAL_SETTINGS and not cls._seeds_local_settings:
            # A backend whose permission surface is a settings file Crew seeds,
            # started by a class that seeds none, would run with that surface
            # unmanaged: refused before any process exists.
            raise AcpError(f"no client class that seeds settings serves the {backend!r} backend")
        if backend in _SESSION_MODE_READ_BACK_BACKENDS and not cls._reads_back_session_mode:
            # The same refusal for a backend whose permission mode Crew reads back
            # off the session answers: a class that reads none would run the
            # session with a mode nothing checked.
            raise AcpError(
                f"no client class that reads back the session mode serves the {backend!r} backend"
            )
        if backend in _SHELL_PERMISSION_DEFERRAL_BACKENDS and not cls._defers_shell_permission:
            # And for a backend whose shell permission can arrive ahead of its
            # command: a class that holds none back would judge the call with no
            # command in the security cache.
            raise AcpError(
                f"no client class that defers shell permissions serves the {backend!r} backend"
            )
        return object.__new__(cls)

    def __init__(
        self,
        work_dir: str | Path | None = None,
        model: str | None = None,
        agent: str = CLIENT_NAME,
        sandbox_mode: str = "auto",
        session_key: str | None = None,
        channel_id: str | None = None,
        extra_env: dict[str, str] | None = None,
        acp_backend: str = "",
        audit_source: str | None = None,
        mcp_gateway_overlay: str | Path | None = None,
        mcp_gateway_socket: str | Path | None = None,
        permission_mode: str | None = None,
        shared_scratch: Path | None = None,
        side_read_only: bool = False,
        include_memory: bool = True,
        subagent_run: SubagentRun = "",
    ):
        if work_dir:
            self._work_dir = Path(work_dir)
        else:
            self._work_dir = config_dir() / KEYLESS_WORK_DIR_NAME
        # Once-per-instance guard for the ensure_ready work-dir check: True
        # after the first (off-loop) mkdir, so the per-prompt warm path pays
        # no filesystem syscall at all.
        self._work_dir_ready = False
        self._model = model or DEFAULT_MODEL
        # The reasoning effort a launch-time-effort harness starts with
        # (``ACP_BACKENDS_EFFORT_AT_LAUNCH``), or "" for its own default. Set by the
        # provider before the first start and by ``acp.launch_tuning`` after.
        self._launch_effort = ""
        # Held by a launch-tuning switch across its relaunch, and by the provider's
        # prompt boundary across ``ensure_ready``, so neither starts a process
        # inside the other's (``acp.launch_tuning``).
        self._launch_tuning_lock = asyncio.Lock()
        self._agent = agent
        self._sandbox_mode = sandbox_mode
        self.memory_mode = "persistent"
        self._acp_backend = acp_backend
        # The permission mode the caller asked for, the Side Chat read-only flag, the
        # memory flag and the kind of sub-agent run: carried for the backend client
        # classes that read them (``client_claude``). None = nothing asked for a mode.
        self._permission_mode = permission_mode
        self._side_read_only = side_read_only
        self._include_memory = include_memory
        self._subagent_run = subagent_run
        # The session tree's work directory when this client is a DEDICATED
        # subagent process spawned on a parent's behalf: re-validated at spawn
        # (``agent_scratch.shared_scratch_window``) and mounted as a second
        # private window beside this process's own scratch, which keeps the
        # temp triple and the kiro-cli log. ``None`` for a session that starts
        # its own tree. Once live, the client joins the tree's owner marker
        # beside its parent (``agent_scratch.adopt_owner``), so a parent that
        # dies first leaves no dead-owner marker over its running children.
        self._shared_scratch: Path | None = Path(shared_scratch) if shared_scratch else None
        self._scratch_dir: Path | None = None
        # This session's translated ``mcpServers`` array, resolved once per spawn.
        # Held here so the shared session-params call site is a pure in-memory
        # read: the translation touches disk, and doing that AT the call site
        # would put an executor hop on every backend's construction path
        # (harness-parity H13). None = not resolved yet; cleared on reset so the
        # next spawn re-reads the spec. See _session_mcp_servers.
        self._session_mcp_cache: list[dict[str, Any]] | None = None
        # Whether the first turn still has to ask which of those servers Crew's relay
        # stood in for (``mcp_relay_note.record_stand_ins``).
        self._relay_notes_due = False
        # The broker stubs that array was built with, none in a session marked
        # per chat (``acp/session_shared_stubs.py``).
        self._placed_stubs: list[dict[str, Any]] = []
        # Launch snapshots of the Crew-owned Connection bridges this process's
        # arrays projected, removed with the process (``_reset_state``).
        self._crew_bridge_snapshots: list[str] = []
        # The ``DerivedSpecSnapshot`` that array was built from, or None when this
        # session's agent mirrors nothing. For an array-backed host the array IS the
        # spec the host consumes -- it reads no spec of its own -- so the bracket the
        # kiro-cli path closes at ``initialize`` closes HERE at the ``session/new`` /
        # ``session/load`` response instead, against this snapshot. Resolved and
        # cleared together with the array, for the same per-spawn freshness reason.
        self._session_mcp_snapshot: DerivedSpecSnapshot | None = None
        # The spec the array above was built from -- what an enrolled member's
        # session consumed. Read AFTER the session exists (by
        # :meth:`confirm_member_projection`, from the adapter-only arm of the client
        # startup path), so unlike the snapshot it survives a re-seed that drops the
        # array cache: the host already holds the array this describes, and dropping
        # the cache for the NEXT session must not erase what THIS one consumed.
        self._session_agent_spec: dict[str, Any] | None = None
        # Documents this session's harness holds as its own (an agent prompt it was
        # sent), read back as the provider's native context documents.
        self._harness_native_documents: dict[str, str] = {}
        # pi: the stubs' spec ``tools`` allowlist, and a worker's stub names withheld.
        self._member_stub_allowlist: ToolsAllowlist | None = None
        self._pi_worker_stub_names: frozenset[str] = frozenset()
        self.member_context = False
        self._loaded_capability_template = ""
        self._capability_projection_gaps: tuple[str, ...] = ()
        # Session id :meth:`confirm_member_projection` already confirmed, so a start
        # that re-enters on a live session does not judge it again. Cleared with the
        # session, never by the re-seed, which happens DURING the start that confirms.
        self._confirmed_capability_session = ""
        # This session's agent spec, snapshotted once per spawn for the unresolved-ref
        # guard (see _guard_unresolved_mcp_refs), and the mcp.json servers its opt-in
        # mounts, read in the same hop. Held for the reason the array above is: the
        # guard runs where the wire array is composed, shared with kiro-cli, so the
        # read cannot happen there. None = not snapshotted (or unreadable), which makes
        # the guard a no-op. Cleared on reset so the next spawn re-reads both.
        self._mcp_ref_spec: dict[str, Any] | None = None
        self._mcp_json_names: tuple[str, ...] = ()
        # What the pre-spawn freshness gate verified for THIS child, captured in
        # _spawn and re-verified in _initialize_session once the child has read its
        # spec. _spawn is the only writer and it runs before any handshake, so the
        # value the post-load half reads always belongs to the live process.
        # Deliberately NOT cleared on reset: a retained snapshot can only ever be
        # over-strict, while a None substituted there would short-circuit the
        # re-check on any path that reached it. None = no spawn yet.
        self._derived_spec_snapshot: DerivedSpecSnapshot | None = None
        # The mirror's CLIENT OBLIGATION from the same spec parse as the array
        # (``SessionProjection.denied_tools``): ``(server, tool)`` pairs the spec
        # switched off that the backend cannot refuse on the wire, so this client
        # refuses them when the backend asks permission (``_deny_spec_disabled_tool``).
        # A backend that honours the restriction natively (kiro-cli) or through a
        # file Crew writes (claude's ``permissions.deny``) leaves it empty, and an
        # empty set makes the refusal a no-op. Cleared on reset with the array.
        self._spec_denied_tools: frozenset[tuple[str, str]] = frozenset()
        # The spec's `toolsSettings` shell and write allowlists, stamped on this
        # session's own permission requests on a backend Crew enforces them for
        # (`spec_tools_allowlists`); None when the spec sets none.
        self._spec_shell_allowlist: tuple[str, ...] | None = None
        self._spec_write_allowlist: tuple[str, ...] | None = None
        self._spec_write_cwd = ""
        # The mirror's other CLIENT OBLIGATION from the same parse
        # (``SessionProjection.zero_tools``): the spec declares ``"tools": []``, a
        # total ban the array and ``denied_tools`` above have no way to express --
        # they answer "which MCP servers mount", not "may this agent's own native
        # tools (the harness's built-in Bash/Read/Write) run at all". kiro-cli/KAS
        # honour the ban natively; every mirrored backend does not, so this client
        # refuses EVERY permission request when it is set (``_handle_permission``).
        # Cleared on reset with the array.
        self._spec_zero_tools: bool = False
        # Narrowed servers the projection withheld because THIS session cannot put
        # their per-tool rule in force (``SessionProjection.unhonoured_servers``). No
        # member mount may re-add one, whatever the backend's PerToolDeny says.
        self._session_mcp_unhonoured: frozenset[str] = frozenset()
        # What the ``mcp_servers`` scope judges this session's tool calls on
        # (``mcp_server_policy.note_session_servers``). This is its one reference, so it is
        # gone with the array. None on a host that is given none.
        self._started_servers: StartedServers | None = None
        # ``(server, reason code)`` for each spec server the array leaves out, recorded
        # on the MCP report by ``_begin_session_report``. Cleared on reset with the array.
        self._mcp_withheld: tuple[tuple[str, str], ...] = ()
        # The servers of an array withheld whole because the worker's settings lag its
        # spec, recorded as failed by ``_begin_session_report``. Cleared with the array.
        self._mcp_lag_dropped: tuple[PrunedServer, ...] = ()
        # The servers whose gateway stub a pi worker's start lacked, recorded as failed
        # by ``_begin_session_report``: the next start looks the stub up again.
        self._mcp_stub_lost: tuple[PrunedServer, ...] = ()
        # Tool ids the projection asks the harness itself to deny
        # (``SessionProjection.harness_deny_rules``), seeded by the opencode routing.
        self._session_harness_deny_rules: tuple[str, ...] = ()
        # This process's harness adapter (``acp.harness.process_adapter_for``), kept
        # from the spawn until ``_reset_state``. It holds what its launch read back
        # (``_harness_read_back``). None for the kiro-cli arm and before a spawn.
        self._process_adapter: ProcessAdapter | None = None
        self._mimocode_governed_stop: tuple[str, str] | None = None
        # The per-session nonce a gate extension echoes in every dialog it raises;
        # minted by the pi, DeepSeek Harness or Strands launch, placed in the child's
        # environment there, and the only key under which a permission frame is read
        # as an envelope.
        self._pi_gate_nonce = ""
        # The pi MCP handoff file the launch published and its bytes, kept so it can
        # be republished before each request that starts a pi process and removed
        # once the session is established (``acp.harness.pi``).
        self._pi_mcp_handoff: tuple[str, bytes] = ("", b"")
        # The pi launch's steer channel (``acp.harness.pi_steer``), or None, and the
        # client's state for it (``acp.pi_steer_turn``): the open prompt turn, the
        # steers written into it by sequence number, and the write/close lock.
        self._pi_steer_channel: PiSteerChannel | None = None
        self._pi_steer_turn: int | None = None
        self._pi_steers_pending: dict[int, str] = {}
        self._pi_steer_lock = asyncio.Lock()
        # The mode names the session advertised and its last mode report, with the
        # ``mode`` option's value then, for the mode-change notice (``acp.harness_notices``).
        self._harness_mode_names: dict[str, str] = {}
        self._harness_mode: tuple[str, str | None] | None = None
        # The session's background tasks and Workflow runs (``acp.raw_sdk_tasks``).
        self._raw_sdk = RawSdkState()
        # The launch MCP config file this spawn wrote, removed once the session
        # exists (``acp.harness.copilot``, ``acp.harness.strands``).
        self._copilot_mcp_config_path = ""
        # Length of the notification buffer when the routing write answered: the
        # config reports below it were superseded by that answer.
        self._routing_answer_floor = 0
        # Mode reports the start's drain read, and the config reports naming another
        # session it did not store, kept for the drift check after it.
        self._drain_mode_reports: list = []
        # Every server name that handoff carried (the member mounts AND the pooled
        # stubs), which is what a pi MCP tool title is spelled after.
        self._pi_mcp_server_names: tuple[str, ...] = ()
        # ``(server, reason code)`` for each server that handoff left out while the
        # wire array still names it, recorded by ``_begin_session_report``.
        self._pi_mcp_refused: tuple[tuple[str, str], ...] = ()
        # The ``(server, tool)`` pairs switched off for this session, read with the
        # array: the pi handoff hides each one (``pi_mcp_handoff_payload``).
        self._pi_switched_off_tools: frozenset[tuple[str, str]] = frozenset()
        # Set by the MiMo Code launch once its routing is read back: a shell call
        # that completes without Crew having been asked about it stops the harness,
        # because that harness's own loopback listener can switch it to auto-allow
        # mid-session (``acp.harness.mimocode``).
        self._unasked_shell_tripwire = False
        # toolCallIds the gate extension asked about in this session, read off the
        # envelopes; a completed tool call not in it is a call the gate never saw.
        self._pi_gate_asked_ids: set[str] = set()
        # request id -> toolCallId for every envelope the gate asked about, so a
        # reject answered by request id can name the call it denied; and the set
        # of denied calls, which must never reach ``completed``.
        self._pi_gate_request_tool: dict[str, str] = {}
        self._pi_gate_denied_ids: set[str] = set()
        # Google Antigravity's asked new-file prompts (prompt id -> path) and the
        # step each one vouches for (step id -> prompt id); acp.antigravity_new_file_ask.
        self._antigravity_new_file_prompts: dict[str, str] = {}
        self._antigravity_new_file_steps: dict[str, str] = {}
        # Google Antigravity only: allowed toolCallIds it reported ``failed`` while
        # the call may still be running; each vouches for one later ``completed``.
        self._pi_gate_flushed_ids: set[str] = set()
        # MiMo Code only: the finished calls it may report again.
        self._mimocode_repeats = RepeatedResults()
        self._session_key = session_key
        # Set by ``runtime_ownership.acquire_session_lease`` once the gateway
        # registers this client's session: the one tenant of its own process,
        # where a runtime-backed session would take a lease instead.
        self._registered_session = False
        # The clock ``stream_events`` times a turn's start with. A test hands this
        # one object a fake; the module's ``time`` stays the shared binding.
        self._turn_clock: Callable[[], float] = time.monotonic
        # When set, this client emits a per-tool-call SEL audit from the ACP
        # dispatch loop. Used by worker-pool clients (e.g. the knowledge llm_pool)
        # that have no external audit loop. Left None for
        # chat / subagent clients, which already audit via chat_runner /
        # SubagentManager, so they never double-log.
        self._audit_source = audit_source
        self._channel_id = channel_id
        self._extra_env = extra_env or {}
        # ``agent.env`` for the spawn in progress; see _agent_env_for_spawn.
        self._agent_env_snapshot: dict[str, str] | None = None
        # MCP gateway overlay: when set, the broker stubs in its rewritten specs
        # are injected into this session at ACP session/new, where they outrank
        # the same-named entries in the agent spec. Nothing is written to the
        # user's project or to ~/.kiro/agents. None = pooling off.
        # Broker requests carry the owning session through ordinary transport
        # authentication; member memory uses that session's execution record.
        self._mcp_gateway_overlay = str(mcp_gateway_overlay) if mcp_gateway_overlay else None
        self._mcp_gateway_socket = str(mcp_gateway_socket) if mcp_gateway_socket else None
        # Token this client's injected broker-stub entries carry, so gatewayd can
        # tell this session's stub connections from those of another session on
        # the same runtime PID (``mcp_gateway.claim.mint_stub_session_token``).
        # Minted once per client: one client drives one child process serving one
        # session at a time, and a warm-pool ``rekey()`` re-binds the SAME token
        # to the claiming session rather than re-minting — the stub processes
        # outlive a single chat, so a fresh token would leave the live ones
        # carrying a name no claim will ever mention again. Never logged.
        self._stub_session_token = mint_stub_session_token()
        self._sandbox_cleanup: str | None = None
        self._bound_workspace_fd: int | None = None
        self._spawn_work_dir = str(self._work_dir)
        self._process: asyncio.subprocess.Process | None = None
        self._pid: int | None = None
        self._kill_sent: tuple[int, str] | None = None  # (signal, reason) we last sent
        # The root's process-start identity, read once at spawn and handed to
        # both the session-file tracker and the identity-bound retirement in
        # _reset_state, so the line written and the line later compared are one
        # read of the identity rather than two (see session_pid._pid_start_token).
        self._spawn_start_token: str | None = None
        # False until shutdown confirms both the root's exit and every tracked
        # descendant's exit. A work-directory reclaim reads this fail-closed
        # verdict after shutdown.
        self._process_tree_confirmed_dead = False
        # True from this client's first spawn on (``client_start``): a client that
        # never launched a process has nothing a close could leave running.
        self._spawned = False
        # The PIDs the last reset could not show gone (``client_lifecycle._reset_state``).
        self._unreaped_pids: tuple[int, ...] = ()
        # The Windows tree cleanup a reset left pending, retired once drained.
        self._windows_cleanup_receipt: object | None = None
        self._start_time: str | None = None  # start identity for PID-recycle detection
        # Names THIS spawn of the child, not the session it serves: a resume
        # re-uses the session id on a brand-new process (see ensure_ready's
        # session/load path), so the session id cannot distinguish the process
        # that minted a resource from a successor that cannot honor it. Fresh
        # per spawn, cleared with the process. See ``process_instance``.
        self._process_instance: str = ""
        # The shell commands the harness runs in sessions of their own, as
        # ``pid -> start id``, the scan that records them at a tool frame, its
        # wake, and the one pass that ends them (``client_tool_commands``).
        self._tool_commands: dict[int, str] = {}
        self._tool_command_scan: asyncio.Task[None] | None = None
        self._tool_command_wake: asyncio.Event | None = None
        self._tool_command_end: asyncio.Task[list[int]] | None = None
        # The scope unit systemd received for this spawn (``kirocrew-cl-<instance>``),
        # empty when no scope was created. Cleared with the process.
        self._scope_unit: str = ""
        self._session_id: str | None = None
        self._next_id = 1
        self._buffer: deque[JsonRpcMessage] = deque(maxlen=100)
        self._mcp_notifications: list[JsonRpcMessage] = []
        # What THIS session's MCP servers reported at init. The frames arrive
        # during _drain_notifications; reducing them to one log line and dropping
        # them would leave a session that started without a server unable to say
        # so. Read via mcp_session_report().
        self._mcp_report = McpSessionReport()
        #: Index into ``_mcp_notifications`` below which frames belong to a PRIOR
        #: session attempt and must not reach the report. See
        #: ``_begin_session_report``.
        self._mcp_report_frame_floor = 0
        #: The array the last session attempt sent, and when, for the session-open
        #: mount check. Set by ``_begin_session_report``; see ``_start_mount_check``.
        self._mcp_mount_servers: list[Any] = []
        self._mcp_mount_opened_at: float | None = None
        #: Elements the last array build left out as unstartable, recorded on the
        #: report by ``_begin_session_report``. See ``_prune_unstartable_mcp``.
        self._mcp_pruned: tuple[PrunedServer, ...] = ()
        #: Names of the servers this attempt pruned, set by ``_begin_session_report``.
        #: The ref guard counts them as configured: each is already on the report as
        #: failed, and calling it unconfigured too would point at the projection.
        self._mcp_pruned_names: tuple[str, ...] = ()
        #: How many pruned servers the last array build had past
        #: ``MCP_REPORT_BUCKET_CAP``; counted on the report, never listed.
        self._mcp_pruned_omitted = 0
        #: Servers the spec writer dropped from this session's spec because their
        #: command was not found, read with the spec snapshot at spawn
        #: (``mcp_prune.spec_dropped_servers``). Recorded as failed on every
        #: attempt's report, beside the pruned ones.
        self._mcp_spec_dropped: tuple[PrunedServer, ...] = ()
        #: Servers a launch harness left out of its launch file, with why
        #: (Strands on Windows: ``strands.windows_mcp_split``). Set by each launch and
        #: read, not consumed, by every attempt's report, so a load that falls back
        #: to new still names them.
        self._mcp_launch_left_out: tuple[PrunedServer, ...] = ()
        #: The MCP array a harness was given at LAUNCH rather than on the wire, or
        #: ``None`` when the wire array is the whole set. Strands' Python-project
        #: mode refuses a non-empty ``session/new`` array, so its servers ride the
        #: ``--mcp-config`` file; the session report and the unresolved-ref guard
        #: read this instead of the empty wire array. Set by the Strands adapter
        #: (``acp/harness/strands.py``) at each spawn.
        self._launch_mcp_servers: list[Any] | None = None
        # Set by a dashboard MCP write on a relaunch-reload harness; applied before
        # the next prompt (``acp/relaunch_reload.py``).
        self._mcp_relaunch_pending = False
        # A session id a relaunch could not reopen; turns are refused until a
        # replacement serves it (``acp/relaunch_reload.py``).
        self._relaunch_owed_session = ""
        # MCP OAuth requests collected during session init from
        # `_kiro.dev/mcp/oauth_request` notifications. Drained by callers via
        # `pop_pending_oauth_requests()` after `ensure_ready()` so the UI can
        # surface an Authorize button to the user. Each entry: {"serverName", "oauthUrl"}.
        self._pending_oauth_requests: list[dict[str, str]] = []
        # Server names already surfaced to the UI in this ACP session — kiro-cli
        # may emit `_kiro.dev/mcp/oauth_request` multiple times per server (e.g.
        # once per probe attempt). Dedupe so the user sees one banner per server.
        self._oauth_emitted_servers: set[str] = set()
        self._cancelled = False
        self._cancel_ts: float = 0.0
        # Cooperative-cancel read-grace for the CURRENT cancel. Defaults to the
        # module floor but is raised to the caller's ack budget by
        # cancel_session() so a configured soft_stop_budget_secs > 10 actually
        # extends the window instead of being silently capped (the read loop
        # would otherwise abort the turn at 10s while the soft waiter blocked
        # the full budget, then hard-kill — losing the session).
        self._cancel_grace_secs: float = _CANCEL_GRACE_SECS
        self._resume_session_id: str | None = None
        # (source session id, fork-point message id) for the next ensure_ready().
        self._fork_request: tuple[str, str] | None = None
        self._resumed = False
        self._can_load_session = False
        # promptCapabilities.image from the initialize response. Fails closed:
        # until a handshake says yes, no image block is sent.
        self._agent_accepts_image = False
        # agentInfo.version from the initialize response — the version the
        # spawned process runs, not the file on disk. "" until the handshake.
        self._agent_version = ""
        # Whether ``_agent_version`` has been read off a handshake at all, so an
        # adapter that reported NO version is told apart from one not yet asked.
        self._agent_version_read = False
        # Models advertised by the backend in the session/new (or session/load)
        # response. claude-agent-acp returns the real versioned Claude list
        # (Opus 4.8/4.7, Sonnet 4.6, …); kiro-cli returns its own. Captured so
        # the dashboard model dropdown reflects what the backend actually
        # offers rather than a hardcoded guess. Each entry: {modelId, name,
        # description}.
        self._available_models: list[dict[str, str]] = []
        # When that snapshot was captured (monotonic) and whether a live re-probe
        # confirmed it. A ``session/new`` answer is one unconfirmed reading taken
        # inside the startup race where an entitlement lookup can answer the
        # free-tier default; only :meth:`refresh_available_models` confirms it.
        self._available_models_captured_at: float = 0.0
        self._available_models_probe_confirmed: bool = False
        # Set by _capture_available_models (claude only) when the discovered ids
        # changed the cross-session provider-model cache, signalling the async
        # init path to offload a disk persist. Reset to False after each persist.
        self._advertised_models_changed: bool = False
        # Mode ids the backend advertised at session init (session/new|load
        # `modes.availableModes`). Empty when the backend omits `modes` (older
        # kiro-cli / offline fake) — the set_mode guard treats empty as "attempt"
        # for backward compatibility. Populated by _store_session_config.
        self._available_mode_ids: list[str] = []
        # Whether the backend advertised a `modes` list at all (even an empty
        # one). Distinguishes "unknown, attempt for backward compat" (False)
        # from "advertised zero/some modes, honor the list" (True) so an
        # explicitly-empty availableModes fails closed rather than attempting.
        self._modes_advertised: bool = False
        # Model kiro-cli/claude-agent-acp actually resolved to (may differ
        # from self._model when that's the "auto" sentinel). It keys the lookup of
        # the context window when usage_update isn't sent (see _track_metadata).
        self._resolved_model_id: str | None = None
        # Keeps _model / _resolved_model_id in step with a fallback the ENGINE
        # made mid-turn (acp/engine_fallback.py).
        self._engine_fallback = EngineFallbackTracker()
        # The model a ``_kiro.dev/agent/switched`` frame says the session now
        # runs, waiting to be judged by ``_judge_activated_model`` before the next
        # prompt. ``""`` = nothing to judge. See ``_note_agent_switched``.
        self._activated_model: str = ""
        # True from the start path's ``session/set_mode`` until the first
        # agent/switched frame after it, and whether a ``session/set_model``
        # went out in between (that later write is what the session runs).
        self._mode_frame_awaited: bool = False
        self._mode_frame_superseded: bool = False
        # Model the backend last substituted to via the -32603 admin-tier policy
        # advisory ("Using X instead"). Set by _wait_for_response when it sees the
        # advisory; consumed by the session/new path to re-issue creation on the
        # model the gateway will actually serve (the advisory carries no
        # sessionId, so the first attempt creates nothing). None = no substitution.
        self._last_substitution_model: str | None = None
        # The pinned model a startup config-option push was refused on, or a
        # startup pin kiro withheld because the account does not serve it, or
        # ``""``. Neither raises: the session stays on the backend default.
        # Callers that bill or label a turn by the pin read this to learn the
        # pin never ran.
        self.model_pin_refused: str = ""
        # The pin a launch that takes its model as an argument left off the command
        # line, as another harness's model, or ``""``. Set by each Strands launch.
        self.model_pin_scoped_out: str = ""
        # The bare model a ``<model>[<effort>]`` pin landed as when its effort
        # half was refused, or ``""``. Set by ``_push_model_via_effort_split``.
        self.model_pin_partial: str = ""
        self._child_pids: dict[int, ChildRecord] = {}  # pid → (start_time, basename)
        # Claude Code's native subagents (``client_native_children``): the child ids
        # this session has seen, bounded by NATIVE_CHILD_ROSTER_CAP with the overflow
        # counted, one card row per id, the Agent call each delegation came from,
        # and the ids listed this turn, in arrival order.
        self._native_child_sids: set[str] = set()
        self._native_child_overflow = 0
        self._native_child_rows: dict[str, dict[str, Any]] = {}
        self._native_child_by_tool_use: dict[str, str] = {}
        self._native_child_turn: dict[str, None] = {}
        # The tracked children whose last report granted ``capabilities.cancel``,
        # and this turn's permission and elicitation request ids each child asked.
        self._native_child_cancellable: set[str] = set()
        self._native_child_requests: dict[str, str] = {}
        # One ``StreamRedactor`` per native child whose text is streaming, keyed by
        # its tracked id (so bounded by the same cap), flushed and dropped when the
        # roster reports the child done or failed (``client_turn``).
        self._native_child_redactors: dict[str, Any] = {}
        self.last_prompt_stats = AcpPromptStats()
        # Credits kiro reported while no turn was running (a compaction waited
        # on between turns), held for the next turn's bill; see _track_metadata.
        self._between_turn_credits = 0.0
        self._tool_call_inputs: dict[str, str] = {}
        # Same-key provenance for the redacted display cache.  No removed bytes
        # are retained here; approval surfaces only need to know that the value
        # they received was not the complete command the provider requested.
        self._tool_call_input_redacted: dict[str, bool] = {}
        # Map toolCallId → is_shell, cached from the tool_call notification so
        # the later permission_request event (which carries no kind) can inherit
        # the canonical shell signal. Mirrors _tool_call_inputs lifecycle.
        self._tool_call_is_shell: dict[str, bool] = {}
        # Map toolCallId → "no channel classified this call". A tool_call frame
        # answers the question "is this a command?" through an ACP ``kind`` or
        # through a harness ``_meta`` channel; a frame carrying NEITHER leaves the
        # command gates with nothing to check, and the permission request that
        # follows carries no kind of its own. Remembered here so that request can
        # be refused rather than answered blind. Mirrors _tool_call_is_shell's
        # lifecycle.
        self._tool_call_unclassified: dict[str, bool] = {}
        # Skill bodies this session's tool calls read directly, credited to the
        # usage ledger once each read completes. Shared with AcpSessionHandle so
        # the credit does not depend on the transport. Mirrors
        # _tool_call_is_shell's lifecycle.
        self._skill_reads = SkillReadTracker()
        # Map toolCallId → trusted MCP server name (_meta.kiro.mcpServerName),
        # cached from the tool_call notification so the later permission_request
        # event (which carries no _meta) can inherit it — the signal the
        # app-own-server auto-approve keys on. Mirrors _tool_call_is_shell.
        self._tool_call_mcp_server: dict[str, str] = {}
        # Map toolCallId → trusted tool name (_meta.kiro.toolName), cached like
        # _tool_call_mcp_server so the permission_request event can rebuild the
        # canonical mcp__<server>__<tool> for per-tool governance in the
        # app-own-server auto-approve.
        self._tool_call_tool_name: dict[str, str] = {}
        # toolCallId -> the tool's own name its tool_call frame stated, for the
        # permission event's harness_tool_id (see _dispatch.harness_tool_name).
        self._tool_call_harness_tool_name: dict[str, str] = {}
        # toolCallId -> True when the tool_call frame PRESENTED an MCP identity half
        # the name bound refused (``mcp_identity_unreadable``); the permission
        # request is then refused in ``_handle_permission`` rather than judged
        # under the empty name. Mirrors AcpSessionHandle._tool_call_identity_unreadable.
        self._tool_call_identity_unreadable: dict[str, bool] = {}
        # Structured raw tool params (rawInput dict) keyed by toolCallId, cached
        # from the ToolCall notification so the later request_permission event —
        # which carries only a truncated title — can recover the real path/url
        # the governance gate needs (filesystem.write / network.egress scopes).
        self._tool_call_params: dict[str, dict] = {}
        # toolCallId -> path named by the tool_call's diff content block, so the
        # permission event can carry diff_path for the edit gate when the params
        # themselves carry no path key. Mirrors AcpSessionHandle's cache.
        self._tool_call_diff_path: dict[str, str] = {}
        # Copilot CLI tool_call ids whose title more than one placed MCP server could
        # have produced; their permission request is refused.
        self._copilot_ambiguous_mcp_calls: set[str] = set()
        # Copilot CLI kind-``other`` tool_call titles no placed server name matched.
        self._copilot_unmatched_titles: dict[str, str] = {}
        # Map JSON-RPC request id → {"once": optionId, "always": optionId} so
        # the host can echo back the exact optionIds the agent advertised.
        # kiro-cli uses "allow_once"/"allow_always"; claude-agent-acp uses
        # "allow"/"allow_always". Falling back to OPTION_ALLOW_ONCE causes
        # claude-agent-acp to reject the response.
        self._permission_options: dict[str | int, dict[str, str]] = {}
        # Request id -> the permission event built for it, so approve_tool can
        # put the request through the security floor (``permission_floor``)
        # whichever consumer answers it.
        self._permission_gate_events: dict[str | int, AcpEvent] = {}
        # Consumers that can put an MCP elicitation to a person opt IN; for
        # everyone else the client declines the request itself before it
        # would be yielded (see client_elicitation). Request id -> the parsed
        # ask, for every elicitation yielded and not yet answered.
        self.accepts_elicitation: bool = False
        self._pending_elicitations: dict[str | int, ElicitationRequest] = {}
        self._stderr_lines: deque[str] = deque(maxlen=20)
        # When and what the newest stderr line was that classify_provider_error
        # calls retryable; the stale-turn cutoff ends a turn with it.
        self._retryable_stderr_line: tuple[float, str] | None = None
        # Latched on this process's FIRST non-thinking text chunk, tool call or
        # tool result, cleared with the rest of the process state on respawn:
        # the registration-throttle death classification is refused once work
        # has been observed, so the transient verdict it hands the retry
        # ladders can only ever license replaying a turn that provably did
        # nothing. Per PROCESS (this client owns exactly one), matching the
        # ring the evidence is read from.
        self._prompt_or_tool_seen = False
        # Set by ``_spawn`` from the wrapped argv; only meaningful once a child
        # has been spawned. False before that, which is also the safe default for
        # the classifier: a spawn that never reached the wrap cannot have been
        # refused by it.
        self._sandbox_wrapped_by_crew: bool = False
        # The mask set this spawn asked for, so a trusted corroboration run can
        # exercise the same mounts rather than a weaker profile.
        self._sandbox_hidden_dirs: tuple[str, ...] = ()
        # The folders this spawn handed its wrap as its own (project, scratch).
        self._spawn_write_dirs: tuple[str, ...] = ()  # set by the launch tail
        self._spawn_sandbox_tier = ""  # set by the launch tail
        self._applied_sandbox_tier = ""  # set by the launch tail
        self._ssh_auth_sock_forwarded = False  # set by the launch tail
        self._child_env_names: frozenset[str] = frozenset()  # set by the launch tail
        self._jsonl_pos: int = 0  # track read position in session JSONL for tool results
        self._stderr_task: asyncio.Task | None = None  # type: ignore[type-arg]
        # On platform_compat.awake_now(), the clock of every idle window that reads it.
        self._last_activity: float = platform_compat.awake_now()
        # Set when a request write stalls (``_write_request_bounded``): the child
        # stopped reading stdin and may still read a buffered frame. The client
        # then reads as neither responsive nor mid-turn, and the next
        # ``ensure_ready`` kills it before spawning a replacement, so no new
        # prompt is ever appended behind the stalled one.
        self._stdin_stalled = False
        # Idle == done. An idle client (spawned, no prompt sent yet) must read
        # as NOT in a turn: has_active_turn() is the 409 turn_in_flight gate
        # on set-model / set-agent, so an unset Event on a live warm process
        # blocks the user until a real turn's finally runs. Every prompt
        # entry clear()s this before sending, so a real turn still reads active.
        self._turn_done: asyncio.Event = asyncio.Event()
        self._turn_done.set()
        # goose steer bookkeeping (``_steer_via_request``): the running prompt's
        # announced run id, steer requests awaiting their answer by request id,
        # and accepted steers awaiting their echo by goose ``messageId``.
        self._active_run_id: str | None = None
        self._steer_answers: dict[int, tuple[asyncio.Future[str], str]] = {}
        self._steers_awaiting_echo: dict[str, str] = {}
        # Steers sent as a second ``session/prompt``
        # (``ACP_BACKENDS_STEER_CONCURRENT_PROMPT``): the running prompt turn's own
        # record, and the earlier steers on this process never answered, which the
        # next prompt cancels before it is written (``_settle_orphan_steers``).
        self._steer_turn: _ConcurrentSteerTurn | None = None
        self._orphan_steers: set[int] = set()
        self._orphan_steers_process: Any = None
        # From the write of a prompt until its answer is read; an error is no answer.
        self.prompt_unanswered = False
        self._turn_permission_denied = False
        # Serializes whole read turns on this client's single stdout StreamReader.
        # An asyncio StreamReader permits exactly ONE waiting reader; the shared
        # `_bg` session is streamed by ~8 callers and the per-session Semaphore(1)
        # does not cover abnormal-exit overlap (a turn dying mid-readline leaves a
        # parked read the next caller collides with -> "readuntil() called while
        # another coroutine is already waiting"). Acquired at the top of
        # _prompt_loop, released in its finally.
        #
        # Finalization caveat: a consumer that `return`s on "complete" without
        # exhausting _prompt_loop leaves the async-gen SUSPENDED; CPython runs
        # its finally via a *deferred* scheduled athrow (next loop tick), not at
        # the consumer's return. So the lock releases promptly on a live loop but
        # NOT synchronously. send_message_stream wraps the loop in `aclosing(...)`
        # to force deterministic release on its hot path; the other consumers
        # rely on the next-tick finalization.
        #
        # Coverage caveat: this lock only covers reads inside _prompt_loop.
        # _read_message also has callers OUTSIDE the loop (_wait_for_response
        # during init, wait_for_compaction). Those run in distinct lifecycle
        # phases that do not overlap a streaming _bg turn, so they are not
        # serialized here; if that ever changes, the readuntil race could recur.
        self._turn_lock: asyncio.Lock = asyncio.Lock()
        self._stale_eligible: bool = False  # set by _dispatch_events after text chunks
        self._stale_idle_secs: float | None = None
        # Set when a tool_call is yielded, cleared when the tool resolves
        # (tool_call_update result) or the turn starts/completes.  NOT cleared
        # on arbitrary inbound frames — that would disarm the watchdog after a
        # single progress frame.  Gates the _TOOL_STALL_TIMEOUT watchdog so a
        # dispatched-but-never-resolved tool can't hang the whole turn.
        self._tool_dispatched: bool = False
        # The open calls' ids, bounded like the session handle's attribution
        # map (``_dispatch.InFlightIdSet``: the shared key and count bound, the
        # oldest evicted first, evictions counted). After an eviction the set
        # answers ``possibly_open`` until the turn resets, so the tool-stall
        # clock (``_TOOL_STALL_TIMEOUT``) stays armed and the stale clock
        # disarmed for a call whose row was dropped but may still be running.
        self._active_tool_calls = InFlightIdSet()
        # The current parallel tool batch, for the opt-in batch write guard
        # that ``approve_tool`` consults (``acp.batch_guard``).
        self._batch_window = batch_guard.BatchWindow(gated=True)
        # Armed by _handle_compaction_status on a `failed` status and cleared at
        # turn start: gates the _COMPACTION_FAILED_TURN_BUDGET check in
        # _prompt_loop. _compaction_failed_turn records that the check fired, so
        # _dispatch_events ends the turn with the compaction stop reason instead
        # of the generic timeout error.
        self._compaction_failed_at: float | None = None
        # Retryability of the LAST failed compaction, read by the dashboard's
        # STOP_REASON_COMPACTION_FAILED branch to decide between re-queuing the
        # abandoned message and giving up. Public (no leading underscore)
        # because that consumer reaches it through getattr on whichever of the
        # two client classes is serving the slot. Only the VERDICT is carried:
        # the reason text reaches the chat row through the compaction-status
        # event title and the server log through the WARNING each arming site
        # already emits, so forwarding it as well would widen the provider
        # contract for no reader.
        self.last_compaction_transient: bool = False
        self._compaction_failed_turn: bool = False
        # The codex twin of the flag above. It guards TWO directions, and the
        # second is why it is read on the way in as well as at turn end. A loaded
        # session replays a past compaction as a ``tool_call`` that is already
        # ``completed``, so only a terminal following a ``started`` seen in THIS
        # turn describes work this turn did. And a compaction that ERRORS reports
        # nothing at all -- codex-acp's ``runCompact`` never resolves, so the
        # ``session/prompt`` request goes unanswered -- which leaves this armed
        # for ``_settle_codex_compaction`` to close out at the turn's terminal.
        self._codex_compaction_pending: bool | str = False
        # Native ``compaction_update`` lifecycle per id: duplicate terminals and
        # late starts are dropped against it. Lives as long as the client.
        self._native_compaction_states = NativeCompactionStates()
        # What each native compaction in flight streamed (``acp.compaction_summary``).
        self._compaction_summaries = CompactionSummaries()
        # When this session's harness last launched work that outlives the
        # prompt (a backgrounded command, a Workflow). Never reset per turn: a
        # turn ending says nothing about whether that work has finished, and
        # this client reads its pipe only while a call is waiting, so the
        # harness's eventual report of it is not seen until the next prompt.
        self._background_launches = BackgroundLaunchRecord()
        # Liveness oracle for the stale-turn gate: before ending a silent turn
        # at _STALE_TURN_TIMEOUT, consult /proc evidence so a backend that is
        # provably working (CPU/IO movement in the subprocess subtree) is not
        # reaped. Mirrors the kiro shared-runtime path (AcpSessionHandle), which
        # already defers on a WORKING verdict instead of a blunt wall-clock.
        self._liveness_oracle = LivenessOracle()
        # Keep the executor future, not an await-scoped flag: wait_for can time
        # out while the underlying thread continues its /proc walk. A pending
        # future prevents silent-read polling from stacking blocked workers.
        self._consult_future: asyncio.Future[tuple[str, str]] | None = None
        # Record every observed tool_call (id -> (title, kind)) so the
        # PostToolUse hook fire can recover the tool_name from the result's
        # tool_call_id — the RESULT event carries no title. See
        # _maybe_fire_post_tool_hooks.
        self._observed_tool_calls: dict[str, tuple[str, str]] = {}
        # And the ``tool_input`` each one's PreToolUse fire got, for its PostToolUse.
        self._observed_tool_inputs: dict[str, dict | None] = {}
        # This turn's tool-call ids whose SEL record is settled: the call asked the
        # host (its consumer writes the record) or the unasked-call audit wrote it.
        # See _maybe_audit_unasked_tool_call.
        self._sel_settled_tool_calls: set[str] = set()
        self._last_stop_reason: str = ""
        # The pictures this client's current session already holds (see
        # AcpSessionHandle), only on a harness whose compaction this client
        # sees; and the request id of the prompt whose inlined pictures are
        # staged, with that prompt's staging: only that prompt's answer commits them.
        self._sent_images: SentImageLedger | None = (
            SentImageLedger() if acp_backend in ACP_BACKENDS_SENT_IMAGE_RECORD else None
        )
        self._sent_images_req: int | None = None
        self._sent_images_staged: StagedImages | None = None
        # Dynamic config from ACP session/new response and config_option_update notifications.
        # Only the effort configOptions are consumed (model lists come from
        # _capture_available_models, which parses the real dict-shaped `models`).
        self._acp_config_options: list[dict] = []

    @property
    def backend(self) -> str:
        """ACP backend identifier (e.g. ACP_BACKEND_CLAUDE for claude-agent-acp)."""
        return getattr(self, "_acp_backend", "")

    @property
    def agent_version(self) -> str:
        """``agentInfo.version`` reported at ``initialize`` (``""`` until then).

        The version this process RUNS — see :attr:`AcpRuntime.agent_version`.
        """
        return getattr(self, "_agent_version", "")

    @property
    def initialize_result(self) -> dict:
        """The agent's ``initialize`` result (``{}`` until then)."""
        return getattr(self, "_initialize_result", {})

    @property
    def spec_zero_tools(self) -> bool:
        """True once this session's CONSUMED projection confirms the spec's ``"tools": []``.

        Set from :attr:`_spec_zero_tools`, which only becomes True after the session's
        projection has been parsed and reports the agent spec actually in force declares
        an empty tool list, so :meth:`_deny_zero_tools` refuses every permission request
        the session raises. The projection is the mirror's, or for a mirror-less host
        whose array Crew composes (pi) the parse :meth:`_mirrorless_member_mounts`
        reads. Stays False for the lifetime of a session whose spec is missing,
        malformed, or shadowed by another one, and always False on kiro-cli, where the
        harness itself reads the spec and enforces the ban natively rather than through
        this client.
        """
        return self._spec_zero_tools

    # Compose an ``AcpClient`` session's ``mcpServers`` array: ``kiro_crew.acp.client_mcp_array``.
    authored_spec_declares_zero_tools = _client_mcp_array.authored_spec_declares_zero_tools
    effective_spec_declares_zero_tools = _client_mcp_array.effective_spec_declares_zero_tools
    _pooled_mcp_servers = _client_mcp_array._pooled_mcp_servers
    _resolve_session_mcp_servers = _client_mcp_array._resolve_session_mcp_servers
    _mirrorless_member_mounts = _client_mcp_array._mirrorless_member_mounts
    _broker_only_spec_mounts = _client_mcp_array._broker_only_spec_mounts
    _pooled_broker_stubs = _client_mcp_array._pooled_broker_stubs
    _append_member_dispatch_server = _client_mcp_array._append_member_dispatch_server
    _member_mount_withheld = _client_mcp_array._member_mount_withheld
    _append_member_panel_server = _client_mcp_array._append_member_panel_server
    _withhold_is_the_only_deny_channel = _client_mcp_array._withhold_is_the_only_deny_channel
    _read_mcp_ref_spec = _client_mcp_array._read_mcp_ref_spec
    _guard_unresolved_mcp_refs = _client_mcp_array._guard_unresolved_mcp_refs
    _session_mcp_servers = _client_mcp_array._session_mcp_servers
    _mimocode_session_mcp_servers = _client_mcp_array._mimocode_session_mcp_servers
    _copilot_session_mcp_servers = _client_mcp_array._copilot_session_mcp_servers
    _antigravity_session_mcp_servers = _client_mcp_array._antigravity_session_mcp_servers
    _pi_session_mcp_servers = _client_mcp_array._pi_session_mcp_servers
    _republish_pi_mcp_handoff = _client_mcp_array._republish_pi_mcp_handoff
    _claim_stubs_before_session = _client_mcp_array._claim_stubs_before_session
    _discard_pi_mcp_handoff = _client_mcp_array._discard_pi_mcp_handoff
    _discard_copilot_mcp_config = _client_mcp_array._discard_copilot_mcp_config
    _invalidate_session_mcp_projection = _client_mcp_array._invalidate_session_mcp_projection
    _prepare_session_mcp = _client_mcp_array._prepare_session_mcp
    _mcp_timeout_progress = _client_mcp_array._mcp_timeout_progress
    pop_pending_oauth_requests = _client_mcp_array.pop_pending_oauth_requests
    _begin_session_report = _client_mcp_array._begin_session_report
    _start_mount_check = _client_mcp_array._start_mount_check
    _prune_unstartable_mcp = _client_mcp_array._prune_unstartable_mcp
    mcp_session_report = _client_mcp_array.mcp_session_report
    wait_for_declared_mcp = _client_mcp_array.wait_for_declared_mcp
    _placed_mcp_server_names = _client_mcp_array._placed_mcp_server_names
    _harness_mcp_server_names = _client_mcp_array._harness_mcp_server_names

    @property
    def _enforces_zero_tool_ban(self) -> bool:
        """True when the spec's ``"tools": []`` is refused at the permission request.

        Needs both facts: the session's spec declares the empty list, and the backend
        honours it as a ban on native tools too. A backend that does not honour it
        leaves the refusal unreached on some paths, so it is not applied at the sites
        that do run.
        """
        return self._spec_zero_tools and capabilities_for(self.backend).honors_zero_tool_ban

    @property
    def _judges_permission_requests(self) -> bool:
        """True when a permission request on this session is JUDGED before it is answered.

        Two facts make an answering site build the full event and consult the provenance
        caches instead of approving on the frame alone: a spec deny set (a switched-off
        tool must be refused wherever it asks), and membership in
        ``ACP_BACKENDS_META_IDENTITY`` (the harness publishes a tool identity on every
        frame, and a frame that carries none, or one naming a server Crew never mounted,
        is refused). The second is a fact about the channel, not about the deny set: the
        goose projection carries an empty deny set by ruling, so a refusal that waited
        for one would never run on a goose session at all. Everywhere else the sites keep
        their prior behaviour byte for byte.

        A third fact judges too: :attr:`_enforces_zero_tool_ban`, the agent's own
        ``"tools": []`` on a backend that honours it. It is not folded into the
        deny-set check above because it answers a broader question -- every request,
        MCP or native -- and a spec with no MCP servers to deny at all (the ordinary
        case for a zero-tool agent) would otherwise leave ``_spec_denied_tools`` empty
        and this property False, which is exactly the auto-approve path the zero-tool
        ban exists to close.

        Copilot CLI judges too: it publishes no identity channel, so its MCP identity is
        recovered from the ``tool_call`` frame, which only the full extractor reads, and
        a call whose identity cannot be established is refused on every answering site,
        the auto-approve one included.
        """
        return (
            bool(self._spec_denied_tools)
            or self._enforces_zero_tool_ban
            or self.backend in ACP_BACKENDS_META_IDENTITY
            or self._is_copilot
        )

    @property
    def _is_antigravity(self) -> bool:
        return self.backend == ACP_BACKEND_ANTIGRAVITY

    @property
    def _is_mimocode(self) -> bool:
        return self.backend == ACP_BACKEND_MIMOCODE

    @property
    def _is_pi(self) -> bool:
        return self.backend == ACP_BACKEND_PI

    @property
    def _is_copilot(self) -> bool:
        return self.backend == ACP_BACKEND_COPILOT

    @property
    def _is_strands(self) -> bool:
        return self.backend == ACP_BACKEND_STRANDS

    @property
    def _model_registry_namespace(self) -> str:
        """The model_registry namespace key for this backend (``claude_code`` /
        ``acp``). A registry index selector, NOT a provider-identity check — see
        agent_sdk.provider_identity note 3. Callers fold the wire model id and
        seed the allowlist against the right index for whichever backend is a
        member of ``ACP_BACKENDS_ADVERTISED_MODEL_SELECTION``."""
        return model_registry_namespace(self.backend)

    @property
    def _uses_advertised_model_selection(self) -> bool:
        """True when this backend sources its wire model id / seed from the
        provider's advertised list (see ``ACP_BACKENDS_ADVERTISED_MODEL_SELECTION``)."""
        return self.backend in ACP_BACKENDS_ADVERTISED_MODEL_SELECTION

    #: True on a backend that seeds (and must re-seed) a per-session settings file;
    #: the client class of such a backend sets it (``client_claude``).
    _seeds_local_settings: bool = False

    @property
    def _is_kiro(self) -> bool:
        """True when this client drives kiro-cli (the AcpClient default).

        AcpClient serves kiro-cli and the other per-session backends, so this is
        the positive spelling for sites that would otherwise test that the backend
        is not some other harness (harness-parity H5). KAS runs on AcpRuntime, not
        AcpClient, so it never reaches this property.
        """
        return self.backend == ACP_BACKEND_KIRO

    @property
    def member_dispatch_mounted(self) -> bool | None:
        """Whether this session's array carries the member session-control entry.

        ``None`` until :meth:`_append_member_dispatch_server` has composed an
        array for this client (no evidence yet); after that, the answer that
        composition gave -- False on every withhold, on a non-member session and
        on a backend outside ``ACP_BACKENDS_MEMBER_DISPATCH``.
        """
        return getattr(self, "_member_dispatch_mounted", None)

    @property
    def loads_project_memory(self) -> bool:
        """Whether this session's harness loads the project's own memory files: not
        known here, so False (the claude client overrides it)."""
        return False

    @property
    def user_memory_loaded(self) -> frozenset[str]:
        """The user's own memory files this session's harness loaded: not known here,
        so none (the claude client overrides it)."""
        return frozenset()

    @property
    def local_memory_held(self) -> bool | None:
        """Whether the session's envelope left the held ``local`` source out: not
        recorded here, so ``None`` (the claude client overrides it)."""
        return None

    # What a backend whose session contract lives in a client class of its own
    # (``client_claude``, ``client_goose``, ``client_opencode``) adds to a session. Each
    # hook here is the behaviour every other backend keeps; that class overrides it. A
    # hook the kiro-cli path calls adds no branch and no failure mode to it
    # (harness-parity H13): it was already calling the step it replaces, and the step
    # does nothing here.

    #: True on a backend that pins the starting permission mode once the session
    #: exists (``_pin_starting_mode``). Read before the await, so a session that pins
    #: nothing makes no call at all.
    _pins_starting_mode: bool = False

    #: True on a backend whose ``session/new`` and ``session/load`` answers report the
    #: permission mode the harness resolved, which Crew reads back
    #: (``_verify_session_mode``) and holds the session to mid-session
    #: (``_tripwire_session_mode``). Read before either call, so every other session
    #: makes neither.
    _reads_back_session_mode: bool = False

    #: What the completed-unasked tripwire tells the person to check when a gate
    #: extension's session ran a tool call Crew was never asked about
    #: (``_tripwire_pi_gate``): pi's adapter and pi itself here.
    _gate_tripwire_remedy: str = (
        "Start a new chat, and if it recurs check the pi-acp and pi versions: "
        "the adapter must run the command named by PI_ACP_PI_COMMAND and forward "
        "extension dialogs, and pi must honour an extension's block."
    )

    #: What the same tripwire tells the person on a session armed with
    #: ``_unasked_shell_tripwire`` instead of a gate extension. Only the advice every
    #: such harness shares; a harness that knows how its own approvals get answered
    #: or switched off names that on its own client.
    _unasked_call_tripwire_remedy: str = "Start a new chat."

    #: True on a backend that forwards the provider's tool-call id verbatim, so two
    #: calls of one turn can share an id; the harness tool name that id names is then
    #: read as unknown rather than as either call's.
    _tool_call_ids_repeat_in_turn: bool = False

    def _verify_session_mode(self, resp: dict) -> None:
        """Refuse a session whose answer *resp* reports a mode Crew does not allow.
        Reached only where ``_reads_back_session_mode`` is True."""

    async def _tripwire_session_mode(self, msg: JsonRpcMessage) -> None:
        """Stop a session that reports leaving the required mode mid-session. Reached
        only where ``_reads_back_session_mode`` is True."""

    #: True on a backend that can ask permission for a shell call before the update
    #: carrying its command (``_defer_shell_permission``). Read before the await, so
    #: every other session makes no call.
    _defers_shell_permission: bool = False

    async def _defer_shell_permission(self, msg: JsonRpcMessage, remaining: float) -> bool:
        """Re-queue the shell permission *msg* behind its command update, True when it
        did. Reached only where ``_defers_shell_permission`` is True."""
        return False

    def _refuse_harness_default_model(self) -> None:
        """Refuse a session left on a backend default Crew does not run: nothing here."""

    @property
    def _permission_surface_governed(self) -> bool:
        """Whether Crew controls this session's native permission surface through a
        settings file it seeds. Never here: this class seeds none."""
        return False

    def release_settings_seed_claim(self) -> None:
        """Hand back this client's settings-seed registrations, synchronously: it holds none."""

    def settings_withheld_cause(self) -> str:
        """Why Crew's MCP tools are withheld for want of a governed settings file: never here."""
        return ""

    def settings_withheld_reason(self, *, with_fix: bool = False) -> str:
        """Why Crew's MCP tools are withheld for want of a governed settings file: never here."""
        return ""

    async def _discard_settings_seed(self) -> None:
        """Remove the per-session settings file this session seeded: it seeded none."""

    def _reset_settings_seed_state(self) -> None:
        """Drop the in-memory settings-seed state at ``_reset_state``: there is none."""

    def _write_settings_seed(self) -> None:
        """Re-seed the per-session settings file. Reached only where
        ``_seeds_local_settings`` is True."""

    async def _reseed_after_capture(self) -> None:
        """Re-seed the per-session settings file once the model list is known: nothing to seed."""

    def _harness_session_mcp_servers(self) -> list[dict[str, Any]]:
        """The servers this backend's own session MCP array carries ahead of the shared
        entries (``_adapter_session_mcp_servers``): none here."""
        return []

    def _harness_session_meta(self, mcp_servers: list[Any]) -> dict[str, Any] | None:
        """The ``_meta`` envelope a ``session/new`` or restore sends with *mcp_servers*,
        or None for none of this backend's own (the caller's default stands)."""
        return None

    async def _retry_after_model_substitution(
        self, new_params: dict[str, Any], session_resp: dict, substitute: str
    ) -> dict:
        """Answer a ``session/new`` that came back naming *substitute* and no session.
        This class does not retry: the response stands."""
        return session_resp

    def _note_harness_adapter_version(self) -> None:
        """Record what the ``initialize`` answer says about this backend's adapter: nothing here."""

    async def _pin_starting_mode(self, resp: dict) -> None:
        """Move a session off a starting mode Crew does not allow. Reached only where
        ``_pins_starting_mode`` is True."""

    def _unasked_call_attribution(self, kind: str) -> dict[str, Any]:
        """What let a call of an ``auto`` session run without asking the host, for its
        SEL row (``_maybe_audit_unasked_tool_call``): Claude's classifier here."""
        return {"reason": "claude_auto_mode", "decided_by": "claude_classifier"}

    def _local_settings_exclusion(self) -> tuple[bool, dict[str, Any] | None]:
        """Whether this session leaves a project's settings file out of its setting
        sources, and the settings it carries inline instead: never here."""
        return False, None

    def _note_worker_builtin_tools(self, builtin_tools: tuple[str, ...] | None) -> None:
        """Keep the built-ins a worker's or a named agent's projection allows: this backend has
        no option that carries them."""

    def _worker_settings_lag(self, spec: dict[str, Any] | None) -> bool:
        """Whether this worker's settings lack a rule *spec* asks for: they cannot here."""
        return False

    def _session_excludes_local_settings(self) -> bool:
        """Whether this session runs with a project settings file left out: never here."""
        return False

    #: True on a backend whose prompt error can name only background agents' calls
    #: (``_settle_background_only``). Read before the await, so an error on any other
    #: backend makes no call.
    _ends_background_only_turns: bool = False

    async def _settle_background_only(self, msg: JsonRpcMessage) -> JsonRpcMessage | None:
        """An ``end_turn`` answer for a prompt error that names only background agents'
        calls. Reached only where ``_ends_background_only_turns`` is True."""
        return None

    def _harness_text_notice(self, chunk: str, msg: JsonRpcMessage) -> TextNotice | None:
        """The backend notice the text chunk of frame *msg* is, or None: on this class a
        text chunk is only text."""
        return None

    def _settle_harness_compaction(self, reason: str) -> AcpEvent | None:
        """Close out a text-notice compaction the turn left pending: none is, here."""
        return None

    def _reset_harness_compaction(self) -> None:
        """Forget the last turn's pending text-notice compaction: there is none."""

    def _claims_native_compaction(self, status_type: str, update: dict[str, Any]) -> bool:
        """Whether this backend records a native ``compaction_update`` as its own pending
        compaction. Not here: the shared codex-shaped record keeps it."""
        return False

    def _note_unhandled_session_update(self, kind: str) -> None:
        """A ``session/update`` kind this client does not handle: dropped silently here."""

    def _steering_adapter_floor_met(self) -> bool:
        """Whether this adapter's release takes ``_session/steering`` as this client
        sends it. None this class drives does."""
        return False

    async def _fork_session(
        self, source_sid: str, message_id: str, capabilities: dict
    ) -> str | None:
        """Fork *source_sid* at *message_id*: the new sid, or None for none. This
        class forks nothing, so the caller starts a fresh session."""
        return None

    async def confirm_member_projection(self) -> None:
        """Confirm the projection this session consumed. Blocking.

        Called from the adapter-only arm of ``_initialize_session``, so every
        session ``ensure_ready`` creates is judged before it returns, and again by
        the provider after it returns (a no-op for a session already confirmed). A
        session whose array was withheld, whose saved intent cannot be read, or whose
        saved intent is not the spec the array was built from is refused before its
        first prompt. A host that sends no array
        (kiro-cli, which receives its servers through ``--agent``) and a session with
        no saved intent are both no-ops -- and because the call sits on that arm and
        not on a step of the shared construction path, Kiro's startup gains no
        conditional, call or failure point in service of an adapter (harness-parity
        H13).

        Idempotent for the session it confirmed: a later start that re-enters on the
        same live session does not judge it again against a saved intent that may have
        moved since the session was created. State recorded by the confirmation is
        dropped with the session, so a NEW session is always judged afresh.
        """
        if not self.member_context or not self._session_id:
            return
        if self._confirmed_capability_session == self._session_id:
            return
        if (
            self.backend not in ACP_BACKENDS_MEMBER_CAPABILITIES
            or self.backend not in ACP_BACKENDS_SESSION_MCP_ARRAY
        ):
            return
        await asyncio.to_thread(self._confirm_member_projection, self._session_agent_spec)
        self._confirmed_capability_session = self._session_id

    def _confirm_member_projection(self, spec: dict[str, Any] | None) -> None:
        """Confirm the consumed projection, never a spec re-read after startup."""
        if not self.member_context:
            return
        from kiro_crew.agent_capabilities import CapabilityError
        from kiro_crew.agent_capabilities_consumed import confirm_consumed_projection

        try:
            gaps = confirm_consumed_projection(
                self._agent,
                spec,
                withheld=self._seeds_local_settings and not self._permission_surface_governed,
            )
        except CapabilityError as exc:
            raise AcpError(f"{exc.code}: saved spec projection could not be confirmed") from exc
        if gaps is None:
            return
        self._capability_projection_gaps = gaps
        self._loaded_capability_template = self._agent

    @property
    def loaded_capability_template(self) -> str:
        """Saved template whose projection was consumed by this live session."""
        if (
            self.backend in ACP_BACKENDS_MEMBER_CAPABILITIES
            and self.is_ready
            and self._is_process_alive()
        ):
            return self._loaded_capability_template
        return ""

    @property
    def capability_projection_gaps(self) -> tuple[str, ...]:
        return self._capability_projection_gaps

    @property
    def is_ready(self) -> bool:
        return self._process is not None and self._session_id is not None

    # The harness's shell commands: ``kiro_crew.acp.client_tool_commands``.
    _root_identity_holds = _client_tool_commands._root_identity_holds

    # Own an ``AcpClient`` child process after it is spawned: ``kiro_crew.acp.client_lifecycle``.
    _is_process_alive = _client_lifecycle._is_process_alive
    is_responsive = _client_lifecycle.is_responsive
    touch_activity = _client_lifecycle.touch_activity
    set_resume_session_id = _client_lifecycle.set_resume_session_id
    set_fork_request = _client_lifecycle.set_fork_request
    rekey = _client_lifecycle.rekey
    reclaim = _client_lifecycle.reclaim
    _discard_sandbox_cleanup = _client_lifecycle._discard_sandbox_cleanup
    _discard_bound_workspace = _client_lifecycle._discard_bound_workspace
    _session_work_dir = _client_lifecycle._session_work_dir
    _cleanup_failed_live_spawn = _client_lifecycle._cleanup_failed_live_spawn
    _to_thread_guarding_sandbox = _client_lifecycle._to_thread_guarding_sandbox
    _drain_stderr = _client_lifecycle._drain_stderr
    _snapshot_process_tree = _client_lifecycle._snapshot_process_tree
    refresh_process_tree = _client_lifecycle.refresh_process_tree
    _kill_process = _client_lifecycle._kill_process
    _kill_process_ending_leftovers = _client_lifecycle._kill_process_ending_leftovers
    _reset_state = _client_lifecycle._reset_state
    _classify_failed_start = _client_lifecycle._classify_failed_start
    _settle_stderr = _client_lifecycle._settle_stderr
    _sandbox_init_failure = _client_lifecycle._sandbox_init_failure
    _delegate_launch_failure = _client_lifecycle._delegate_launch_failure
    _registration_throttle_line = _client_lifecycle._registration_throttle_line
    shutdown = _client_lifecycle.shutdown
    _retire_liveness_state = _client_lifecycle._retire_liveness_state

    @property
    def work_scratch_dir(self) -> Path | None:
        """The session tree's work directory this process exposes as ``$KIROCREW_SCRATCH``.

        The inherited directory when this client was spawned into an existing
        tree, else its own allocation; ``None`` before spawn or when allocation
        failed. Handed as ``shared_scratch`` to every spawn made on behalf of
        this session (see ``session_allocation._collect_parent_runtime_kwargs``).
        """
        return self._shared_scratch or self._scratch_dir

    @property
    def sandbox_level(self) -> str:
        """The live process's recorded sandbox tier; empty when not known or not running."""
        from kiro_crew.mcp_gateway.runtime_confinement import applied_sandbox_level

        return applied_sandbox_level(self)

    @property
    def sandbox_mode(self) -> str:
        """The ``agent.sandbox`` tier this client spawns its process under."""
        return self._sandbox_mode

    def is_process_alive(self) -> bool:
        """True if the underlying process exists and has not exited."""
        return self._is_process_alive()

    @property
    def process_tree_confirmed_dead(self) -> bool:
        """Whether shutdown confirmed the root and every tracked child exited."""
        return self._process_tree_confirmed_dead is True

    @property
    def process_instance(self) -> str:
        """Identity of the CURRENT child process instance (``""`` when none).

        A fresh random id per spawn. This — not the ACP session id — is what a
        resource minted by the child must be compared against later: a resume
        carries the SAME session id onto a NEW process (``ensure_ready``'s
        session/load path re-sets ``_session_id`` from ``resume_sid``), so a
        session-id comparison fails open exactly when the minting process is
        gone. Liveness is a separate question: this names which spawn, while
        :meth:`is_process_alive` answers whether it still runs.
        """
        return self._process_instance if self._process is not None else ""

    @property
    def exit_code(self) -> int | None:
        """Return the process exit code, or None if still running / never started."""
        return self._process.returncode if self._process else None

    @property
    def resumed(self) -> bool:
        """True if the last session was restored via session/load."""
        return self._resumed

    @property
    def session_identity_token(self) -> str:
        """This session's per-session identity token, or ``""``.

        The uniform name the shared per-turn publisher reads
        (``messaging.identity._publish_session_token``), for the same reason
        :meth:`reclaim` is uniform: the publisher must stay backend-agnostic, and
        the two ACP providers keep the token in different places — this one on the
        client, the shared-runtime one on the session handle. A provider without
        this attribute is simply not asked.
        """
        return self._stub_session_token

    # Select, verify and apply an ``AcpClient`` session's model: ``kiro_crew.acp.client_model_selection``.
    set_model = _client_model_selection.set_model
    _capture_available_models = _client_model_selection._capture_available_models
    _persist_advertised_models_if_changed = (
        _client_model_selection._persist_advertised_models_if_changed
    )
    available_models = _client_model_selection.available_models
    _advertised_model_ids = _client_model_selection._advertised_model_ids
    _model_is_unusable = _client_model_selection._model_is_unusable
    refresh_available_models = _client_model_selection.refresh_available_models
    _entitlement_probe_client = _client_model_selection._entitlement_probe_client
    _probe_advertised_models = _client_model_selection._probe_advertised_models
    _entitlement_probe_answer = _client_model_selection._entitlement_probe_answer
    _model_config_candidates = staticmethod(_client_model_selection._model_config_candidates)
    _push_model_config_option = _client_model_selection._push_model_config_option
    _ensure_served_default = _client_model_selection._ensure_served_default
    _note_agent_switched = _client_model_selection._note_agent_switched
    _judge_activated_model = _client_model_selection._judge_activated_model
    _apply_startup_model = _client_model_selection._apply_startup_model
    set_config_option = _client_model_selection.set_config_option
    _store_session_config = _client_model_selection._store_session_config
    _handle_config_option_update = _client_model_selection._handle_config_option_update
    _sync_effort_levels = _client_model_selection._sync_effort_levels
    supports_config_option = _client_model_selection.supports_config_option
    get_valid_effort_levels = _client_model_selection.get_valid_effort_levels

    # Answer an ``AcpClient`` session's permission requests and enforce its tool restrictions: ``kiro_crew.acp.client_permissions``.
    _apply_session_permission_routing = _client_permissions._apply_session_permission_routing
    approve_tool = _client_permissions.approve_tool

    def take_batch_refusal(self, request_id: str | int) -> str | None:
        """The batch write guard's reason for refusing *request_id*, taken once."""
        return batch_guard.take_refusal(self, request_id)

    def take_floor_refusal(self, request_id: str | int) -> str | None:
        """The security floor's reason for refusing *request_id*, taken once."""
        return batch_guard.take_refusal(self, request_id, store=batch_guard.FLOOR_REFUSALS)

    _note_pi_gate_denied = _client_permissions._note_pi_gate_denied
    reject_tool = _client_permissions.reject_tool
    _handle_permission = _client_permissions._handle_permission
    _refuse_identity_drift = _client_permissions._refuse_identity_drift
    _refuse_reused_call_id = _client_permissions._refuse_reused_call_id
    _foreign_mcp_identity = _client_permissions._foreign_mcp_identity
    _unclassified_tool_call = _client_permissions._unclassified_tool_call
    _tripwire_spec_disabled_tool = _client_permissions._tripwire_spec_disabled_tool
    _note_pi_adapter_version = _client_permissions._note_pi_adapter_version
    _refuse_unverified_copilot_version = _client_copilot._refuse_unverified_copilot_version
    _refuse_unverified_antigravity_version = (
        _client_antigravity._refuse_unverified_antigravity_version
    )
    _tripwire_session_config = _client_permissions._tripwire_session_config
    _seed_copilot_edit_targets = _client_copilot._seed_copilot_edit_targets
    _restore_copilot_edit_seed = _client_copilot._restore_copilot_edit_seed
    _confirm_copilot_mcp_identity = _client_copilot._confirm_copilot_mcp_identity
    _tripwire_permission_state = _client_permissions._tripwire_permission_state
    _drop_superseded_config_frames = _client_permissions._drop_superseded_config_frames
    _refuse_session_config_drift = _client_permissions._refuse_session_config_drift
    _tripwire_pi_gate = _client_permissions._tripwire_pi_gate
    _tripwire_mimocode_governed_mcp = _client_permissions._tripwire_mimocode_governed_mcp
    # Answer an MCP server's elicitation on this client: ``kiro_crew.acp.client_elicitation``.
    _handle_elicitation_request = _client_elicitation._handle_elicitation_request
    _audit_elicitation_decision = _client_elicitation._audit_elicitation_decision
    _decline_elicitation = _client_elicitation._decline_elicitation
    answer_elicitation = _client_elicitation.answer_elicitation
    cancel_pending_elicitations = _client_elicitation.cancel_pending_elicitations
    _audit_spec_restriction = _client_permissions._audit_spec_restriction
    _deny_zero_tools = _client_permissions._deny_zero_tools
    _deny_spec_disabled_tool = _client_permissions._deny_spec_disabled_tool
    _reject_unknown_server_request = _client_permissions._reject_unknown_server_request
    _note_pi_gate_asked = _client_permissions._note_pi_gate_asked
    _build_permission_event = _client_permissions._build_permission_event

    @property
    def acp_config_options(self) -> list[dict]:
        """Config options reported by ACP (effort, model, mode selectors)."""
        return self._acp_config_options

    # JSON-RPC over an ``AcpClient`` child's stdio: ``kiro_crew.acp.client_transport``.
    _next_req_id = _client_transport._next_req_id
    _send_request = _client_transport._send_request
    _write_request_bounded = _client_transport._write_request_bounded
    _record_sent = _client_transport._record_sent
    _stdin_write_lock = _client_transport._stdin_write_lock
    _write_response_bounded = _client_transport._write_response_bounded
    _send_response = _client_transport._send_response
    _send_error = _client_transport._send_error
    _read_message = _client_transport._read_message
    _wait_for_response = _client_transport._wait_for_response
    _drain_notifications = _client_transport._drain_notifications
    _install_idle_reader = _client_transport._install_idle_reader
    _claiming_stdout = _client_transport._claiming_stdout
    _read_turn = _client_transport._read_turn
    _claim_stdout = _client_transport._claim_stdout
    _release_stdout = _client_transport._release_stdout
    _stop_idle_reader = _client_transport._stop_idle_reader
    _cancel_idle_reader = _client_transport._cancel_idle_reader
    _agent_turn_pending = _client_transport._agent_turn_pending
    has_pending_agent_turn = _client_transport.has_pending_agent_turn
    _maybe_start_idle_reader = _client_transport._maybe_start_idle_reader
    _idle_read_loop = _client_transport._idle_read_loop
    _note_advertised_commands = _client_transport._note_advertised_commands
    advertised_commands = _client_transport.advertised_commands

    # Prepare an ``AcpClient`` spawn before the process exists: ``kiro_crew.acp.client_spawn_env``.
    _prepare_spawn_workspace = _client_spawn_env._prepare_spawn_workspace
    _agent_env_for_spawn = _client_spawn_env._agent_env_for_spawn
    _apply_session_identity_env = _client_spawn_env._apply_session_identity_env
    _resolve_spawn_agent_argv = _client_spawn_env._resolve_spawn_agent_argv

    # Start an ``AcpClient`` session: spawn the child, run the initialize handshake, and create, load or fork the session: ``kiro_crew.acp.client_start``.
    _spawn = _client_start._spawn
    _admit_scope = _client_start._admit_scope
    _new_session_following_substitution = _client_start._new_session_following_substitution
    _initialize_params = _client_start._initialize_params
    _initialize_session = _client_start._initialize_session
    ensure_ready = _client_start.ensure_ready
    _harness_read_back = _client_start._harness_read_back
    _adapter_session_mcp_servers = _client_start._adapter_session_mcp_servers
    # A fresh conversation on the live process: ``kiro_crew.acp.client_new_conversation_base``.
    new_conversation = _client_new_conversation_base.new_conversation
    # Run an ``AcpClient`` prompt turn and dispatch the frames it reads: ``kiro_crew.acp.client_turn``.
    _process_message = _client_turn._process_message
    _defer_mimocode_shell_permission = _client_mimocode_session._defer_mimocode_shell_permission
    _prompt_loop = _client_turn._prompt_loop
    _consult_liveness_model_wait = _client_turn._consult_liveness_model_wait
    send_message = _client_turn.send_message
    send_message_stream = _client_turn.send_message_stream
    stream_events = _client_turn.stream_events
    stream_unsolicited = _client_turn.stream_unsolicited
    _dispatch_events = _client_turn._dispatch_events
    _dispatch_turn_events = _client_turn._dispatch_turn_events
    _forget_sent_images = _client_turn._forget_sent_images
    _send_prompt = _client_turn._send_prompt
    _read_prompt_response = _client_turn._read_prompt_response

    # Read Claude Code's native subagents on this session: ``kiro_crew.acp.client_native_children``.
    _native_children_declared = _client_native_children._native_children_declared
    _reset_native_child_turn = _client_native_children._reset_native_child_turn
    _native_child_roster = _client_native_children._native_child_roster
    _note_subagent_update = _client_native_children._note_subagent_update
    _note_session_message = _client_native_children._note_session_message
    _native_child_of = _client_native_children._native_child_of
    _native_child_events = _client_native_children._native_child_events
    native_child_resume_refusal = _client_native_children.native_child_resume_refusal
    cancel_native_child = _client_native_children.cancel_native_child
    _note_native_child_request = _client_native_children._note_native_child_request
    native_child_requests = _client_native_children.native_child_requests
    report_native_children = _client_native_children.report_native_children
    # Their redaction before the turn yields them, and the flush of the text it
    # holds for a turn cut short: ``kiro_crew.acp.client_turn``.
    _redact_native_child_events = _client_turn._redact_native_child_events
    flush_native_child_text = _client_turn.flush_native_child_text

    # Control an ``AcpClient`` turn from outside it: ``kiro_crew.acp.client_turn_control``.
    command_result = _client_turn_control.command_result
    send_command = _client_turn_control.send_command
    stream_command = _client_turn_control.stream_command
    cancel_session = _client_turn_control.cancel_session
    _audit_cancelled_approvals = _client_turn_control._audit_cancelled_approvals
    steer = _client_turn_control.steer
    forget_refused_steer = _client_turn_control.forget_refused_steer
    _steering_request_ready = _client_turn_control._steering_request_ready
    _steering_waiters = _client_turn_control._steering_waiters
    _steering_request_texts = _client_turn_control._steering_request_texts
    _unanswered_steering_ids = _client_turn_control._unanswered_steering_ids
    _settle_steering_answer = _client_turn_control._settle_steering_answer
    _steer_via_steering_request = _client_turn_control._steer_via_steering_request
    _held_steers = _client_turn_control._held_steers
    _release_held_steers = _client_turn_control._release_held_steers
    _held_steer_writes = _client_turn_control._held_steer_writes
    _held_steer_unsent = _client_turn_control._held_steer_unsent
    _send_held_steers = _client_turn_control._send_held_steers
    _send_steering_request = _client_turn_control._send_steering_request
    _await_steering_answer = _client_turn_control._await_steering_answer
    _release_accepted_steers = _client_turn_control._release_accepted_steers
    _steer_via_request = _client_turn_control._steer_via_request
    _steer_via_concurrent_prompt = _client_turn_control._steer_via_concurrent_prompt
    _dispatch_prompt_events = _client_turn_control._dispatch_prompt_events
    _close_steer_turn = _client_turn_control._close_steer_turn
    _add_orphan_steers = _client_turn_control._add_orphan_steers
    _settle_concurrent_steers = _client_turn_control._settle_concurrent_steers
    _cancel_unanswered_steers = _client_turn_control._cancel_unanswered_steers
    _read_steer_answers = _client_turn_control._read_steer_answers
    _write_steer_cancel = _client_turn_control._write_steer_cancel
    _settle_orphan_steers = _client_turn_control._settle_orphan_steers
    _note_active_run = _client_turn_control._note_active_run
    _settle_steer_answer = _client_turn_control._settle_steer_answer
    _steer_echo_event = _client_turn_control._steer_echo_event
    turn_finished_cleanly = _client_turn_control.turn_finished_cleanly
    wait_turn_done = _client_turn_control.wait_turn_done
    _note_background_launch = _client_turn_control._note_background_launch
    background_launch = _client_turn_control.background_launch
    has_active_turn = _client_turn_control.has_active_turn
    has_unfinished_turn = _client_turn_control.has_unfinished_turn
    prompt_owed = _client_turn_control.prompt_owed

    # The prompt request whose read loop takes ``_session/steering`` steers right
    # now, or None: set when a prompt turn's dispatch starts, cleared when its
    # loop ends or its terminal is handled.
    _steering_turn_req: int | None = None
    # Whether the adapter advertised ``_meta.steering.supported`` at ``initialize``.
    _steering_advertised: bool = False
    # The whole ``initialize`` result, set by the handshake; read through
    # :attr:`initialize_result`, which answers ``{}`` before it.
    _initialize_result: dict
    # True while the turn's dispatch is parked on a permission event its consumer
    # has not answered: the answer to a steer sent then would not be read until
    # the approval is, past the steer's own wait.
    _parked_on_permission: bool = False
    # ``<user_message>``-wrapped text of each steer accepted into the running turn
    # and not yet reported consumed or released by its terminal.
    _steers_accepted: list[str]
    # (turn request id, text, origin) for each steer that arrived while a tool call
    # of the running turn was open, oldest first, until it is sent.
    _steers_held: list[tuple[int, str, str]]
    # Monotonic stamp of when ``_steers_held`` last went from empty to holding one
    # steer; read only for the seconds the steer log lines report.
    _steers_held_since: float = 0.0
    # The task sending the held steers, or None: the read loop starts it when
    # the turn's last open tool call ends.
    _held_steer_task: asyncio.Task[None] | None = None
    # The text of each held steer of the running or last turn whose write may
    # have reached the adapter with no answer read, until the next turn starts.
    _held_steers_unanswered: set[str]

    @property
    def held_steers_possibly_delivered(self) -> frozenset[str]:
        """Held steer texts whose delivery remains unresolved.

        A write in flight, a stalled write (``ambiguous_delivery``), an
        unanswered request, or ``injected`` after the turn ended may run
        without being reported consumed, and so may a queued steer that nothing
        shows ran no tool (``claude_queued_steer._note_disposition``). The
        dashboard's teardown reads this so it requeues such a steer as possibly
        delivered. Reset when the next turn starts.
        """
        return frozenset(getattr(self, "_held_steers_unanswered", ()))

    # The text of each held steer of the running or last turn that the adapter
    # never took: dropped from the buffer unwritten, written and refused, or
    # ended with no receipt and no tool run, until the next turn starts.
    _held_steers_unsent: set[str]

    @property
    def held_steers_unsent(self) -> frozenset[str]:
        """Held steer texts that ran nothing in the turn.

        A steer held behind an open tool call answers True without being
        written. This names each such text still buffered, dropped from the
        buffer unwritten when its turn stopped, written and refused, or shown to
        have ended unread with no tool run (``claude_queued_steer``), so a caller
        that marked it delivered queues it instead. A write in flight is not here
        (see :attr:`held_steers_possibly_delivered`). Reset when the next turn starts.
        """
        unresolved = getattr(self, "_held_steers_unanswered", ())
        buffered = {
            text
            for _, text, _ in getattr(self, "_steers_held", None) or ()
            if text not in unresolved
        }
        return frozenset(buffered | getattr(self, "_held_steers_unsent", set()))

    # Monotonic stamp of the last steer handed to the backend, 0.0 when never
    # steered. Mirrors AcpSessionHandle.last_steer_monotonic — the dashboard's
    # keepalive route reads whichever of the two backs the live session.
    _last_steer_monotonic: float = 0.0

    @property
    def last_steer_monotonic(self) -> float:
        """Monotonic time of the last steer written to the backend (0.0 if none)."""
        return self._last_steer_monotonic

    @property
    def supports_steer(self) -> bool:
        """True when the backend takes a user's mid-turn message.

        Membership in ``ACP_BACKENDS_STEER`` (kiro-cli's ``_session/steer``), in
        ``ACP_BACKENDS_STEERING_REQUEST``, or in ``ACP_BACKENDS_STEER_CONCURRENT_PROMPT``
        (a second ``session/prompt``), harness-parity H6, so a harness added later
        does not inherit any of them from ``not _is_claude``. A member of
        ``ACP_BACKENDS_STEERING_REQUEST`` takes its own request where this client
        speaks one (``_CLIENT_STEERING_REQUEST_METHODS``: goose); otherwise it also
        needs its adapter to have advertised ``_session/steering`` at the handshake
        and to be at or above its floor, and before the handshake it reads False.
        """
        if (
            self.backend in ACP_BACKENDS_STEER
            or self.backend in ACP_BACKENDS_STEER_CONCURRENT_PROMPT
            or self._speaks_steering_request
        ):
            return True
        return self.backend in ACP_BACKENDS_STEERING_REQUEST and self._steering_request_ready()

    @property
    def supports_refusal_steer(self) -> bool:
        """True when a deny notice steered into the refused turn reaches the model.

        Only ``ACP_BACKENDS_STEER``: a steering-request member's steer is reported
        consumed only at a clean end (``_session/steering``) or on its echo
        (goose), so it is not a deny-notice channel, and a harness that takes a
        steer as a second ``session/prompt`` ends its turn on the denial the
        notice is about.
        """
        return self.backend in ACP_BACKENDS_STEER

    @property
    def steer_needs_loss_recovery(self) -> bool:
        """True when an accepted steer can still be dropped with its turn.

        A ``_session/steering`` steer (``ACP_BACKENDS_STEERING_REQUEST``) and a
        concurrent-prompt steer (``ACP_BACKENDS_STEER_CONCURRENT_PROMPT``) are
        reported consumed only when their turn ends cleanly, so a cancelled or
        failed turn leaves them for the caller to queue; a stopped claude turn
        still reports the steers a model cycle had started on, which claude
        keeps. goose discards a steer still queued when its run ends, so its
        accepted steer is reported consumed only on goose's echo, and the caller
        requeues it otherwise.
        Only the dashboard composer keeps such an entry; kiro-cli's
        ``_session/steer`` keeps every steer delivered into the turn.
        """
        return (
            self.backend in ACP_BACKENDS_STEERING_REQUEST
            or self.backend in ACP_BACKENDS_STEER_CONCURRENT_PROMPT
        )

    @property
    def _speaks_steering_request(self) -> bool:
        """Whether this client speaks the member's own steer request
        (``_CLIENT_STEERING_REQUEST_METHODS``) rather than ``_session/steering``."""
        return (
            self.backend in ACP_BACKENDS_STEERING_REQUEST
            and self.backend in _CLIENT_STEERING_REQUEST_METHODS
        )

    # Turn an ``AcpClient`` session's tool-call frames into events, and audit them: ``kiro_crew.acp.client_tool_events``.
    _extract_text_chunk = _client_tool_events._extract_text_chunk
    _maybe_audit_tool_call = _client_tool_events._maybe_audit_tool_call
    _maybe_audit_unasked_tool_call = _client_tool_events._maybe_audit_unasked_tool_call
    _note_asked_tool_call = _client_tool_events._note_asked_tool_call
    _maybe_fire_pre_tool_hooks = _client_tool_events._maybe_fire_pre_tool_hooks
    _maybe_fire_post_tool_hooks = _client_tool_events._maybe_fire_post_tool_hooks
    _emit_tool_interrupted_sel = _client_tool_events._emit_tool_interrupted_sel
    _track_tool_call = _client_tool_events._track_tool_call
    _extract_tool_event = _client_tool_events._extract_tool_event
    _extract_tool_call_update = _client_tool_events._extract_tool_call_update
    _recover_copilot_mcp_identity = _client_tool_events._recover_copilot_mcp_identity
    _extract_tool_call_refinement = _client_tool_events._extract_tool_call_refinement
    _read_new_tool_results = _client_tool_events._read_new_tool_results
    _read_new_tool_results_sync = _client_tool_events._read_new_tool_results_sync
    _jsonl_tool_results = staticmethod(_client_tool_events._jsonl_tool_results)
    # Fold an ``AcpClient`` session's usage, metadata and compaction frames into its turn stats: ``kiro_crew.acp.client_usage``.
    _track_usage_update = _client_usage._track_usage_update
    _track_prompt_usage = _client_usage._track_prompt_usage
    _backfill_context_window = _client_usage._backfill_context_window
    _track_metadata = _client_usage._track_metadata
    _handle_compaction_status = _client_usage._handle_compaction_status
    _codex_compaction_event = _client_usage._codex_compaction_event
    _settle_codex_compaction = _client_usage._settle_codex_compaction
    wait_for_compaction = _client_usage.wait_for_compaction
    _drain_post_compaction_metadata = _client_usage._drain_post_compaction_metadata
