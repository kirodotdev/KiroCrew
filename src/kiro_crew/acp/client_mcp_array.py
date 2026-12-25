"""Compose an ``AcpClient`` session's ``mcpServers`` array.

Member mounts, pooled broker stubs, the per-harness translations, the pi handoff,
pruning of servers that cannot start, the session's MCP registration report, and the
spec's zero-tools answer.

Each function here whose first parameter is ``self`` is an ``AcpClient`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_capability_projection_gaps``, ``_copilot_mcp_config_path``,
``_crew_bridge_snapshots``, ``_loaded_capability_template``, ``_mcp_lag_dropped``,
``_mcp_mount_opened_at``,
``_mcp_mount_servers``, ``_mcp_pruned``, ``_mcp_pruned_names``, ``_mcp_pruned_omitted``,
``_mcp_report_frame_floor``, ``_mcp_stub_lost``, ``_mcp_withheld``,
``_member_dispatch_mounted``,
``_member_stub_allowlist``,
``_pending_oauth_requests``, ``_pi_mcp_handoff``, ``_pi_switched_off_tools``,
``_pi_worker_stub_names``,
``_session_agent_spec``, ``_session_harness_deny_rules``, ``_session_mcp_cache``, ``_session_mcp_excludes_local``,
``_session_mcp_inline_settings``, ``_session_mcp_snapshot``, ``_session_mcp_unhonoured``,
``_spec_denied_tools``, ``_spec_shell_allowlist``, ``_spec_write_allowlist``,
``_spec_write_cwd``, ``_spec_zero_tools``.

Instance fields read: ``_acp_backend``, ``_agent``, ``_channel_id``, ``_child_env_names``,
``_extra_env``, ``_mcp_gateway_overlay``, ``_mcp_gateway_socket``, ``_mcp_json_names``,
``_mcp_launch_left_out``,
``_mcp_notifications``, ``_mcp_ref_spec``, ``_mcp_report``, ``_mcp_spec_dropped``,
``_native_skill_projection``,
``_pi_gate_nonce``, ``_pi_mcp_refused``, ``_pi_mcp_server_names``, ``_process``, ``_session_id``,
``_session_key``,
``_spawn_work_dir``, ``_stub_session_token``, ``_work_dir``,
``member_context``.
"""

from __future__ import annotations

import asyncio
import logging
import time
import weakref
from pathlib import Path
from typing import TYPE_CHECKING, Any, Collection

from kiro_crew import acp_tool_gate
from kiro_crew.acp.ipc_pickup import with_ipc_pickups
from kiro_crew.acp.mcp_mount_check import schedule_mount_check
from kiro_crew.acp.mcp_prune import (
    prune_session_servers,
    record_pruned,
    seed_lag_dropped,
    stub_lost_dropped,
)
from kiro_crew.acp.mcp_ref_guard import (
    warn_remote_header_secret_refs,
    warn_unresolved_server_refs,
    warn_unset_env_placeholders,
)
from kiro_crew.acp.mcp_session_report import WITHHELD_TOOL_LIMIT, McpSessionReport
from kiro_crew.acp.mcp_sign_in_probe import schedule_sign_in_probe
from kiro_crew.acp.member_goal_mount import append_member_goal_server
from kiro_crew.acp.pi_mcp_registration import discard_registration
from kiro_crew.acp.session_mcp import SessionMcpProjection, ToolsAllowlist, agent_spec_snapshot
from kiro_crew.acp.session_shared_stubs import record_placed_stubs
from kiro_crew.acp.spec_tools_allowlists import (
    session_allowlist_spec,
    spec_shell_patterns,
    spec_write_globs,
)
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
    ACP_BACKENDS_MATE_WORKER_KIT,
    ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS,
    ACP_BACKENDS_MEMBER_DISPATCH,
    ACP_BACKENDS_MEMBER_PANEL,
    ACP_BACKENDS_SESSION_MCP_ARRAY,
    MCP_ROSTER_COMPLETE_NOTE,
    METHOD_MCP_OAUTH_REQUEST,
    METHOD_MCP_SERVER_INIT_FAILURE,
    METHOD_MCP_SERVER_INITIALIZED,
    overlay_project_scope,
)
from kiro_crew.agent_discovery import _read_agent_spec
from kiro_crew.agent_discovery import spec_is_toolless as spec_is_toolless
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CODEX,
    ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS,
    ACP_BACKENDS_CREW_OAUTH_BRIDGE,
)
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mcp_gateway.claim import send_claim
from kiro_crew.mcp_gateway.mate_overlays import MATE_WORKER_AGENT
from kiro_crew.mcp_gateway.session_servers import (
    attach_stub_session_token,
    injection_server_names,
    pooled_session_servers,
    whole_server_stubs,
)
from kiro_crew.providers.mirrors import MIRRORS, ProjectionKind, mirror_for, projection_for
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.session_token_sig import publish_session_token

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient

#: The client's own logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.client")

#: The allowlist of a member spec that was not read: it references nothing, so a
#: pooled stub is never mounted on the strength of a spec nobody read.
_GRANTS_NOTHING = ToolsAllowlist(applies=True, grant_all=False, refs=frozenset())


def _keyed_pi_worker(client: AcpClient) -> bool:
    """Whether *client* is a pi session this process knows as a crewmate's worker.

    The one identity both the keyed stub lookup and the ``tools`` allowlist record
    in :meth:`_mirrorless_member_mounts` read, so a session they would disagree on
    takes main's path: no keyed stubs.
    """
    if client.backend == ACP_BACKEND_PI:
        # circular import: members' module graph is heavy; resolved at call time.
        from kiro_crew.members import is_crewmate_worker_session

        return is_crewmate_worker_session(client._session_key)
    return False


def _predicted_dispatch_mount(client: AcpClient) -> bool | None:
    """Whether *client*'s composition mounts session control, decided before the spec.

    ``None`` for any session but a crewmate's worker, the only one whose projected
    spec the answer changes (its conducting kit, ``mate_worker.worker_session_spec``'s
    *mounted*). For a worker it is the start's own predicate
    (``mate_worker_conducts.start_mounts_session_control``) on this client's last
    composition: a worker it composed plain stays plain. It is that composition's one
    mount decision: :meth:`_append_member_dispatch_server` mounts on it rather than
    reading the switch again. The parse can still withhold the mount, and the composer
    then projects the worker's spec again with no kit. Blocking, like the composition
    it runs in.
    """
    if client._agent != MATE_WORKER_AGENT or not client._session_key:
        return None
    from kiro_crew.mate_worker_conducts import start_mounts_session_control

    if getattr(client, "_member_dispatch_mounted", None) is False:
        return False
    return start_mounts_session_control(
        client._session_key, client.backend, client._agent, client._work_dir
    )


def authored_agent_spec_is_toolless(agent: str, work_dir: Any = None) -> bool:
    """True when the authored spec *agent* resolves to in *work_dir* is :func:`spec_is_toolless`.

    Reads the spec through :func:`agent_spec_snapshot`, project checkout first and
    user level second, which is the order the harness resolves ``--agent`` in, so
    a project-level spec that shadows the installed one is the one judged. Needs no
    client, so a caller can take the pre-spawn read before any session exists.

    Blocking (reads the spec); async callers run it with ``asyncio.to_thread``.
    Fails closed: an unreadable spec answers False.
    """
    try:
        spec = agent_spec_snapshot(agent, work_dir=work_dir)
    except Exception:
        logger.warning(
            "agent spec for %r unreadable; not confirming zero tools",
            agent,
            exc_info=True,
        )
        return False
    return spec_is_toolless(spec)


def kas_lite_spec_is_toolless(agent: str, work_dir: Any = None) -> bool | None:
    """Whether the ``kirocrew-lite`` spec KAS is sent mounts nothing, or ``None``.

    ``None`` for any other agent. For ``kirocrew-lite``, the spec the KAS projection
    sends (``service_agents.lite_spec_for_kas``): Crew's own template, whatever the
    file on disk or a checkout of *work_dir* holds, so no file is read here.
    Blocking; fails closed: a template that cannot be built answers False.
    """
    from kiro_crew.agent import lite_spec_for_kas
    from kiro_crew.agent_files import LITE_AGENT_FILENAME

    if agent != Path(LITE_AGENT_FILENAME).stem:
        return None
    try:
        spec = lite_spec_for_kas()
    except Exception:
        logger.warning("lite template unavailable; not confirming zero tools", exc_info=True)
        return False
    return spec_is_toolless(spec)


def authored_spec_declares_zero_tools(self: AcpClient) -> bool:
    """True when the authored spec this agent name resolves to mounts nothing.

    :func:`authored_agent_spec_is_toolless` for this client's agent and work
    directory. Blocking; fails closed.
    """
    return authored_agent_spec_is_toolless(self._agent, self._work_dir)


def _published_alias_declares_zero_tools(alias: str) -> bool:
    """True when the alias file the harness loads as ``--agent <alias>`` mounts nothing.

    That file is the one the projection published under the user-level agents
    directory. A checkout cannot claim an alias name
    (:mod:`kiro_crew.acp.managed_agent_shadow` refuses the spawn), so it is the file
    the harness resolved. Read through the hardened spec reader, which answers
    ``None`` for a file that is absent, unreadable, linked, oversized or not an
    object. Blocking, and fails closed: anything :func:`spec_is_toolless` does
    not confirm is False.
    """
    from kiro_crew.acp import skill_projection

    spec = _read_agent_spec(
        skill_projection.kiro_agents_dir() / f"{alias}.json",
        operation="zero_tool_confirmation",
        source="acp",
    )
    return spec_is_toolless(spec)


def effective_spec_declares_zero_tools(
    self: AcpClient, *, authored_before_spawn: bool = False
) -> bool:
    """True when the spec the harness runs under mounts nothing (:func:`spec_is_toolless`).

    With a prepared projection the harness was launched as the view's published
    alias, so two things must declare an empty list: the view the session prepared
    before the spawn, and the alias file the harness loaded under that name, read
    after start. The view covers a project-level spec that shadows the installed one
    and any tool the projection adds, such as skill search for a spec carrying
    ``skill://`` resources. The file read covers a change written to the published
    file after the view was prepared. The authored spec is not read, so a change to
    it after preparation cannot change the answer, and *authored_before_spawn* is
    ignored. Unlike :attr:`spec_zero_tools` this needs no mirror, so it can confirm
    the ban on a backend that enforces it natively.

    With no prepared projection (the projection switched off, or its alias
    could not be taken) the harness reads the named spec itself. The caller
    reads that spec before the spawn and passes the result as
    *authored_before_spawn*; this method reads it again after the harness
    started, and both reads must declare an empty list.

    In both branches the post-start read narrows a change to the file the harness
    loaded, but cannot close one made and restored inside the spawn window.

    Fails closed: a projection with no view or no alias for this agent, a view
    that mounts anything, and a published file that is missing, unreadable or
    mounts anything are all unconfirmed, and so is a missing projection whose
    pre-spawn read was not confirmed or whose post-start read mounts anything.
    "Mounts anything" is whatever :func:`spec_is_toolless` refuses.

    Both branches read a file, so async callers run this method with
    ``asyncio.to_thread``.

    Reads only ``_agent``, ``_work_dir`` and ``_native_skill_projection``, which an
    ``AcpRuntime`` carries under the same names, so
    ``AcpSessionProvider.effective_spec_declares_zero_tools`` judges the runtime
    that serves a session with this same function.
    """
    projection = getattr(self, "_native_skill_projection", None)
    if projection is None:
        if getattr(self, "_acp_backend", "") == ACP_BACKEND_KAS:
            # KAS is sent the spec Crew reads, and for the background helper that is
            # the spec without a registered injection (``kas_lite_spec_is_toolless``).
            sent = kas_lite_spec_is_toolless(self._agent, self._work_dir)
            if sent is not None:
                return authored_before_spawn and sent
        return authored_before_spawn and authored_agent_spec_is_toolless(
            self._agent, self._work_dir
        )
    view = projection.specs.get(self._agent)
    if not spec_is_toolless(view):
        return False
    alias = projection.aliases.get(self._agent)
    if not isinstance(alias, str) or not alias:
        return False
    return _published_alias_declares_zero_tools(alias)


def _pooled_mcp_servers(self: AcpClient) -> list[dict[str, Any]]:
    """Broker-stub ``mcpServers`` entries for this session's ``session/new``.

    A session-injected server outranks the same-named entry in the resolved
    agent spec, so injecting the stubs here is what actually pools the
    servers — nothing is written to the user's project or to
    ``~/.kiro/agents/``. Empty when the shared gateway is disabled.

    Empty for EVERY mirrored backend, with no per-backend branch: a mirror's
    projection places the stubs itself (``_resolve_session_mcp_servers`` hands
    them down as ``stub_elements``), so one withhold rule -- the spec's
    ``tools`` allowlist, codex's restriction set, claude's permission-surface
    precondition -- covers both halves of the array. A second unnarrowed
    append here would re-add, as an UNRESTRICTED broker stub, exactly the
    servers that projection withheld: a stub carries the same name as the
    entry it rewrites, so the withhold and the re-add are the same server.

    The shared append remains for the mirror-less backends: kiro-cli reads
    the spec itself via ``--agent``, so this array is the ONLY channel its
    stubs can arrive on, and the injection outranking the spec entry is what
    pools them there.

    Membership in ``MIRRORS`` rather than ``mirror_for``, because this sits
    on the shared session/new / session/load composition: ``mirror_for``
    RAISES for a backend registered in neither map, and kiro's construction
    path must not gain a failure mode in service of an adapter (H13).
    """
    if self.backend in MIRRORS:
        return []
    # A mirror-less member backend's own array (``_mirrorless_member_mounts``)
    # sits beside these stubs on the wire. Its entry carries the member's
    # identity, so a same-named stub is dropped rather than sent twice.
    mounted = {
        element.get("name")
        for element in (getattr(self, "_session_mcp_cache", None) or [])
        if isinstance(element, dict)
    }
    pooled = self._pooled_broker_stubs()
    # A member session or a crewmate's worker on a BROKER_ONLY host (pi) recorded its
    # spec's ``tools`` allowlist beside its consumed spec; the stubs pass through it
    # the way a mirror's do. Only instance fields are read here, and both this one
    # and ``_pi_worker_stub_names`` are empty off pi, so kiro-cli's stubs return
    # unchanged with no added lookup (H13).
    allowlist = getattr(self, "_member_stub_allowlist", None)
    withheld: frozenset[str] = getattr(self, "_pi_worker_stub_names", frozenset())
    if withheld:
        lost = withheld - {str(s.get("name")) for s in pooled}
        # Failed, not withheld, on the report: the next start may find the stub. Not
        # one the allowlist would withhold anyway, which the array build records.
        self._mcp_stub_lost = stub_lost_dropped(
            {name for name in lost if allowlist is None or allowlist.grants(name)}
        )
        if lost:
            logger.warning(
                "worker session %s: no gateway stub for %s on this start, and its spec "
                "entry is withheld, so it does not mount; the next start reads it again",
                getattr(self, "_session_key", None),
                sorted(lost),
            )
    stubs = [s for s in pooled if s.get("name") not in mounted]
    if allowlist is None:
        return stubs
    kept = [s for s in stubs if allowlist.grants(str(s.get("name")))]
    kept_names = {s.get("name") for s in kept}
    for stub in stubs:
        if stub.get("name") not in kept_names:
            logger.warning(
                "member session %s: not mounting pooled stub %r -- the saved spec's "
                "`tools` does not reference it",
                getattr(self, "_session_key", None),
                stub.get("name"),
            )
    return kept


def _resolve_session_mcp_servers(self: AcpClient) -> list[dict[str, Any]]:
    """Translate the agent spec into this session's ``mcpServers`` array.

    Blocking (reads the agent spec and the gateway overlay), so it runs off
    the loop from the spawn path and its result is cached for the call sites
    — see :meth:`_session_mcp_servers` for why the call sites must not do
    this work themselves.

    The names of the pooled broker stubs the caller appends are resolved here
    and passed down, because this layer is the one that holds the overlay: a
    stub wraps — and is keyed by — the same name as the agent-spec entry it
    rewrites, so translating both halves would put two elements with one
    ``name`` into a single array (either the raw entry shadows the stub and the
    session bypasses the broker, or both register and every pooled backend runs
    twice — #927). Empty on error is the safe direction, the same one the KAS
    projection takes: it re-declares a stubbed server, where the injection
    still outranks it, rather than withholding a server nothing else supplies.

    ``permission_surface_owned`` carries whether Crew GOVERNS this session's
    native permission file, because a mirror cannot know that on its own:
    either this client authored it, or it verified the file is a sibling
    session's byte-identical live seed (``_permission_surface_governed``). It
    is a precondition on delivering tools at all: Crew's gate fires on
    ``session/request_permission``, and a tool pre-approved in a file Crew does
    not govern never sends one. The claude mirror fails closed on it; a backend
    that gates natively ignores it. Read here, AFTER the writer has run on the
    spawn path, so the value describes this session's real state.
    """
    if runtime_fabric_on():
        from kiro_crew.acp.mcp_array_fabric import compose_scope  # noqa: PLC0415

        compose_scope(self)
    try:
        stubbed: Collection[str] = injection_server_names(
            # The same checkout the projection below resolves the agent SPEC
            # against: a project agent's stubs must be read from the file the
            # session is running, not from the user-level agent of that name.
            self._mcp_gateway_overlay,
            self._agent,
            **overlay_project_scope(self.backend, self._work_dir),
        )
        if self._agent == MATE_WORKER_AGENT and _keyed_pi_worker(self):
            # A crewmate's worker: the by-name lookup above answers nothing for it,
            # so the spec entries withheld are those its keyed stubs replace, base
            # servers' and the Bot's added ones alike.
            # shortcut: a server that has no stub in this lookup yet (added since the
            # last overlay pass, or between here and the spec read) mounts from its
            # spec for this start, as on main; the next start gets its stub.
            stubbed = frozenset(
                str(s["name"]) for s in self._pooled_broker_stubs() if s.get("name")
            )
    except Exception:
        logger.warning(
            "could not resolve pooled stub names; the session MCP array may re-declare one",
            exc_info=True,
        )
        stubbed = frozenset()
    if runtime_fabric_on():
        from kiro_crew.acp.mcp_array_fabric import without_spec_side  # noqa: PLC0415

        stubbed = without_spec_side(self, stubbed)
    # What this array leaves out of the spec, for the report (:meth:`_begin_session_report`):
    # set by the mirror arm below and by pi's (:meth:`_mirrorless_member_mounts`).
    self._mcp_withheld = ()
    self._mcp_lag_dropped = ()
    self._mcp_stub_lost = ()
    mirror = mirror_for(self.backend)
    if mirror is None:
        if self.backend == ACP_BACKEND_PI:
            # The names withheld for the keyed stubs, so the append can say when
            # its own lookup returns fewer of them.
            self._pi_worker_stub_names = (
                frozenset(stubbed) if self._agent == MATE_WORKER_AGENT else frozenset()
            )
        final = _with_own_ipc_pickups(self, self._mirrorless_member_mounts(stubbed))
        _record_bot_chat_mounts(self, final)
        return final
    # Recorded BEFORE the projection reads the governed flag, and beside the
    # array it authorizes: the session/new envelope reads this record, so an
    # array delivered under the exclusion always ships with it.
    excludes_local, inline_settings = self._local_settings_exclusion()
    self._session_mcp_excludes_local = excludes_local
    self._session_mcp_inline_settings = inline_settings
    # A crewmate's worker withholds exactly the entries its stubs replace, from
    # that one lookup: the by-name ``injection_server_names`` answers nothing for it.
    stubs = self._pooled_broker_stubs()
    # A session of the default agent that no kirocrew-mate tool answers takes no stub
    # of it, as on KAS (``member_mate_tools.session_uses_mate_tools``).
    from kiro_crew.member_mate_tools import without_idle_mate_elements

    stubs = without_idle_mate_elements(stubs, self._agent, self._session_key)
    # Every stub kept, without the per-tool grant (``whole_server_stubs``): a mirror
    # mounts a server ``tools`` names whole, so its stub lists what a declared one does.
    stubs = whole_server_stubs(stubs)
    # Kept beside the array they are placed in, for a caller that asks which of
    # its elements are shared.
    record_placed_stubs(self, stubs)
    worker_stubbed: frozenset[str] | None = None
    if self._agent == MATE_WORKER_AGENT:
        stubbed = worker_stubbed = frozenset(str(s["name"]) for s in stubs if s.get("name"))

    # The STRUCTURED face rather than the wire one, for every mirror alike: two
    # things can come out of the one spec parse and only one of them is wire
    # data -- the array, and a per-tool deny set this client enforces at the
    # approval request. The wire dict must not carry the second, and a second
    # parse for it would be the consistency window the projection exists to
    # close. A mirror with nothing off-wire to say answers with an empty set.
    def project(session_control_mounted: bool | None) -> Any:
        # mypy checks the closure on its own and loses the ``mirror is None``
        # narrowing above.
        return mirror.session_projection(  # type: ignore[union-attr]
            self._agent,
            stub_server_names=stubbed,
            # The broker stubs as ELEMENTS, for a mirror that must place them itself
            # so one withhold rule covers both halves of the array (codex). A mirror
            # that leaves them to the shared append ignores them.
            stub_elements=stubs,
            permission_surface_owned=self._permission_surface_governed,
            work_dir=self._work_dir,
            # A codex stdio child starts from env_clear() plus an allowlist, so
            # Crew's own servers reach it with an identity only if the ELEMENT
            # carries one. A mirror cannot discover either value; the client can.
            session_key=self._session_key or "",
            channel_id=self._channel_id or "",
            # This session's own name, so its control-plane elements resolve
            # identity through the signed mapping rather than through an env key
            # a warm-pool rekey can leave stale.
            session_token=self._stub_session_token,
            # The deny rules this harness's read-back found in force (None before any
            # were seeded), so a later re-parse withholds a server whose rule is not.
            harness_denies_in_force=self._harness_read_back().denies_in_force,
            # What this start mounts for a crewmate's worker, so its kit follows it.
            session_control_mounted=session_control_mounted,
        )

    # Decided before the worker's spec is read, so the conducting kit the projection
    # layers on follows the mount this composition makes.
    mounted = _predicted_dispatch_mount(self)
    projection = project(mounted)
    self._spec_denied_tools = projection.denied_tools
    if self.backend in ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS:
        # The spec's `toolsSettings` shell and write allowlists, which this harness
        # never reads: stamped on the session's own permission requests for the
        # gate to refuse what they do not cover. A withheld array carries no spec,
        # but the native shell and write tools still run, so the spec is read again,
        # through the same mirrored resolution, rather than the allowlists dropped.
        allowlist_spec = projection.agent_spec
        if allowlist_spec is None and self._agent:
            allowlist_spec = session_allowlist_spec(self._agent, self._work_dir)
        cwd = str(getattr(self, "_spawn_work_dir", "") or self._work_dir or "")
        self._spec_shell_allowlist = spec_shell_patterns(allowlist_spec)
        self._spec_write_allowlist = spec_write_globs(allowlist_spec, cwd)
        self._spec_write_cwd = cwd
    self._session_mcp_unhonoured = projection.unhonoured_servers
    if self.backend == ACP_BACKEND_MIMOCODE:
        # MiMo Code also mounts servers of its own config, which withholding an
        # element cannot reach, so its read-back refuses one switched off whole.
        self._harness_read_back().disabled_servers = projection.disabled_servers
    self._session_harness_deny_rules = projection.harness_deny_rules
    self._spec_zero_tools = projection.zero_tools
    self._note_worker_builtin_tools(projection.builtin_tools)
    # Kept beside the array it describes, so the post-consume check judges the
    # generation these elements were built from and not a later read of the file.
    self._session_mcp_snapshot = projection.derived_spec_snapshot
    self._session_agent_spec = projection.agent_spec
    servers = projection.params.get("mcpServers") or []
    out = list(servers) if isinstance(servers, list) else []
    withdrawn: frozenset[str] = frozenset()
    if worker_stubbed is not None:
        # The projection read the worker spec after its stubs were picked, so a
        # server dropped, muted or retyped in between loses its stub, as on KAS.
        from kiro_crew.acp.harness.kas import withdrawn_worker_stubs
        from kiro_crew.acp.runtime_session_setup import _drop_withdrawn_stubs

        withdrawn = withdrawn_worker_stubs(projection.agent_spec or {}, worker_stubbed)
        out = _drop_withdrawn_stubs(out, withdrawn)
    # Nor the element the spec declares for it.
    out = without_idle_mate_elements(out, self._agent, self._session_key)
    from kiro_crew.acp.runtime_session_setup import withheld_not_delivered

    # Before the bridge and seed-lag steps below, which withhold for reasons of their
    # own that this record does not name.
    self._mcp_withheld = withheld_not_delivered(
        getattr(projection, "withheld_servers", ()), projection.agent_spec, withdrawn, out
    )
    if self.backend in ACP_BACKENDS_CREW_OAUTH_BRIDGE:
        from kiro_crew.acp import kas_env_launch

        # A Crew-owned Connection reaches the vendor through the gateway bridge;
        # the snapshots it wrote go when this process ends (``_reset_state``).
        out, written = kas_env_launch.bridge_array(
            out, backend=self.backend, session_key=self._session_key or "", agent_id=self._agent
        )
        self._crew_bridge_snapshots = [*getattr(self, "_crew_bridge_snapshots", []), *written]
    if self._worker_settings_lag(projection.agent_spec):
        logger.warning(
            "session MCP: withholding the whole mcpServers array -- the claude settings "
            "this worker ships lack a deny rule its crewmate file asks for (the file "
            "changed after they were written, or the re-seed was declined). The worker "
            "runs without MCP tools; the next start reads the file again.",
        )
        from kiro_crew.bot_chat_app_tools import mark_seed_lag_reproject

        mark_seed_lag_reproject(self._session_key or "")
        # Failed, not withheld, on the report: a new session writes the settings again.
        self._mcp_lag_dropped = seed_lag_dropped(out)
        _record_bot_chat_mounts(self, [])
        return []
    # The restriction half of the projection's withhold set, from the SAME parse the
    # array came out of: the member append must not re-add a name this projection
    # refused on a transport where the withhold is the whole of the enforcement.
    composed = append_member_goal_server(
        self,
        self._append_member_panel_server(
            self._append_member_dispatch_server(
                out, projection.restricted_servers, projection.disabled_servers, mounts=mounted
            ),
            projection.restricted_servers,
            projection.disabled_servers,
        ),
        projection.agent_spec,
        projection.restricted_servers,
        projection.disabled_servers,
    )
    if mounted and not self._member_dispatch_mounted:
        # A withhold above took away the mount this start decided on, so the spec this
        # session consumes is projected again with no conducting kit. The kit changes
        # only the spec's grants, prompt and skill mapping, none of which the array or
        # the withholds above are built from.
        self._session_agent_spec = project(False).agent_spec
    final = _with_own_ipc_pickups(self, composed)
    _record_bot_chat_mounts(self, final)
    return final


def _record_bot_chat_mounts(client: AcpClient, servers: list[dict[str, Any]]) -> None:
    """Settle a Bot chat's app-server record from the array this session is handed
    (``bot_chat_app_tools.record_mounted``), after every withholding above."""
    from kiro_crew.bot_chat_app_tools import carries_app_tools

    key = client._session_key or ""
    if not carries_app_tools(client._agent, key, client._acp_backend):
        return
    from kiro_crew.bot_chat_app_tools import (
        check_and_filter_projection,
        mounted_names,
        record_mounted,
    )
    from kiro_crew.providers.mirrors.codex import codex_name

    # codex registers each server under its whitespace-folded name.
    spelled = codex_name if client._acp_backend == ACP_BACKEND_CODEX else str
    # Strip any entry whose revocation generation advanced since the projection.
    servers_dict = {e["name"]: e for e in servers if isinstance(e, dict) and e.get("name")}
    # For codex: pass codex_name as name_transform so the sidecar lookup can match
    # whitespace-folded aliases to the original form stored by conductor_session_spec.
    name_xform = codex_name if client._acp_backend == ACP_BACKEND_CODEX else None
    servers_dict = check_and_filter_projection(key, servers_dict, name_transform=name_xform)
    servers[:] = list(servers_dict.values())
    voided_apps = record_mounted(key, mounted_names(servers_dict), spelled)
    if voided_apps:
        servers_dict = {
            a: e
            for a, e in servers_dict.items()
            if ":" not in a or a.split(":")[0] not in voided_apps
        }
        servers[:] = list(servers_dict.values())


def _with_own_ipc_pickups(client: AcpClient, servers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*servers* with this client's agent-socket pickups (``acp/ipc_pickup.py``).

    The sessions an ``AcpClient`` drives (opencode, goose and the other backends the
    shared runtime does not host) build their array here, so an enforced harness's
    ``kirocrew-core`` gets its pickup on this path as it does on the runtime's. Bound
    to this client's stub token and its own root pid, and dropped with the client.
    """
    client_ref = weakref.ref(client)

    def _own_root_pid() -> int | None:
        live_client = client_ref()
        if live_client is None:
            return None
        return live_client._pid  # pid-owner-ok: the client reads its own root

    return with_ipc_pickups(
        servers,
        backend=str(client.backend or ""),
        session_token=client._stub_session_token,
        runtime_pid=_own_root_pid,
        owner=client,
    )


def _mirrorless_member_mounts(self: AcpClient, stubbed: Collection[str]) -> list[dict[str, Any]]:
    """The member mounts of a backend with no mirror, which are its whole array.

    A mirror-less backend translates no spec, so the array Crew composes for it
    carries only what Crew adds on its own: the member session-control and panel
    entries. Empty for every backend outside both member sets, and for every
    non-member session but an ordinary pi one, which carries the spec's control
    plane (see the end of this function).

    The two switch-offs still bind, read from one parse of the spec and the
    global settings file. ``disabled`` reaches the appends as it does on a
    mirrored backend. A per-tool narrowing is recorded as UNHONOURED, so the
    whole server is withheld: no mirror translates the spec's deny set here, so
    nothing could refuse the narrowed tool once the server was mounted.

    Fail-closed: a spec that cannot be read mounts nothing from it.

    The same parse also answers the spec's ``"tools": []`` for a mirror-less host
    whose declared MCP projection is ``ProjectionKind.BROKER_ONLY`` (pi): no spec
    projection is written for it and the harness reads no spec of Crew's, so no
    mirror reports :attr:`SessionMcpProjection.zero_tools` there and nothing else
    could know the agent claims zero tools. Read here, beside the mounts, rather
    than by a second parse: a spec edited between two reads could otherwise mount
    by one generation and ban by another. It only RECORDS the answer;
    :attr:`_enforces_zero_tool_ban` decides whether this backend's permission
    requests are refused on it. kiro-cli's projection is ``NATIVE`` -- it reads its
    spec itself through ``--agent`` -- so it never reaches this record. An
    unreadable spec records False, the same as a mirror that could not parse.

    Who reads the spec is asked of the declared projection
    (``registry.PROJECTIONS``), the record that states it per backend, rather
    than of a membership set: the caller has already resolved that record
    through ``mirror_for``, so an undeclared backend raised before this point.

    The same host records the parsed spec too, as ``_session_agent_spec``: the spec
    this session CONSUMED, which ``confirm_member_projection`` digests against the
    saved intent. From this parse and no other, so the mounts, the ban and the
    confirmed spec are one generation. An unreadable spec records ``None``, which
    the confirmation refuses.

    On a MEMBER session the same parse also records the spec's ``tools`` allowlist,
    which :meth:`_pooled_mcp_servers` filters the broker stubs through: a mirror
    applies it to the stubs it places itself, and without it a stub the spec never
    references would reach pi beside a spec confirmed as consumed. A crewmate's
    worker records it too, member flag or not. Any other non-member session
    records none, so its stubs are unchanged.

    A crewmate's WORKER session on pi (``members.is_crewmate_worker_session``) is
    held the same way to the spec built for that session (the worker base plus its
    crewmate's file, ``session_mcp._crewmate_worker_spec``): its servers are mounted
    and its stubs pass that spec's allowlist, whatever ``member_context`` says. The
    same in-process identity (:func:`_keyed_pi_worker`) decides whether its stubs are
    looked up by its key at all, so the two cannot disagree. A worker whose
    kit cannot be read, or whose crewmate's file sets single-tool limits or
    ``hooks``, ``permissions`` or ``toolsSettings`` pi cannot carry, raises here
    rather than running as plain chat, as a mirrored host's projection does.
    """
    records_zero_tools = projection_for(self.backend).kind is ProjectionKind.BROKER_ONLY
    # A crewmate's WORKER session (see the docstring): positive identity, asked only
    # on the BROKER_ONLY host (pi), so every other backend's path is unchanged (H13).
    worker = False
    if records_zero_tools:
        # circular import: members' module graph is heavy; resolved at call time.
        from kiro_crew.members import is_crewmate_worker_session

        worker = is_crewmate_worker_session(self._session_key)
    # A worker's stubs are held to its spec's ``tools`` whatever ``member_context``
    # says: its keyed stub lookup does not read that flag.
    held_to_spec = worker or getattr(self, "member_context", False)
    if (
        not records_zero_tools
        and self.backend not in ACP_BACKENDS_MEMBER_DISPATCH
        and self.backend not in ACP_BACKENDS_MEMBER_PANEL
    ):
        return []
    if records_zero_tools:
        # Cleared before the read, so a re-resolve that fails keeps no older parse.
        # A member's stubs are cleared to granting nothing, so a read that fails
        # leaves them withheld; a non-member's to no filter, its stubs unchanged.
        self._session_agent_spec = None
        self._pi_switched_off_tools = frozenset()
        self._member_stub_allowlist = _GRANTS_NOTHING if held_to_spec else None
    # Decided before the worker's spec is read, so the conducting kit the projection
    # layers on follows the mount this composition makes.
    mounted = _predicted_dispatch_mount(self)
    try:
        from kiro_crew.acp.session_mcp import session_mcp_projection
        from kiro_crew.mate_spec_policy import applies_spec_policy

        def project(session_control_mounted: bool | None) -> SessionMcpProjection:
            return session_mcp_projection(
                self._agent,
                stub_server_names=stubbed,
                work_dir=self._work_dir,
                session_key=self._session_key or "",
                worker_tool_limits_honoured=self.backend in ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS,
                spec_policy_honoured=applies_spec_policy(self.backend),
                # What this start mounts for a crewmate's worker, so its kit follows it.
                session_control_mounted=session_control_mounted,
                # A Bot's own chat gets its extra servers on a host that carries a
                # per-session spec, whatever its agent (``_crewmate_conductor_spec``).
                bot_app_tools_carried=self.backend in ACP_BACKENDS_MATE_WORKER_KIT,
            )

        projection = project(mounted)
    except Exception:
        if worker:
            # A worker never runs without its kit: an unreadable kit, or single-tool
            # limits this host cannot carry, refuse the session as on a mirrored host.
            raise
        logger.warning(
            "session %s: agent spec unreadable, so no MCP server from it is mounted "
            "this session",
            self._session_key,
            exc_info=True,
        )
        if records_zero_tools:
            # The allowlist stays as cleared above: a member's grants nothing.
            self._spec_zero_tools = False
            # The pooled stubs still mount, so their switch-offs are read on their
            # own: the global settings file's at least (never raises).
            from kiro_crew.acp.session_mcp import session_mcp_disabled_tools

            self._pi_switched_off_tools = session_mcp_disabled_tools(
                self._agent, work_dir=self._work_dir
            )
        return []
    if records_zero_tools:
        self._spec_zero_tools = projection.zero_tools
        # Every tool switched off for this session, from the same parse: the pi
        # handoff hides each one on the server it hands over, a pooled stub included.
        self._pi_switched_off_tools = projection.disabled_tools
        self._session_agent_spec = projection.agent_spec
        if held_to_spec:
            # A missing spec references nothing either (stricter than a mirror's
            # "no spec, no filter"): its confirmation refuses, and the handoff is
            # written before it. A server with a tool switched off (in the spec or
            # the global settings) is withheld whole, as the member mounts below
            # are: pi carries no per-tool deny, so nothing could refuse that tool.
            narrowed_stubs = frozenset(server for server, _tool in projection.disabled_tools)
            self._member_stub_allowlist = (
                projection.allowlist._replace(
                    muted=frozenset(projection.allowlist.muted) | narrowed_stubs
                )
                if projection.agent_spec is not None
                else _GRANTS_NOTHING
            )
    if (
        self.backend not in ACP_BACKENDS_MEMBER_DISPATCH
        and self.backend not in ACP_BACKENDS_MEMBER_PANEL
    ):
        return []
    narrowed = frozenset(server for server, _tool in projection.disabled_tools)
    self._session_mcp_unhonoured = narrowed
    disabled = projection.disabled_servers
    members = append_member_goal_server(
        self,
        self._append_member_panel_server(
            self._append_member_dispatch_server([], narrowed, disabled, mounts=mounted),
            narrowed,
            disabled,
        ),
        projection.agent_spec,
        narrowed,
        disabled,
    )
    if mounted and not self._member_dispatch_mounted and records_zero_tools:
        # A withhold above took away the mount this start decided on, so the spec this
        # session consumes is projected again with no conducting kit; the kit changes
        # nothing the mounts or the stub allowlist above are built from.
        self._session_agent_spec = project(False).agent_spec
    # A BROKER_ONLY member host (pi) has no mirror to translate the agent spec's
    # OWN mcpServers, so without this a crewmate DM session carries only Crew's
    # member mounts above. ``projection.servers`` is that translation, from the
    # SAME parse and already filtered by the ``tools`` allowlist, the whole-server
    # ``disabled`` mute and registry mode -- the same list a mirrored harness
    # mounts. The spec servers lead, so the member mounts keep last-wins on a name
    # clash, as they do over a pooled stub. Scoped to the crewmate DM session the
    # gap is about -- the same ``is_member_session_key`` gate the member mounts
    # above ride -- and to a crewmate's worker, whose projection above is its own
    # per-session spec (``session_mcp._crewmate_worker_spec``). Any other pi session
    # (the main chat, a worker it opens) takes only Crew's own control plane from
    # that translation, with its identity, as a mirrored harness's chat does; which
    # of the spec's other servers it receives is a separate design question.
    # circular import: members' module graph is heavy; resolved at call time.
    from kiro_crew.mcp_cleanup import CONTROL_PLANE_SERVERS
    from kiro_crew.members import is_member_session_key

    out = members
    if records_zero_tools:
        mounted_spec = projection
        withheld = projection.withheld
        if not (worker or is_member_session_key(self._session_key)):
            mounted_spec = projection._replace(
                servers=[e for e in projection.servers if e.get("name") in CONTROL_PLANE_SERVERS]
            )
            # Only the spec's control plane is this session's to be withheld.
            withheld = tuple(w for w in withheld if w[0] in CONTROL_PLANE_SERVERS)
        out = self._broker_only_spec_mounts(mounted_spec) + members
        if self.backend in ACP_BACKENDS_CREW_OAUTH_BRIDGE:
            out = _with_crew_connections(self, projection, out)
        # For the report (:meth:`_begin_session_report`): the array's own withholds, and
        # each server withheld for a switched-off tool: by the spec mounts above, or, on
        # a held session, as the pooled stub its spec entry gave way to (muted above).
        carried = {e.get("name") for e in mounted_spec.servers}
        if held_to_spec:
            carried |= set(stubbed)
        limited = [(name, WITHHELD_TOOL_LIMIT) for name in sorted(narrowed) if name in carried]
        delivered = {e.get("name") for e in out}
        self._mcp_withheld = tuple(w for w in (*withheld, *limited) if w[0] not in delivered)
    return out


def _with_crew_connections(
    client: AcpClient, projection: SessionMcpProjection, out: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """*out* led by the spec's Crew-owned Connections as bridge elements (pi).

    A BROKER_ONLY host's ordinary session receives no spec server otherwise but
    Crew's own control plane; a Crew-owned Connection is the one exception (RFC
    row 3f). Withheld when a tool of it is switched off,
    as :meth:`_broker_only_spec_mounts` withholds. A same-named server in pi's own
    ``mcp.json`` is the gate extension's to refuse and report (its registration
    receipt names ``mcp_json``), as for every other server Crew hands pi.
    """
    from kiro_crew.acp import kas_env_launch

    narrowed = {server for server, _tool in projection.disabled_tools}
    # Every remote element is offered: bridge_array keeps only those Crew owns
    # (a registry card, or an owner-added server whose grant Crew holds).
    wanted = [
        e for e in projection.servers if isinstance(e, dict) and e.get("name") not in narrowed
    ]
    if not wanted:
        return out
    bridged, written = kas_env_launch.bridge_array(
        wanted,
        backend=client.backend,
        session_key=client._session_key or "",
        agent_id=client._agent,
    )
    client._crew_bridge_snapshots = [*getattr(client, "_crew_bridge_snapshots", []), *written]
    shims = [s for s, e in zip(bridged, wanted) if s is not e]
    names = {s["name"] for s in shims}
    return [*shims, *(e for e in out if e.get("name") not in names)]


def _broker_only_spec_mounts(
    self: AcpClient, projection: SessionMcpProjection
) -> list[dict[str, Any]]:
    """The agent spec's own MCP servers, for a BROKER_ONLY host (pi).

    ``projection.servers`` is the spec translated once by
    :func:`session_mcp_projection`, already narrowed by the ``tools`` allowlist and
    the whole-server ``disabled`` mute, with Crew's control plane REPLACED from the
    managed source (so a hand-edited ``kirocrew-core`` command never reaches pi).
    The pi handoff carries these elements to the gate extension, which registers
    each with pi's built-in MCP support -- the same servers a mirrored harness
    mounts, no server the spec does not already declare.

    Two kinds of server are withheld here:

    * a server with ANY switched-off tool (``disabledTools`` in the spec or a tool
      turned off in the global settings file). pi has NO per-tool deny channel of
      its own, and the mirror-less path fills no ``_spec_denied_tools`` for a later
      per-call refusal, so a narrowed server handed to pi would make the
      switched-off tool reachable with nothing to refuse the call. The whole server
      is withheld, the control plane INCLUDED -- ``kirocrew-core`` with a tool
      switched off stays off too. This is ``frozenset(server for server, _tool in
      projection.disabled_tools)``, NOT ``projection.restricted``: the latter
      exempts the control plane (a backend with a per-call deny refuses the narrowed
      tool there), which pi cannot do.
    * Crew's own IDENTITY-BOUND servers (``kirocrew-dashboard``, ``kirocrew-panel``
      -- every managed server except the control plane). An element the spec
      describes cannot carry this session's credential, so these are withheld from
      the spec-described half and re-added WITH identity by the member mounts; the
      mirror does exactly this (``opencode.session_projection``). Emitting the
      spec's copy too would mount the server twice, unrestricted.

    What is left rides the spec's own command, args and env. Crew's control plane
    (``kirocrew-core`` / ``kirocrew-cron``) is the one part that carries THIS
    session's identity, resolved live rather than read from the spec, the same env
    :func:`control_plane_identity_env` puts on every other harness's control plane.

    Empty when the spec declares no servers, so a pi member whose spec adds nothing
    composes only the member mounts beside this.
    """
    from kiro_crew.mcp_cleanup import CONTROL_PLANE_SERVERS
    from kiro_crew.providers.mirrors.identity import (
        control_plane_identity_env,
        identity_bound_crew_servers,
        with_env,
    )

    # Every server with a switched-off tool, control plane included: pi has no
    # per-call deny, so the whole server is withheld. Not gated on
    # ``_withhold_is_the_only_deny_channel``, which answers a narrower question
    # (and False for pi, whose ``PerToolDeny`` is None) and would leave the
    # narrowed server mounted whole.
    narrowed = frozenset(server for server, _tool in projection.disabled_tools)
    identity = control_plane_identity_env(
        self._session_key or "",
        self._channel_id or "",
        label="pi",
        session_token=self._stub_session_token,
    )
    out: list[dict[str, Any]] = []
    for element in projection.servers:
        if not isinstance(element, dict):
            continue
        name = str(element.get("name") or "")
        if name in narrowed:
            logger.warning(
                "session %s: one of %r's tools is switched off and this backend "
                "has no channel to refuse a call to it, so the spec server is withheld -- "
                "stop narrowing that server to restore it",
                self._session_key,
                name,
            )
            continue
        # An identity-bound Crew server (dashboard/panel): the member mounts add it
        # with this session's identity, so the spec's identity-less copy is dropped.
        if name in identity_bound_crew_servers():
            continue
        if identity and name in CONTROL_PLANE_SERVERS:
            element = with_env(element, identity)
        out.append(element)
    return out


def _pooled_broker_stubs(self: AcpClient) -> list[dict[str, Any]]:
    """The raw broker stubs for this session, with no per-backend narrowing.

    On a mirrored backend, and on pi for a worker this process has noted
    (:func:`_keyed_pi_worker`), a crewmate's worker resolves its stubs by its own
    session key (``session_servers.pooled_session_servers``), never by name.

    Split from :meth:`_pooled_mcp_servers` so codex can take them through its
    own withholding rules while that method keeps returning ``[]`` for codex at
    the shared call site. Blocking; both callers are already off the loop.

    Each entry carries this client's stub session token, which is what a
    claim names so gatewayd re-targets the stubs of THIS session. One client
    drives one kiro-cli process serving one session at a time, so the token
    is per client and is re-bound — not re-minted — by every ``rekey()``.
    """
    from kiro_crew.mcp_gateway.session_confinement import is_per_chat_env

    pooled = pooled_session_servers(
        self._mcp_gateway_overlay,
        self._agent,
        self._channel_id,
        **overlay_project_scope(self.backend, self._work_dir),
        worker_session_key=(
            self._session_key if self.backend in MIRRORS or _keyed_pi_worker(self) else None
        ),
    )
    if runtime_fabric_on():
        from kiro_crew.acp.mcp_array_fabric import without_spec_side  # noqa: PLC0415

        pooled = without_spec_side(self, pooled)
    return attach_stub_session_token(
        pooled,
        self._stub_session_token,
        # Absent on a client built without one (no extra env, so no mark).
        per_chat=is_per_chat_env(getattr(self, "_extra_env", None)),
    )


def _append_member_dispatch_server(
    self: AcpClient,
    servers: list[dict[str, Any]],
    restricted: Collection[str] = (),
    disabled: Collection[str] = (),
    mounts: bool | None = None,
) -> list[dict[str, Any]]:
    """Mount the dashboard session-control server into a member DM session.

    *mounts* is a crewmate worker's own answer for this start
    (:func:`_predicted_dispatch_mount`), the one its spec's kit was projected on, so
    the composition decides that worker's mount once; the withholds below can only
    take it away. ``None``, every other session, decides here.

    Session-level and additive: the on-disk agent spec is untouched, so every
    other session on the same agent keeps its ordinary tool set. The entry
    carries ``KIROCREW_SESSION_KEY`` for strict identity — the same value this
    client already exports to the child process env.

    The permission-surface precondition is asked of the BACKEND's ROUTING --
    ``acp_tool_gate.is_enforced`` -- rather than read off
    ``_claude_settings_authored`` alone. That flag answers one harness's question:
    claude declares a routing this core does not enforce, so owning
    ``settings.local.json`` is what stands in for the read-back it lacks, and
    appending session control onto a surface Crew does not own would hand a
    pre-approvable file exactly the tools the mirror's withhold keeps off it. A
    harness whose routing IS enforced cannot satisfy that flag and does not need
    to -- its session is refused before its first prompt unless the gate arms --
    and its mirror documents the flag as accepted-and-ignored (see
    ``providers/mirrors/opencode.py``), so reading the flag there would withhold
    every member's tools on the strength of a condition that cannot describe the
    backend.

    A whole-server ``disabled`` on the dashboard server stops the mount outright,
    for every backend and with no second channel to weigh: ``disabled`` has no
    per-tool or per-call form, so a harness handed the server cannot refuse a call
    to it, and the ``tools`` allowlist that keeps it out of the spec-described half
    of the array does not reach an element this method appends itself. Mounting it
    anyway would make the operator's switch-off of session control a no-op for the
    one session type that holds the strongest tools Crew hands out.

    The other composer answers alike: ``AcpRuntime`` asks
    ``session_mcp.session_mcp_server_is_disabled`` on its create and resume paths,
    so a member session on an ``ACP_BACKENDS_ACP_RUNTIME`` host (codex, KAS) gets
    the same answer this method gives. It asks through that reader rather than
    through a field on the projection because half of those hosts have no mirror to
    carry one -- KAS projects through ``acp.kas_agents``, not an array.

    A per-tool restriction on the dashboard server is the second precondition,
    and it is the one this method can UNDO rather than merely fail: the projection
    withholds a narrowed server (*restricted*), and on a backend whose
    ``registry.PerToolDeny`` is ``WHOLE_SERVER`` that withhold is the ONLY
    enforcement there is -- no rule in a file the harness reads, and no per-call
    identity Crew can refuse by. Appending the entry back would make a tool the
    operator switched off callable again. So the mount is withheld instead and the
    thread runs as plain chat. A backend with a second channel keeps its mount:
    codex refuses the call at permission time from ``denied_tools``, and claude's
    deny rules refuse it inside the adapter.

    Both halves of a session's array must agree about this. ``AcpRuntime`` mounts
    the same entry on the resume and create paths, and :meth:`_foreign_mcp_identity`
    judges a trusted tool identity against the array THIS method returns -- scoped to
    ``ACP_BACKENDS_SESSION_MCP_ARRAY``, and reached only from
    :meth:`_refuse_identity_drift`, whose own gate is ``ACP_BACKENDS_META_IDENTITY``
    (goose alone today, so no backend mounted here runs it yet). A backend that later
    joins that set and mounts the server on one path while this one withholds it would
    refuse every dispatch call as a drifted server rather than run a plain chat.
    """
    # What this client's previous composition answered (``None`` before its first),
    # read before every exit below resets it to answer for THIS composition, so the
    # context builder can teach the session_* tools only to a session that holds
    # them (see :attr:`member_dispatch_mounted`).
    started = getattr(self, "_member_dispatch_mounted", None)
    self._member_dispatch_mounted = False
    if self.backend not in ACP_BACKENDS_MEMBER_DISPATCH:
        return servers
    # circular import: members' module graph is heavy; resolved at call time.
    from kiro_crew.members import (
        MEMBER_DISPATCH_SERVER,
        is_member_session_key,
        member_dispatch_session_server,
        mounts_session_control,
    )

    # A member DM, or a Bot worker that conducts: the one predicate the runtime's
    # create and load paths key on too (``acp_runtime_start._member_session_key``).
    # A worker this client already composed plain stays unmounted when it composes
    # again (a respawn or relaunch inside a turn, after admission checked its approval
    # mode against the Bot's Profile), so the session-control mount arrives only with a
    # new client, at a start, as the KAS re-inject keeps it (``session_provider_mcp_reinject``).
    # A crewmate's worker arrives with that answer already read (*mounts*).
    if mounts is None:
        mounts = is_member_session_key(self._session_key) or (
            started is not False and mounts_session_control(self._session_key)
        )
    if not mounts:
        return servers
    session_key = self._session_key or ""
    if self._member_mount_withheld(MEMBER_DISPATCH_SERVER, "session control", restricted, disabled):
        return servers
    entry = member_dispatch_session_server(session_key, self._stub_session_token)
    if entry is None:
        logger.warning(
            "member session %s: dashboard server unresolved -- the DM thread "
            "runs as plain chat this session",
            self._session_key,
        )
        return servers
    self._member_dispatch_mounted = True
    return [e for e in servers if e.get("name") != entry["name"]] + [entry]


def _member_mount_withheld(
    self: AcpClient,
    server_name: str,
    capability: str,
    restricted: Collection[str],
    disabled: Collection[str],
) -> bool:
    """Whether a member session-array append must be withheld for *server_name*.

    The three preconditions :meth:`_append_member_dispatch_server` documents at
    length, asked once so both member mounts answer them the same way. Each is
    about the array, not about which capability rides it: a whole-server
    ``disabled``, a per-tool restriction on a backend where withholding is the
    only deny channel there is, and a permission surface Crew does not own.

    *capability* is the phrase the log uses for what the session loses, because
    that is the only part that differs between the two mounts.

    A spec that declares ``"tools": []`` (``_spec_zero_tools``, which this
    composition recorded before any append runs) withholds every member mount
    first: such a session gets no tools, so a claude envelope carrying one is
    refused (``refuse_claude_zero_tool_mounts``), and on a backend that refuses each
    call instead the mount would only teach tools that never run.
    """
    if getattr(self, "_spec_zero_tools", False):
        logger.info(
            'member session %s: the agent spec declares "tools": [], so %s is not mounted',
            self._session_key,
            capability,
        )
        return True
    if server_name in disabled:
        logger.warning(
            "member session %s: %s is switched off for this session (disabled), so "
            "%s is not mounted -- no backend can refuse a call to a server it was "
            "handed, and mounting it would undo that switch; re-enable that server "
            "to restore it",
            self._session_key,
            server_name,
            capability,
        )
        return True
    if server_name in getattr(self, "_session_mcp_unhonoured", frozenset()):
        logger.warning(
            "member session %s: one of %s's tools is switched off and this session "
            "could not put that restriction in force, so the projection withheld the "
            "server and mounting it here would make that tool reachable again; %s is "
            "not mounted",
            self._session_key,
            server_name,
            capability,
        )
        return True
    if server_name in restricted and self._withhold_is_the_only_deny_channel():
        logger.warning(
            "member session %s: one of %s's tools is switched off and this backend has "
            "no channel to refuse a call to it, so the projection withheld the server "
            "and mounting it here would make that tool reachable again; %s is not "
            "mounted, so stop narrowing that server to restore it",
            self._session_key,
            server_name,
            capability,
        )
        return True
    # An unenforced routing is the ONLY case the governed-surface fallback answers
    # for; see the precondition paragraph above for why an enforced one must not
    # read it.
    if not acp_tool_gate.is_enforced(self.backend) and not self._permission_surface_governed:
        logger.warning(
            "member session %s: permission surface not Crew-owned -- %s is not mounted",
            self._session_key,
            capability,
        )
        return True
    return False


def _append_member_panel_server(
    self: AcpClient,
    servers: list[dict[str, Any]],
    restricted: Collection[str] = (),
    disabled: Collection[str] = (),
) -> list[dict[str, Any]]:
    """Mount the crew-panel server into a member DM session.

    The sibling of :meth:`_append_member_dispatch_server` and subject to the
    same three array-level preconditions, through the one reader
    :meth:`_member_mount_withheld`. One addition: ``agent.crew_panel``, the
    operator's single withdrawal of the capability, read fail-closed.

    Its own append rather than a widening of the dispatch one, because the two
    capabilities are assigned per server and withdrawn by separate switches: a
    member may hold session control without a panel, or a panel without session
    control, and each mount must answer for itself. For the same reason the
    backend question is read from :data:`ACP_BACKENDS_MEMBER_PANEL`, whose
    membership is argued for THIS capability: harness support for session
    control establishes nothing about the panel (harness-parity H6), so
    reusing the dispatch set would grant one capability on another's evidence.
    """
    if self.backend not in ACP_BACKENDS_MEMBER_PANEL:
        return servers
    # circular import: members' module graph is heavy; resolved at call time.
    from kiro_crew.members import (
        MEMBER_PANEL_SERVER,
        crew_panel_enabled,
        is_member_session_key,
        member_panel_session_server,
    )

    if not is_member_session_key(self._session_key):
        return servers
    if not crew_panel_enabled():
        logger.info(
            "member session %s: agent.crew_panel is off, so the crew panel is not "
            "mounted; the member keeps its other tools",
            self._session_key,
        )
        return servers
    if self._member_mount_withheld(MEMBER_PANEL_SERVER, "the crew panel", restricted, disabled):
        return servers
    entry = member_panel_session_server(self._session_key or "", self._stub_session_token)
    if entry is None:
        logger.warning(
            "member session %s: panel server unresolved -- the member runs without "
            "a panel this session",
            self._session_key,
        )
        return servers
    return [e for e in servers if e.get("name") != entry["name"]] + [entry]


def _withhold_is_the_only_deny_channel(self: AcpClient) -> bool:
    """Whether withholding a server is this backend's ONLY per-tool deny channel.

    Read from the declaration each mirror already publishes
    (``registry.PerToolDeny``) rather than from a second membership set, so a
    backend cannot answer one way here and another way in the projection that
    performs the withhold.

    Fail-CLOSED on a backend with no declaration at all: ``projection_for`` raises
    for one, and "no declared deny channel" is exactly the case where re-adding a
    withheld server cannot be shown to be safe. The cost of being wrong in this
    direction is a member thread that runs as plain chat.
    """
    from kiro_crew.providers.mirrors import PerToolDeny, projection_for

    try:
        return projection_for(self.backend).per_tool_deny is PerToolDeny.WHOLE_SERVER
    except Exception:
        logger.warning(
            "member session %s: backend %r declares no MCP projection, so its per-tool "
            "deny channel is unknown; treating a withheld server as un-re-addable",
            self._session_key,
            self.backend,
            exc_info=True,
        )
        return True


def _read_mcp_ref_spec(self: AcpClient) -> dict[str, Any] | None:
    """Snapshot this session's agent spec for the unresolved-ref guard.

    Blocking (reads the spec), so the spawn path runs it off the loop; the
    guard itself then only reads what this left behind.

    Best-effort by construction: every failure resolves to ``None``, which
    makes the detector silent rather than making the spawn fail. That is not
    politeness, it is the H13 constraint spelled out -- this runs on EVERY
    backend's construction path including kiro-cli's, and a diagnostic that
    can fail a session is a worse defect than the one it detects.
    """
    try:
        return agent_spec_snapshot(self._agent, work_dir=self._work_dir)
    except Exception:
        logger.debug("unresolved-ref guard: agent spec unreadable", exc_info=True)
        return None


def _guard_unresolved_mcp_refs(self: AcpClient, wire_servers: Any) -> None:
    """Warn when the spec's ``@server`` refs name nothing in Crew's projection.

    The one place the answer can be known: *wire_servers* is the FINAL array
    -- spec projection plus the broker stubs -- so this is the last point
    before ``session/new`` at which "the spec asked for it" and "Crew's
    projection carries it" can be compared at all.

    Called for every backend, not just the ones with a mirror. The defect it
    detects has landed on three harnesses already
    (``providers/mirrors/README.md``), so a check that only ran on the harness
    someone had already thought about would be the same omission a fourth
    time. A host that mounts the spec's own ``mcpServers`` off the wire
    (``ACP_BACKENDS_SPEC_SERVERS_OFF_WIRE``: kiro-cli loads them via
    ``--agent``) is judged against the spec's definition instead of the array,
    which the detector resolves from the backend id.

    Synchronous, in-memory and non-raising, in that order of importance: the
    composition site is shared with kiro-cli, so this adds no scheduling point
    and no failure mode to that backend's path (harness-parity H13). It also
    changes NOTHING -- not the array, not the session's fate. A ref naming
    nothing is a configuration fact, and the complaint about this defect class
    was that it was invisible, not that it was tolerated.
    """
    spec = self._mcp_ref_spec
    if spec is None:
        # No snapshot: either the spawn path did not warm one (a client driven
        # straight into session/new by a test) or the spec was unreadable.
        # Reading it here would be the disk touch this site must not have.
        return
    # A server this attempt pruned as unstartable IS configured: the report
    # already names it as failed with its reason, and a second row calling it
    # unconfigured would send the user after the projection instead of the
    # command.
    pruned = getattr(self, "_mcp_pruned_names", ())
    sent = wire_servers
    if pruned and isinstance(wire_servers, (list, tuple)):
        wire_servers = [*wire_servers, *({"name": name} for name in pruned)]
    try:
        ref_spec = spec
        if runtime_fabric_on():
            # A server the selection withheld is not missing: judge the narrowed refs.
            from kiro_crew.acp.mcp_array_fabric import narrowed_ref_spec  # noqa: PLC0415

            ref_spec = narrowed_ref_spec(self, spec)
        unresolved = warn_unresolved_server_refs(
            ref_spec,
            wire_servers,
            backend=self.backend,
            agent=self._agent,
            gateway_enabled=self._mcp_gateway_overlay is not None,
            mcp_json=self._mcp_json_names,
        )
        if unresolved:
            self._mcp_report.record_unresolved_refs(unresolved)
    except Exception:
        logger.debug("unresolved-ref guard: evaluation failed", exc_info=True)
    try:
        header_refs, omitted = warn_remote_header_secret_refs(
            spec, wire_servers, backend=self.backend, agent=self._agent
        )
        if header_refs:
            self._mcp_report.record_header_secret_refs(header_refs, omitted)
    except Exception:
        logger.debug("remote-header guard: evaluation failed", exc_info=True)
    try:
        env_refs, env_omitted = warn_unset_env_placeholders(
            spec,
            sent,  # a pruned server never starts, so its env reaches no process
            backend=self.backend,
            agent=self._agent,
            child_env=self._child_env_names,
        )
        if env_refs:
            self._mcp_report.record_env_placeholder_refs(env_refs, env_omitted)
    except Exception:
        logger.debug("env-placeholder guard: evaluation failed", exc_info=True)
    try:
        # The same spec names the servers an unattended run waits for, but only
        # on kiro-cli: it launches the spec's own servers (via --agent), and the
        # mcp.json ones the spec opts in to, and reports each one's start.
        # Elsewhere a spec server may be held back or never report, and every
        # run would wait out the bound for nothing.
        if self.backend == ACP_BACKEND_KIRO:
            self._mcp_report.record_declared(spec, self._mcp_json_names)
    except Exception:
        logger.debug("declared MCP servers: spec unreadable", exc_info=True)


def _session_mcp_servers(self: AcpClient) -> list[dict[str, Any]]:
    """MCP server array passed to this session's ``session/new`` / ``session/load``.

    Empty for kiro-cli, which receives the same servers through ``--agent``.
    For a harness in ``ACP_BACKENDS_SESSION_MCP_ARRAY`` the array is the ONLY
    channel — the adapter reads no agent spec of CREW'S — so it is built by
    translating this session's agent spec (see
    :mod:`kiro_crew.acp.session_mcp`). "Of Crew's" is the load-bearing half:
    codex-acp does load a config file of its own, and being a member says only
    that this array is the sole channel from HERE to there.

    **In-memory, and deliberately so.** The translation reads disk, but it
    runs once per spawn in :meth:`_resolve_session_mcp_servers` and lands in
    ``_session_mcp_cache``; this accessor only hands the cached list out. That
    is what keeps the shared session-params call site synchronous: awaiting an
    executor hop there would put a new scheduling and failure point on EVERY
    backend's construction path — kiro-cli included, which returns ``[]``
    here and needs no I/O at all — and the kiro path is not allowed to change
    in service of an adapter (harness-parity H13).

    Asks the capability set rather than ``self._is_claude`` on purpose: where a
    harness gets its MCP servers is a property of its transport, not of its
    vendor, so the next such adapter joins the set instead of adding a second
    branch here (harness-parity H6). The set check comes FIRST, so a harness
    outside it returns before the cache is ever consulted and can never be
    made to read a spec.

    A cold cache resolves inline rather than returning nothing: a set member
    whose spawn path does not pre-warm would otherwise come up with zero
    tools, which is the exact defect this module exists to fix. That costs a
    brief blocking read on the loop, which is why the spawn path warms it.

    Per-spawn freshness is preserved: ``_reset_state`` clears the cache, so an
    MCP install or toggle takes effect on the next session with no gateway
    restart.
    """
    if self.backend not in ACP_BACKENDS_SESSION_MCP_ARRAY:
        return []
    if self._session_mcp_cache is None:
        self._session_mcp_cache = self._resolve_session_mcp_servers()
    return list(self._session_mcp_cache)


def _mimocode_session_mcp_servers(self: AcpClient) -> list:
    """MCP server array passed to a MiMo Code ``session/new`` / ``session/load``.

    The MiMo Code twin of ``OpencodeAcpClient._opencode_session_mcp_servers``, on the same
    grounds and measured rather than inherited: ``mimo acp`` reads no agent spec of
    Crew's, and driven on 0.1.15 it mounted the element
    ``acp.session_mcp.acp_server_element`` emits, listed its tools and completed a
    call to one (``test/fixtures/acp_frames/mimocode/mcp-stdio-mount-live.jsonl``).
    Kept as its own seam for the reason the opencode one is: an edition may
    override it.
    """
    return self._session_mcp_servers()


def _copilot_session_mcp_servers(self: AcpClient) -> list:
    """MCP server array passed to a Copilot CLI ``session/new`` / ``session/load``.

    The copilot twin of :meth:`_deepseek_session_mcp_servers`: ``copilot --acp``
    reads no ``~/.kiro/agents/<name>.json``, and with copilot in ``MIRRORS``
    :meth:`_pooled_mcp_servers` answers ``[]`` for it, so this array is the only
    route for Crew's own tools, the spec's servers and a member session's own
    mounts. The stdio element is measured end to end for this harness
    (``test/fixtures/acp_frames/copilot/mcp-stdio-mount-live.jsonl``).

    In-memory only. The spawn path warms ``_session_mcp_cache`` off the loop, so
    this accessor adds no scheduling or failure point to a call site shared with
    kiro-cli (harness-parity H13).
    """
    return self._session_mcp_servers()


def _antigravity_session_mcp_servers(self: AcpClient) -> list:
    """MCP server array passed to an antigravity ``session/new`` / ``session/load``.

    The antigravity twin of :meth:`_copilot_session_mcp_servers`: the member's
    projected servers, unchanged. A named seam rather than a bare
    :meth:`_session_mcp_servers` call at the splice, so the wire composition keeps
    one gated per-harness hook per harness (an edition can override this one
    alone, and harness-parity H6 sees it). In-memory only, so this accessor adds
    no scheduling or failure point to a call site shared with kiro-cli
    (harness-parity H13).
    """
    return self._session_mcp_servers()


def _pi_session_mcp_servers(self: AcpClient) -> list:
    """MCP server array passed to a pi ``session/new`` / ``session/load``.

    The composition of :meth:`_mirrorless_member_mounts`: pi has no mirror, so
    Crew's pooled tools arrive through the shared broker append.
    pi-acp stores the wire array and never forwards it, so what MOUNTS these
    servers is the handoff file the spawn wrote from the same composition
    (:func:`kiro_crew.acp.harness.pi.pi_mcp_handoff_payload`). The wire copy is
    what the session report reads its roster from. In-memory only.
    """
    return self._session_mcp_servers()


async def _republish_pi_mcp_handoff(self: AcpClient) -> None:
    """Rewrite the MCP handoff file before a request that starts a pi process.

    pi-acp starts pi on ``session/load`` and on ``session/new``, and a load that
    fails falls through to a new session on the same adapter, so the file has to
    be present for each. The extension removes it after reading where its
    sandbox lets it. Off-loop: a file write.
    """
    from kiro_crew.acp.harness.pi import publish_pi_mcp_handoff

    path, payload = getattr(self, "_pi_mcp_handoff", ("", b""))
    if path and self._pi_gate_nonce:
        await asyncio.to_thread(discard_registration, self.work_scratch_dir, self._pi_gate_nonce)
        await asyncio.to_thread(publish_pi_mcp_handoff, self._pi_gate_nonce, payload)


async def _claim_stubs_before_session(self: AcpClient) -> None:
    """Bind this session's stub token before a request that starts its stubs.

    ``session/new`` and ``session/load`` start the session's broker stubs, and a
    harness lists their tools while it serves that request. A pooled backend can
    read the session's tool policy only after a claim binds the stubs' token and
    the token's signed mapping names the session, so both are done here and
    awaited, as the shared runtime does before ``session/new``. Left to the first
    turn, they land after the listing, which then goes out unfiltered.

    A warm-pool worker has no session key yet, so its first claim is ``rekey()``'s,
    as on the shared runtime.
    """
    if self._mcp_gateway_socket and self._session_key and self._process is not None:
        await asyncio.to_thread(publish_session_token, self._stub_session_token, self._session_key)
        await send_claim(
            self._mcp_gateway_socket,
            self._process.pid,
            self._session_key,
            self._channel_id,
            self._stub_session_token,
        )


async def _discard_pi_mcp_handoff(self: AcpClient) -> None:
    """Remove the MCP handoff file and forget it. Off-loop: an unlink."""
    from kiro_crew.acp.harness.pi import discard_pi_mcp_handoff

    path, _payload = getattr(self, "_pi_mcp_handoff", ("", b""))
    self._pi_mcp_handoff = ("", b"")
    if path:
        await asyncio.to_thread(discard_pi_mcp_handoff, path)


async def _discard_copilot_mcp_config(self: AcpClient) -> None:
    """Remove this session's Copilot CLI launch MCP config and forget it.

    Copilot CLI reads the file when its process starts, so once the session exists
    nothing reads it again, and it carries a session credential. Off-loop: an unlink.
    """
    from kiro_crew.acp.harness.copilot import discard_copilot_mcp_config

    path = getattr(self, "_copilot_mcp_config_path", "")
    self._copilot_mcp_config_path = ""
    if path:
        await asyncio.to_thread(discard_copilot_mcp_config, path)


def _invalidate_session_mcp_projection(self: AcpClient) -> None:
    """Drop the MCP array, the spec snapshot that authorized it, and the
    member-projection verdict recorded against it.

    NOT ``_session_agent_spec``: that names what the host's live session
    consumed, and the re-seed which calls this runs DURING the start whose
    confirmation reads it (see :meth:`confirm_member_projection`). It is dropped
    with the session, in ``_reset_state``.
    """
    self._session_mcp_cache = None
    self._session_mcp_snapshot = None
    self._loaded_capability_template = ""
    self._capability_projection_gaps = ()


async def _prepare_session_mcp(self: AcpClient) -> None:
    """Warm this session's ``mcpServers`` array off the loop, for its host's launch.

    A host whose array is the session's tool surface asks for this at its own
    point in the launch (:mod:`kiro_crew.acp.harness`). Correctness does not depend
    on it -- :meth:`_session_mcp_servers` resolves a cold cache itself -- the warm
    is what keeps the disk read off the loop.
    """
    self._session_mcp_cache = await asyncio.to_thread(self._resolve_session_mcp_servers)


def _mcp_timeout_progress(self: AcpClient, expected: object) -> str:
    """Summarize the MCP notifications buffered during a stalled session start."""

    def clean(value: object, cap: int = 64) -> str:
        text, _ = redact_exfiltration_urls(str(value or ""))
        text, _ = redact_credentials(text)
        return "".join(ch for ch in " ".join(text.split()) if ch.isprintable())[:cap]

    roster = [
        clean(item.get("name"))
        for item in (expected if isinstance(expected, list) else [])
        if isinstance(item, dict) and item.get("name")
    ]
    ready: set[str] = set()
    failed: dict[str, str] = {}
    auth: set[str] = set()
    # Ready / failed count only THIS attempt's frames: a timed-out
    # ``session/load`` leaves its ``server_initialized`` frames in the
    # buffer (``_drain_notifications`` clears it only at the end of
    # ``_initialize_session``), and the ``session/new`` fallback would
    # otherwise report them as its own progress -- and, with a complete
    # roster, assert the stall is not in those servers on stale evidence.
    # ``_begin_session_report`` moves the floor at the start of every
    # attempt. An OAuth request is NOT floored, the same rule
    # ``_drain_notifications`` applies to its capture: an authorization the
    # failed attempt asked for is still one the user has to answer.
    floor = self._mcp_report_frame_floor
    for idx, msg in enumerate(self._mcp_notifications):
        params = msg.params if isinstance(msg.params, dict) else {}
        name = clean(params.get("serverName") or params.get("name"))
        if not name:
            continue
        if msg.is_method(METHOD_MCP_OAUTH_REQUEST):
            auth.add(name)
        elif idx < floor:
            continue
        elif msg.is_method(METHOD_MCP_SERVER_INITIALIZED):
            ready.add(name)
        elif msg.is_method(METHOD_MCP_SERVER_INIT_FAILURE):
            failed[name] = clean(params.get("error"), 120)

    def names(values: list[str]) -> str:
        head = values[:8]
        suffix = f" (+{len(values) - 8} more)" if len(values) > 8 else ""
        return ", ".join(head) + suffix

    reported = ready | set(failed)
    # "session-injected", and a note once the roster is complete: the same
    # wording as AcpRuntime._mcp_init_progress, for the same reason -- a bare
    # ``N/N MCP server(s) reported`` read as an MCP verdict it never was.
    parts: list[str] = []
    if roster:
        parts.append(
            f"{len(reported & set(roster))}/{len(roster)} session-injected "
            "MCP server(s) reported"
        )
        missing = [name for name in roster if name not in reported]
        if missing:
            parts.append(f"no report from {names(missing)}")
        elif not set(failed) & set(roster):
            # Same rule as the runtime: the verdict is withheld when a roster
            # member reported an init failure, which the ``failed:`` bucket
            # names.
            parts.append(MCP_ROSTER_COMPLETE_NOTE)
    else:
        # No roster to attribute against (an empty or absent ``mcpServers``):
        # the reports belong to the agent spec's own servers, so the count is
        # not labelled "session-injected" -- but it is still reported, the
        # same way as the runtime, instead of the timeout reading as a bare
        # budget.
        parts.append(f"{len(reported)} MCP server report(s), roster unknown")
    if failed:
        parts.append(
            "failed: "
            + names([f"{name} ({error})" if error else name for name, error in failed.items()])
        )
    if auth:
        parts.append(f"awaiting authorization: {names(sorted(auth))}")
    return "; ".join(parts)


def pop_pending_oauth_requests(self: AcpClient) -> list[dict[str, str]]:
    """Drain and return MCP OAuth requests captured during session init.

    Each entry has keys ``serverName`` and ``oauthUrl``. Callers (typically
    the dashboard chat runner) surface these to the UI as an Authorize
    prompt — kiro-cli's local callback handles the rest of the OAuth flow.
    """
    out = list(self._pending_oauth_requests)
    self._pending_oauth_requests.clear()
    return out


def _begin_session_report(self: AcpClient, servers: Any) -> None:
    """Start the MCP report for a new session attempt.

    A failed ``session/load`` still buffers the notifications it received
    before it raised, and the client then falls back to ``session/new``.
    Replaying those frames into the replacement session's report would
    attribute a server to a session that never came up — the same
    cross-attempt leak ``begin_session`` closes for the derived buckets, one
    layer earlier.

    The buffer itself is NOT cleared: it is shared with the OAuth and
    config-option captures, and an authorization request from the failed
    attempt is still one the user has to answer. Only the report's view is
    floored.
    """
    self._mcp_report_frame_floor = len(self._mcp_notifications)
    self._mcp_report.begin_session(servers)
    # What the session-open mount check compares against, once the session
    # exists (:meth:`_start_mount_check`), and when this attempt went out.
    self._mcp_mount_servers = servers if isinstance(servers, list) else []
    self._mcp_mount_opened_at = time.time()
    # AFTER the clear: a server the array build left out is this attempt's own
    # failure, and recording it first would erase it.
    pruned, self._mcp_pruned = getattr(self, "_mcp_pruned", ()), ()
    omitted, self._mcp_pruned_omitted = getattr(self, "_mcp_pruned_omitted", 0), 0
    # The spec writer's drops and a seed lag's whole array are left out of every attempt
    # alike, so they are read, not consumed. The array never carries one, so none
    # repeats a pruned name.
    pruned = (
        *pruned,
        *getattr(self, "_mcp_spec_dropped", ()),
        *getattr(self, "_mcp_launch_left_out", ()),
        *getattr(self, "_mcp_lag_dropped", ()),
        *getattr(self, "_mcp_stub_lost", ()),
    )
    # Only a server the report admitted counts as configured for the ref guard:
    # a name the failed bucket refused must get no row anywhere.
    self._mcp_pruned_names = record_pruned(self._mcp_report, pruned, omitted)
    # What the array build left out of the spec, with why. Read, not consumed, like
    # the spec writer's drops: a load that falls back to new keeps the same array.
    from kiro_crew.acp.runtime_session_setup import registry_record_waits

    withheld = (*getattr(self, "_mcp_withheld", ()), *getattr(self, "_pi_mcp_refused", ()))
    if runtime_fabric_on():
        from kiro_crew.acp.mcp_array_fabric import withheld_kept  # noqa: PLC0415

        withheld = withheld_kept(self, withheld)
    self._mcp_report.record_withheld(
        withheld,
        wait_for_host=registry_record_waits(self.backend, getattr(self, "_session_key", None)),
    )


async def _prune_unstartable_mcp(self: AcpClient, servers: list[Any]) -> list[Any]:
    """*servers* without the stdio elements whose command certainly cannot start.

    Only for ``ACP_BACKENDS_PRUNE_UNSTARTABLE_MCP``, where such an element is
    otherwise lost without a word (goose) or takes the whole session with it
    (deepseek). Each call site checks that set BEFORE awaiting this, so the kiro
    path gains no awaited step (harness-parity H13). The stats run off the loop
    (:func:`kiro_crew.acp.mcp_prune.prune_session_servers`, shared with the
    shared runtime). Each pruned server is warned about there and recorded on the
    MCP report as failed by :meth:`_begin_session_report`, which every array build
    reaches before its request is sent.
    """
    result = await prune_session_servers(self.backend, servers)
    self._mcp_pruned = result.pruned
    self._mcp_pruned_omitted = result.omitted
    return result.kept


def _start_mount_check(self: AcpClient) -> None:
    """Start the session-open mount check for the array this session consumed.

    Only for ``ACP_BACKENDS_SESSION_MCP_ARRAY``, after the session exists, as a
    background task (:mod:`kiro_crew.acp.mcp_mount_check`): it never blocks or
    fails the start, and the kiro path gains no call (harness-parity H13).

    On opencode it also starts the credential-free sign-in probe of the same array's
    remote servers (:mod:`kiro_crew.acp.mcp_sign_in_probe`): opencode sends no frame
    when one asks for a sign-in, so the probe is what lists it as awaiting one.
    """
    if self.backend not in ACP_BACKENDS_SESSION_MCP_ARRAY or not self._session_id:
        return
    session_id = self._session_id
    if self.backend == ACP_BACKEND_OPENCODE:
        schedule_sign_in_probe(
            self._mcp_report,
            getattr(self, "_mcp_mount_servers", None) or [],
            alive=lambda: self._session_id == session_id,
        )
    schedule_mount_check(
        self._mcp_report,
        getattr(self, "_mcp_mount_servers", None) or [],
        socket_path=self._mcp_gateway_socket,
        backend=self.backend,
        session_id=self._session_id,
        session_key=self._session_key or "",
        opened_at=getattr(self, "_mcp_mount_opened_at", None),
        # A reset or a new session clears or replaces the id: nothing is owed then.
        alive=lambda: self._session_id == session_id,
    )


def mcp_session_report(self: AcpClient) -> McpSessionReport:
    """This session's MCP registration report (see ``mcp_session_report``).

    Unlike :meth:`pop_pending_oauth_requests` this does NOT drain: the report
    is the session's standing answer to "which servers actually started
    here", read repeatedly and still true. Callers must render an unreported
    server as *not reported*, never as *not mounted* — the drain is time
    bounded and a late frame still arrives mid-turn.
    """
    return self._mcp_report


async def wait_for_declared_mcp(
    self: AcpClient, timeout: float, skip: tuple[str, ...] = ()
) -> tuple[str, ...]:
    """Hold until every server the agent spec declares has reported; never raises.

    The dedicated-transport twin of ``AcpSessionHandle.wait_for_declared_mcp``,
    for an unattended run before its first prompt: the init drain stops a second
    after it starts, so a slow server can miss it. A server in *skip* is not
    waited for. Returns the declared servers that are not ready, in spec order;
    empty when all are.
    """
    waited = tuple(name for name in self._mcp_report.declared if name not in skip)
    if self._mcp_report.still_starting(waited) and timeout > 0:
        try:
            await self._drain_notifications(duration=timeout, until_declared=waited)
        except Exception:
            logger.debug("declared MCP wait failed", exc_info=True)
    return self._mcp_report.declared_not_ready()


def _placed_mcp_server_names(self: AcpClient) -> tuple[str, ...]:
    """The server names Crew placed on this session's ``mcpServers`` array.

    Empty when the session has none, including a client built without
    ``__init__``, which has no array cache to read.
    """
    if getattr(self, "_session_mcp_cache", None) is None:
        # A settings re-seed after ``session/new`` drops the projection, but the
        # live session still runs the array it was sent: name that one.
        elements = getattr(self, "_mcp_mount_servers", None) or []
    else:
        elements = self._session_mcp_servers()
    return tuple(
        element["name"]
        for element in elements
        if isinstance(element, dict) and isinstance(element.get("name"), str)
    )


def _harness_mcp_server_names(self: AcpClient) -> tuple[str, ...]:
    """Every MCP server name this session's harness may state a tool of.

    The servers Crew placed, then those the opencode or MiMo Code read-back found
    in the harness's own config, then every server the pi MCP handoff carried --
    on pi the pooled stubs are not in the placed array, and pi spells each of their
    tools after its name. An instance built without ``__init__`` has none.
    """
    found = self._harness_read_back().config_mcp_servers
    handed_off = getattr(self, "_pi_mcp_server_names", ())
    return tuple(dict.fromkeys([*self._placed_mcp_server_names(), *found, *handed_off]))
