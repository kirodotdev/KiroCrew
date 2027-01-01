"""Chat runtime sharing with the runtime fabric on: the fabric's own rules.

Loaded only with the ``runtime_fabric`` preview on (every importer reads the switch
first). With it off, :mod:`kiro_crew.acp.chat_runtime_sharing` runs main's preview
(``chat_runtime_sharing``) exactly; its seams hand the calls named here to this
module when the fabric is on. What differs here: sharing is on by default, the KAS
floor is 0.66.117, every caller of the gateway shares one pool of processes (the
owner and every admitted teammate alike; a Bot and store split it only off KAS,
:class:`ChatRuntimeKey`), cron runs, app turns and workflow steps share as chats do, a
KAS key leaves the folder per session on Linux, and a KAS start records its readiness
for the agent budget's lean claim (:func:`last_kas_ready`). Everything else is main's,
imported from that module.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Container, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from kiro_crew.acp.chat_runtime_sharing import (
    _SHAREABLE_MEMORY_MODES,
    CLAUDE_PER_SESSION_FIELDS,
    TOOL_SURFACE_FIELDS,
    _bundle_engine_version,
    _freeze_env,
    _freeze_path,
    _freeze_tool_search,
)
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_KAS,
    ACP_BACKENDS_BOT_SHARED_RUNTIME,
    ACP_BACKENDS_CHAT_RUNTIME_SHARING,
    ACP_BACKENDS_SAME_NAME_MCP_PER_SESSION,
    ACP_BACKENDS_SHARED_UNATTENDED_SESSIONS,
    CHAT_SHARING_MIN_VERSIONS,
)
from kiro_crew.engine_skill_folders_fabric import object_at
from kiro_crew.messaging.link import telemetry_channel_of
from kiro_crew.runtime_ownership import CHAT_RUNTIME_CAP

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.agent_sdk.tool_search import ToolSearchSettings

#: The head logged these lines under main's module name; they keep it.
logger = logging.getLogger("kiro_crew.acp.chat_runtime_sharing")


#: Oldest KAS engine (``@kiro/agent``) that may host several chat sessions on one
#: process, on either route. Two engine properties make a shared process safe.
#: One turn per session (since 0.66.91): a second prompt to a session with a
#: running turn is queued behind it and steered into it instead of racing it, and
#: every ``session/update`` names its session, so a KAS shared process needs no
#: Crew-side turn lock. And, from 0.66.104
#: (kiro-agent#3741), turns of DIFFERENT sessions run in parallel: only a
#: spec-generation turn waits for the engine's single active model slot. Before
#: it (0.66.91 in kiro-cli 3.1.0, 0.66.102 in kiro-cli 3.2.1) every Crew
#: custom-agent turn waited in that one-slot queue
#: (``AgentController.progressModelQueue``), so chats on one process answered
#: one at a time. A shared chat must never wait for another chat's turn, so the
#: floor is the first engine that does not queue them.
#: Measured on a pod, bundle route, three shared chats on 0.66.104: all three
#: answered in parallel, and while one ran ``sleep 60`` the other two answered.
#: Sharing is on by default, so the floor is the engine verified end to end on the
#: a test host (0.66.117: chats, cron runs and sub-agents on one process),
#: not the first one that does not queue.
KAS_CHAT_SHARING_MIN_ENGINE: Final[tuple[int, int, int]] = (0, 66, 117)


#: Oldest KAS engine on which a chat whose agent starts the engine's own (native)
#: sub-agents may share a process. Measured on 0.66.117, bundle route, 2/8/32
#: parent sessions with up to 96 sub-agents on one process: every sub-agent frame,
#: approval requests included, carries its PARENT's ``sessionId`` (so it routes to
#: that chat's queue like the chat's own), never a session of its own, and no
#: frame crossed to another chat; an "always allow" stayed inside its session; a
#: cancel stopped only that chat's sub-agents. An approval request names no
#: ``agentSubtaskId``; its ``toolCall.toolCallId`` matches the child's earlier
#: ``tool_call``, which does (``session_handle_native_children.kas_asking_subagent``).
#: 0.66.104 to 0.66.116 were not measured, so they keep a process per such chat.
KAS_NATIVE_SUBAGENT_SHARING_MIN_ENGINE: Final[tuple[int, int, int]] = (0, 66, 117)


#: Session origins (``messaging.link.telemetry_channel_of``) that may share a
#: process. Each joined with an audit of its own teardown and kill paths:
#:
#: * ``dashboard``: a chat slot, a Bot's chat, a conductor and its workers. Its
#:   teardown is the provider's shared shutdown (``shutdown_shared``).
#: * ``cron``: a cron run (``cron:<job>``, and ``cron:<job>:<run>`` for a stateless
#:   job). Its normal end is the same reset; its forced end
#:   (``cron_service.service.run_kill``) kills only a process the runtime kill gate
#:   grants, so a co-tenant's lease withholds the signal, and a process that
#:   survives the reset only because another tenant holds it is not a kill
#:   failure.
#: * ``other``: an app's agent turn (``<app>-<agent>-...``), a Bot's
#:   ``memory-consolidation:<store>:<call>`` session and an unpooled workflow step
#:   (``wf-unpooled:``).
#: * ``consolidation``: a consolidation lane.
#: * ``workflow_pool`` and ``workflow``: a warm pool worker (``wf-pool:<run>:<n>``)
#:   and a cold stage (``wf:<run>:<n>``).
#:
#: ``dashboard`` shares on every harness that shares chats at all. The others share only
#: on a harness recorded for them (``ACP_BACKENDS_SHARED_UNATTENDED_SESSIONS``); on any
#: other they keep a process each, as with the fabric off.
#:
#: The last four are ended by the provider's shared shutdown like a chat: a pool
#: worker's ``destroy`` and hard reset, and a cold stage's ``destroy``, all go through
#: ``AcpSessionProvider.shutdown``, which leaves a shared process to its last holder.
#: A channel thread, a task-runner step and a sub-agent keep their own process here:
#: each kills or recycles by its own path, and a sub-agent already shares its
#: parent's (``ACP_BACKENDS_SESSION_SHARING``). Background sessions (``_bg``,
#: ``_consolidate``) are already multiplexed on one runtime of their own.
SHAREABLE_ORIGINS: Final[frozenset[str]] = frozenset(
    {"dashboard", "cron", "other", "consolidation", "workflow_pool", "workflow"}
)


#: The one origin a harness shares without a recording of its own beyond main's.
_CHAT_ORIGIN: Final = "dashboard"


def _origin_shares(backend: str, session_key: str | None) -> bool:
    """Whether a session of *session_key*'s origin may share a process of *backend*."""
    origin = telemetry_channel_of(session_key)
    if origin == _CHAT_ORIGIN:
        return True
    return origin in SHAREABLE_ORIGINS and backend in ACP_BACKENDS_SHARED_UNATTENDED_SESSIONS


def unrecorded_reason(backend: str) -> str:
    """The recording *backend* lacks to share a process with the fabric on, ``""`` for none.

    Worked out from what is recorded (``agent_sdk.backends_sessions``), so a harness
    added to main's sharing set needs no entry here: until its recordings join the sets,
    each of its sessions keeps an engine of its own and the code says why.
    """
    if backend not in ACP_BACKENDS_SAME_NAME_MCP_PER_SESSION:
        return "same_name_mcp_unrecorded"
    if backend == ACP_BACKEND_KAS:
        return ""  # its floor is its engine's, asked as ``kas_engine_ready``
    return "" if backend in CHAT_SHARING_MIN_VERSIONS else "harness_version_unrecorded"


#: How long a harness seen below its floor is refused before a spawn asks it again. An
#: upgrade is picked up after it, and until then no start founds an engine that only
#: itself may use, or waits behind one.
BELOW_FLOOR_SECS: Final = 600.0

#: Backend -> when an engine of it last reported a release below the floor (monotonic).
_BELOW_FLOOR_AT: dict[str, float] = {}


def chat_sharing_version_of(runtime: object) -> str:
    """The release *runtime*'s process runs, as its harness reads it
    (``HarnessAdapter.chat_sharing_version``), ``""`` when unknown."""
    read = getattr(getattr(runtime, "_harness", None), "chat_sharing_version", None)
    version = read(getattr(runtime, "agent_version", "")) if callable(read) else ""
    return version if isinstance(version, str) else ""


def version_refusal(backend: str, version: str) -> str:
    """Why an engine of *backend* at *version* serves no second session, ``""`` when it may.

    An unknown version is below every floor: absence of evidence keeps one process per
    session. A backend with no row was judged before the spawn (:func:`unrecorded_reason`;
    KAS by the engine its route runs).
    """
    floor = CHAT_SHARING_MIN_VERSIONS.get(backend)
    if floor is None or engine_shares_chats(version, floor):
        _BELOW_FLOOR_AT.pop(backend, None)
        return ""
    _BELOW_FLOOR_AT[backend] = time.monotonic()
    return "harness_below_recorded_floor"


def below_floor_reason(backend: str) -> str:
    """:func:`version_refusal`'s code while *backend* was seen below its floor in the last
    :data:`BELOW_FLOOR_SECS`, else ``""``."""
    seen = _BELOW_FLOOR_AT.get(backend)
    recent = seen is not None and time.monotonic() - seen < BELOW_FLOOR_SECS
    return "harness_below_recorded_floor" if recent else ""


#: Harnesses whose chats share by default; any other shares only once its own switch
#: (``agent.chat_runtime_sharing_harnesses``) is stored on.
SHARING_ON_BY_DEFAULT: Final[frozenset[str]] = frozenset({ACP_BACKEND_KAS})


#: The share principal every session takes: one pool for every caller of the gateway.
POOL_PRINCIPAL: Final = "pool"


def _chat_floor() -> tuple[int, int, int]:
    """The default chat floor: :data:`KAS_CHAT_SHARING_MIN_ENGINE` with the runtime
    fabric on, main's 0.66.104 with it off."""
    from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415

    return KAS_CHAT_SHARING_MIN_ENGINE if runtime_fabric_on() else (0, 66, 104)


def engine_shares_chats(version: str | None, floor: tuple[int, int, int] | None = None) -> bool:
    """Pure gate: may a KAS engine at *version* host several chat sessions?

    True only for a readable version at or above *floor* (the default chat floor,
    :func:`_chat_floor`, or :data:`KAS_NATIVE_SUBAGENT_SHARING_MIN_ENGINE` for a chat
    that starts native sub-agents, which holds in both switch positions). An unknown
    version is False: absence of evidence keeps one process per chat.
    """
    from kiro_crew.mcp_hot_reload import parse_kiro_cli_version  # noqa: PLC0415

    floor = floor or _chat_floor()
    parsed = parse_kiro_cli_version(version) if version else None
    return parsed is not None and parsed >= floor


#: The last readiness a KAS start computed (:func:`kas_chat_sharing_ready` at the
#: chat-sharing floor), by the session's Bot pin (``""`` for none): one entry a pin.
#: Its one writer is the start path (``providers.chat_share.resolve_chat_share``);
#: the agent budget's claim reads it (:func:`last_kas_ready`) instead of probing.
_LAST_KAS_READY: dict[str, bool] = {}


def note_kas_ready(pin: str, ready: bool) -> None:
    """Record the readiness a KAS start just computed for *pin*."""
    _LAST_KAS_READY[pin or ""] = bool(ready)


def last_kas_ready(pin: str = "") -> bool | None:
    """The last readiness a KAS start computed for *pin*, ``None`` before any. Never blocks.

    As old as the last KAS start that asked: an engine that stopped sharing since
    reads as ready until the next start records it.
    """
    return _LAST_KAS_READY.get(pin or "")


def kas_chat_sharing_ready(pin: str = "", floor: tuple[int, int, int] | None = None) -> bool:
    """Whether the next KAS spawn runs an engine that may host several chats.

    True only when the engine that route will run is at or above *floor*
    (:func:`_chat_floor` by default): the installed pinned bundle
    (:func:`_bundle_engine_version`), since every KAS spawn runs Crew's own engine
    (``acp/kas_route.py``). Until the first spawn has installed it, there is no
    installed engine and the chat keeps its own process. *pin* is the session's
    own Bot pin, passed to the route as the spawn passes it.
    An unreadable version or route answers False: absence of evidence keeps the
    session on its own process. KAS machine mode (``agent_sdk/kas_machine.py``)
    answers False too: the sharing key does not carry its token file and cell, so
    a start under it neither founds nor joins a shared process. Each refusal is
    logged with its cause. Blocking (reads config and files); call it off the
    event loop.
    """
    floor = floor or _chat_floor()
    try:
        from kiro_crew.acp.kas_route import resolve_kas_route
        from kiro_crew.agent_sdk.kas_machine import configured_machine_auth

        if configured_machine_auth() is not None:
            logger.info("chat-runtime-sharing: KAS machine mode; not sharing")
            return False

        route = resolve_kas_route(pin=pin)
        version = _bundle_engine_version()
    except Exception:  # noqa: BLE001 - a failed probe keeps the unshared path
        logger.info(
            "chat-runtime-sharing: KAS engine readiness unreadable; not sharing", exc_info=True
        )
        return False
    ready = engine_shares_chats(version, floor)
    if not ready:
        logger.info(
            "chat-runtime-sharing: KAS engine not shareable route=%s engine=%s floor=%s",
            route.name,
            version or "unknown",
            ".".join(str(n) for n in floor),
        )
    return ready


def chat_runtime_cap(*, sharing_enabled: bool, configured: int) -> int:
    """How many sessions one chat runtime may serve.

    ``CHAT_RUNTIME_CAP`` -- 1 -- whenever sharing is off, whatever the stored
    value says. The switch is the thing an operator turns, so a cap left behind
    from an earlier experiment must not be able to pool sessions after it is
    turned off, and a cap of 1 makes every acquisition found its own entry: one
    process per session, which is the unshared behaviour.

    0 is no cap. A negative value is read as 1 rather than refused. The loader already clamps it, so this is the second line of the same
    defence, and the recoverable direction for a nonsensical cap is the behaviour
    that shipped before sharing existed.
    """
    if not sharing_enabled:
        return CHAT_RUNTIME_CAP
    from kiro_crew import limits_off
    from kiro_crew.config.sections_defaults import FABRIC_CHAT_RUNTIME_SHARING_MAX_SESSIONS

    configured = limits_off.unless_unshared(
        "agent.chat_runtime_sharing_max_sessions",
        FABRIC_CHAT_RUNTIME_SHARING_MAX_SESSIONS,
        int(configured),
    )
    if int(configured) == 0:
        return limits_off.UNLIMITED
    return max(CHAT_RUNTIME_CAP, int(configured))


def chat_sharing_ineligible_reason(
    *,
    session_key: str | None,
    memory_mode: str,
    sharing_enabled: bool,
    backend: str,
    member_context: bool,
    remote_workspace: bool = False,
    kas_engine_ready: bool = False,
    member_scope_known: bool = False,
    harness_enabled: bool = False,
) -> str:
    """WHY this session may not share a chat runtime, or ``""`` when it may.

    ``remote_workspace`` is True for a start placed in a session environment (a
    remote workspace): that placement is attached to the
    PROCESS, so a second session on it would run in the first one's environment.
    ``kas_engine_ready`` is :func:`kas_chat_sharing_ready`, read by the caller off
    the loop; it is asked only for a KAS start. ``member_scope_known`` is True
    when this Bot session's member and memory store were read
    (:func:`member_scope_of`); a Bot session without them is refused.
    ``harness_enabled`` is
    :func:`chat_runtime_sharing_harness_enabled` for *backend*: the harness's own
    switch under the preview. Off, it refuses before the engine is asked.

    The reason is returned rather than only logged because a refusal is invisible
    otherwise: an operator who turned sharing on and still sees one process per
    session has no way to tell WHICH condition refused, and the branch name is
    the whole answer.

    Each value names the condition, never a session property worth hiding: a
    branch name carries no key, no path and no environment value.
    """
    if not sharing_enabled:
        return "sharing_disabled"
    if backend not in ACP_BACKENDS_CHAT_RUNTIME_SHARING:
        return "backend_not_chat_shareable"
    if not harness_enabled:
        return "harness_switched_off"
    if missing := unrecorded_reason(backend) or below_floor_reason(backend):
        return missing
    if backend == ACP_BACKEND_KAS and not kas_engine_ready:
        return "kas_engine_not_shareable"
    if backend == ACP_BACKEND_KAS:
        from kiro_crew.kas_registry_loopback import host_is_registry_governed  # noqa: PLC0415

        if host_is_registry_governed():
            # The registry loopback site attests a session by its engine process,
            # so a governed host keeps one session per KAS process.
            return "mcp_registry_governed"
    if remote_workspace:
        return "session_environment"
    # A conversation's own working directory is its process's: a shared process was
    # spawned in another folder (``session_mounts``).
    from kiro_crew import session_mounts

    if session_mounts.confined(session_key):
        return "session_workspace"
    if memory_mode not in _SHAREABLE_MEMORY_MODES:
        return "memory_mode_not_shareable"
    if not _origin_shares(backend, session_key):
        return "origin_not_dashboard"
    from kiro_crew.computer_use.desktop_agent.identity import is_desktop_chat_key

    if backend == ACP_BACKEND_KAS and is_desktop_chat_key(session_key or ""):
        # Its KAS process keeps the desktop tools loaded (``desktop_chat_tool_ids``), for
        # every session on it. Other harnesses take no such list.
        return "desktop_agent_chat"
    if member_context and not member_scope_known:
        return "member_session"
    return ""


def share_principal_of(session_key: str) -> str:
    """The pool *session_key*'s process is shared in: :data:`POOL_PRINCIPAL`, ``""`` for no key.

    One pool for every caller of the gateway, the owner and every admitted teammate
    alike, so a teammate's chats share engines the way one person's chats do. A
    process-level spawn input that differs still splits the pool (every other field
    of :class:`ChatRuntimeKey`).
    """
    return POOL_PRINCIPAL if session_key else session_key


def member_scope_of(session_key: str) -> tuple[str, str]:
    """``(member id, memory store id)`` of *session_key*: ``""`` for no member.

    Read from the session's execution record, the same trusted record session
    allocation reads ``member_context`` from. A session with no record is on the
    default store, ``("", "")``. A chat that is no Bot's still names its store, so
    off KAS (:data:`BOT_SHARING_BACKENDS`) chats on two stores never share a process
    (a co-tenant could present the other store's memory stub token). On KAS
    :func:`trust_scope_for` leaves the Bot and store out of the key, so chats on two
    stores do share one. An unreadable record answers a store no other session names,
    which keeps the session apart off KAS, and a Bot's member stays ``""``, which
    refuses it on every harness. Blocking (reads disk); call it off the event loop.
    """
    from kiro_crew.execution_context import read_session_execution

    try:
        execution = read_session_execution(session_key)
    except Exception:  # noqa: BLE001 - unreadable is a store of its own
        return "", f"unreadable:{session_key}"
    if execution is None:
        return "", ""
    member = "" if execution.member_id is None else str(execution.member_id)
    return member, str(execution.store.store_id)


#: Harnesses whose processes Bots share (``agent_sdk.backends_sessions``).
BOT_SHARING_BACKENDS: Final[frozenset[str]] = ACP_BACKENDS_BOT_SHARED_RUNTIME


def trust_scope_for(
    backend: str, principal: str, member_scope: tuple[str, str]
) -> tuple[str, str, str]:
    """The key's ``(pool, Bot, memory store)``: Bot and store empty where Bots share.

    Not a second sharing judgement: *principal* is :func:`share_principal_of`'s
    answer, the one place that names the pool a session is shared in. This only
    says whether the Bot and store split the process further.
    """
    if backend in BOT_SHARING_BACKENDS:
        return principal, "", ""
    return principal, *member_scope


@dataclass(frozen=True)
class ChatRuntimeKey:
    """Every process-level spawn input of one ``AcpRuntime``.

    One line per field on why it cannot vary between two sessions on a process:

    ``work_dir``
        Keyed for every harness but KAS on Linux (see below). The child's own
        cwd, and the directory four pre-spawn gates judge:
        derived-spec freshness, fork governance, the sealed-target refusal and
        the voice-workspace assertion. ``kiro-cli`` also resolves ``--agent``
        against ``<work_dir>/.kiro/agents`` before the global directory, so the
        spec a session runs follows the process, not the session.
    ``agent``
        Carried on argv as ``--agent``, and rewritten in place by the native
        skill projection.
    ``model``
        NOT about which model a session runs: a host that pins one at process
        start takes it on argv, but the chat path applies a model per session
        after ``session/new``, so two sessions on one process each run their own.
        It is in the key because the effort overlay's row is NAMED by the model.
        That file is one per work directory and ``kiro-cli`` reads it once at
        startup, so two slots agreeing on the effort LEVEL still disagree on
        effort DELIVERY when their models differ: the process loaded a table
        holding only the founder's row, and the joiner runs at its own model's
        default. Keying effort alone does not close that.
    ``sandbox_mode``
        The EFFECTIVE tier (``effective_sandbox_mode``, the governed
        ``sandbox.min_level`` floor applied), which chooses the wrap, the
        credential mask and whether the host's internal sandbox is delegated to.
        A floor raised after a spawn makes two keys of one configured value.
    ``spawn_sandbox_mode``
        The raw ``agent.sandbox`` value the spawn starts with, which the runtime
        reports as its ``sandbox_mode``. A stricter configured value recycles a
        session whose runtime reports a looser raw one, even where a floor makes
        both effective tiers equal, so the successor must not rejoin that runtime:
        two raw values are two keys.
    ``extra_env``
        The child's environment, which one process has exactly one of.
    ``acp_backend``
        Selects the harness, and through it the binary and the handshake.
    ``tool_search``
        Sent once in the ``initialize`` handshake.
    ``memory_mode``
        Latches the runtime's recording permission at ``create_session``.

        The same mirror: ``_SHAREABLE_MEMORY_MODES`` admits one mode, so this
        field also carries a single value on every shared key, and for the same
        reason it stays.
    ``mcp_gateway_overlay`` / ``mcp_gateway_socket``
        Held on the runtime and read when composing each session's MCP array.
        Scope is ambiguous, so both are in the key.
    ``reasoning_effort``
        The level the spawn writes into the work directory's ``cli.json``
        overlay, which ``kiro-cli`` reads once at startup. The overlay is one
        file per work directory keyed by model, so two sessions asking for
        different levels would have the last writer decide for the whole
        process and a joining session would silently run at the founder's
        level.
    ``spawn_identity``
        The ACCOUNT era this start read, and the one field that is not a spawn
        parameter at all.

        A process authenticates once, at spawn, and holds that credential for
        its whole life. Every other field describes what a session asks to
        spawn WITH, and those are identical before and after a ``kiro login``
        to a different account -- so without this field two eras of one
        account's inputs compare equal and a session starting after the switch
        joins a process still holding the old credential and runs its turns
        there. Carrying the era makes the two eras two keys, so the join
        cannot happen and the later session founds its own process; the
        sessions already on the old one are left to their own retirement.

        Empty on an entry point that wires no identity reader -- the CLI, the
        tests -- where it is inert rather than unsafe: an empty value is equal
        to an empty value, which is the placement those paths had before this
        field existed, and none of them is the dashboard chat path this
        governs.
    ``spec_generation``
        The GENERATION of the agent spec the spawn hands ``kiro-cli`` on argv.

        That spec is read once, at startup, and it carries the tool surface and
        the auto-approvals the process runs under for its whole life. The
        per-session MCP array is recomposed and freshness-gated for each
        session, so the session-scoped half is covered -- but the spawn-time
        ``--agent`` load is not, and a joining session skips the projection
        rebuild precisely because the founder's is live. So an edit that
        revokes a grant leaves the process running the pre-revocation surface,
        and a session joining afterwards inherits it.

        Keyed rather than re-checked on join, for the same reason the era is:
        the revocation cannot be undone inside a running process, so the only
        answer that holds is not to land there. Two generations are two keys.

    ``forward_ssh_auth_sock``
        Whether this process was spawned with the operator's ``SSH_AUTH_SOCK``
        forwarded into the sandbox -- an authorization granting USE of the
        operator's ssh-agent keys for the process's whole life, decided once at
        spawn from the keystone consent. A joining session inheriting a founder's
        forwarding (or being denied its own) is a credential-scope mismatch the
        process cannot shed, so the frozen decision is keyed like the era: two
        forwarding states are two keys.
    ``launch_agent``
        The agent file the spawn copies its launch spec from (a Bot's own
        definition rather than its template's), read once at startup.
    ``harness_pin``
        The harness a session environment or member pinned, which selects the
        binary and its handshake (``SpawnContext.harness_pin``).
    ``agent_env``
        The operator's ``agent.env`` variables as the start read them
        (``acp.agent_env.agent_env_overlay``). The child takes them at spawn, so
        its shell commands and the MCP servers it starts keep those values for
        its whole life; two values are two keys.
    ``kas_telemetry``
        Whether the kiro-cli telemetry opt-out leaves telemetry on, judged for a
        KAS process (``kas_cli_settings.kiro_cli_telemetry_enabled``). KAS takes the
        opt-out once, in ``initialize``, so a chat whose folder opts out must not
        join a process started with telemetry on. Always True for other backends.
    ``codex_external_sandbox``
        On codex, whether ``agent.codex_external_sandbox`` was on. Codex is told at
        spawn whether to offer the ``external-sandbox`` mode, so a chat that starts
        after the setting changed must not join a process started before. Always False
        for other backends.
    ``kas_chat_flags``
        kiro-cli's ``chat.enableCodeIntelligence`` and ``chat.enableKnowledge`` for the
        session's own folder (``kas_cli_settings``). KAS takes both once, in
        ``initialize``, from the founder's folder, so a session whose folder says
        otherwise founds its own process. Always True for other backends.
    ``trust_scope``
        ``(pool, Bot, memory store)``: the pool the session is shared in
        (:func:`share_principal_of`: one for every caller of the gateway, the owner
        and every admitted teammate alike), then the Bot (crew member) and memory
        store of the session (:func:`member_scope_of`, ``""`` for a session that is
        no member). Not a spawn input: it is the sharing SCOPE. On KAS
        (:data:`BOT_SHARING_BACKENDS`) the Bot and store slots are empty, so Bots
        share a process: each session's tools, memory stub and approvals are its
        own. Elsewhere a mirrored host confirms a member projection against the
        process's own member flag, so two Bots never share. A start that gives up
        on sharing takes a pool of its own that no other key names
        (``providers.chat_share_fabric.ChatSharePlacement._place_alone``).
    ``tool_surface_pinned``
        Whether the process may serve only the sessions its Tool Search settings are
        right for: every KAS session while such settings are sent, and one whose spec
        mounts nothing. Such a session keys ``agent`` and ``spec_generation`` even on
        KAS. Where sessions of several agents fit one list, ``agent`` is empty and
        ``spec_generation`` holds the settings the process is sent
        (``acp.kas_deferral_share_fabric``), so those sessions share and no other does.
    ``mask_tree``
        The session tree of a session its edition hides or seals a directory for
        (``providers.chat_share_fabric.mask_tree``), ``""`` for one with no masks. The masks
        are the process's, resolved once for its founder, so a session of another tree
        would run under the founder's folders. Every process this key places honours
        it: a live one, a launch in flight and a warm spare (``runtime_spare``).

    On KAS, ``agent``, ``model``, ``reasoning_effort``, ``spec_generation`` and
    ``launch_agent`` are left EMPTY (:data:`KAS_PER_SESSION_FIELDS`). Each reason
    above is about ``kiro-cli`` reading the field once at startup (``--agent``,
    ``--model``, the ``cli.json`` effort row). KAS has no ``--agent`` and no
    ``--model``: each session sends its own agent in ``session/new``'s
    ``customAgents``, activates it with ``session/set_mode``, and sets its model and
    ``effortLevel`` with ``session/set_config_option``; and the spec freshness and
    fork-governance gates run for every session when its payload is built.
    On Linux, ``work_dir`` is per session on KAS too. Each session sends its own
    folder as ``session/new``'s ``cwd``, KAS runs that session's shell and file
    tools there, and Crew builds the session's payload (agent spec, steering,
    hooks consent, project MCP holds, spec gates) from that folder
    (``AcpRuntime._kas_custom_agents``). The OS sandbox hides the same
    credential paths whatever the folder (those that exist at the spawn, which
    ``sealed_paths`` keys), so a joiner's folder is as reachable
    as it would be from a process of its own. The one per-folder OS rule is the
    read-only seal on the folder's project MCP files, made at spawn, so it is
    keyed instead, in ``sealed_paths``. On macOS a delegated runtime is bound to
    one folder by descriptor (``bind_voice_safe_agent_workspace``) and Seatbelt
    seals absent names too, so ``work_dir`` stays keyed there. On Windows a
    process's current directory cannot be deleted while it runs, so an engine shared
    across folders would hold its founder's folder after that folder's last chat
    closed; keyed, the engine ends with it (``runtime_spare`` keeps none there).
    ``sealed_paths``
        What the spawn's sandbox covers only because it exists now. On Linux, the
        credential folders and files its tier hides (:func:`hidden_credential_paths`):
        one made after an engine started, such as a first ``docker login``'s
        ``~/.docker``, is open in that engine, and so is one that replaced what the
        engine hides. A chat starting then takes an engine that hides it, as a process
        of its own would. A store the environment moves into the founder's own folder is
        left open to it, so that engine serves chats of that folder only.

        And the project MCP files of the session's folder: the files
        the founder's spawn seals read-only (``project_mcp_targets``; the Linux
        launcher binds only files that exist). None when ``work_dir`` is keyed,
        and for most folders, which hold no such file: those sessions share. A
        folder that holds one shares only with sessions whose folder has the
        same sealed files, so every session's own files stay sealed.

    On claude the same five are left EMPTY (:data:`CLAUDE_PER_SESSION_FIELDS`):
    claude-agent-acp takes no ``--agent`` and no ``--model``, and each session's own
    seed, envelope and freshness gate are its own (``ClaudeHarness.prepare_session``).
    """

    work_dir: str
    agent: str
    model: str
    sandbox_mode: str
    spawn_sandbox_mode: str
    extra_env: tuple[tuple[str, str], ...]
    acp_backend: str
    tool_search: tuple[object, ...]
    memory_mode: str
    mcp_gateway_overlay: str
    mcp_gateway_socket: str
    reasoning_effort: str
    spawn_identity: str
    spec_generation: str
    forward_ssh_auth_sock: bool
    launch_agent: str
    harness_pin: str
    agent_env: tuple[tuple[str, str], ...]
    kas_telemetry: bool
    codex_external_sandbox: bool = False
    trust_scope: tuple[str, str, str] = ("", "", "")
    tool_surface_pinned: bool = False
    sealed_paths: tuple[str, ...] = ()
    kas_chat_flags: tuple[bool, bool] = (True, True)
    mask_tree: str = ""

    @classmethod
    def build(
        cls,
        *,
        work_dir: str | Path | None,
        agent: str,
        sandbox_mode: str,
        extra_env: dict[str, str] | None,
        acp_backend: str,
        tool_search: "ToolSearchSettings | None",
        memory_mode: str,
        mcp_gateway_overlay: str | Path | None,
        mcp_gateway_socket: str | Path | None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        spawn_identity: str | None = None,
        spec_generation: str | None = None,
        forward_ssh_auth_sock: bool = False,
        launch_agent: str | None = None,
        harness_pin: str | None = None,
        agent_env: dict[str, str] | None = None,
        kas_telemetry: bool = True,
        codex_external_sandbox: bool = False,
        trust_scope: tuple[str, str, str] | None = None,
        tool_surface_pinned: bool = False,
        spawn_sandbox_mode: str | None = None,
        sealed_paths: tuple[str, ...] = (),
        kas_chat_flags: tuple[bool, bool] = (True, True),
        mask_tree: str = "",
    ) -> "ChatRuntimeKey":
        """Build the key from the values a caller is about to spawn with.

        Keyword-only and exhaustive on purpose: a field added to the runtime's
        constructor and forgotten here would widen the key silently, which is
        the failure this shape makes impossible to do by accident.

        Exhaustive is not the same as self-enforcing, so the shape is locked from
        outside as well: a structural test walks the process-level spawn inputs
        AND the workspace ``cli.json`` writers against these fields, and fails on
        any name that is neither keyed nor listed with a reason. Two channels
        because an input can reach the process as a parameter or as a file.

        *tool_surface_pinned* (:func:`agent_pins_tool_surface`) keys ``agent`` and
        ``spec_generation`` even where the harness takes them per session.
        *sealed_paths* is :func:`hidden_credential_paths`, and :func:`project_seal_of` for
        *work_dir* where that is not keyed, read by the caller off the event loop.
        """
        per_session = per_session_fields(acp_backend)
        if tool_surface_pinned:
            per_session = per_session - TOOL_SURFACE_FIELDS
        return cls(
            work_dir="" if "work_dir" in per_session else _freeze_path(work_dir),
            sealed_paths=tuple(sorted(sealed_paths)),
            agent="" if "agent" in per_session else agent or "",
            model="" if "model" in per_session else model or "",
            sandbox_mode=sandbox_mode or "",
            spawn_sandbox_mode=spawn_sandbox_mode or "",
            extra_env=_freeze_env(extra_env),
            acp_backend=acp_backend or "",
            tool_search=_freeze_tool_search(tool_search),
            memory_mode=memory_mode or "",
            mcp_gateway_overlay=_freeze_path(mcp_gateway_overlay),
            mcp_gateway_socket=_freeze_path(mcp_gateway_socket),
            reasoning_effort="" if "reasoning_effort" in per_session else reasoning_effort or "",
            spawn_identity=spawn_identity or "",
            spec_generation="" if "spec_generation" in per_session else spec_generation or "",
            forward_ssh_auth_sock=bool(forward_ssh_auth_sock),
            launch_agent="" if "launch_agent" in per_session else launch_agent or "",
            harness_pin=harness_pin or "",
            agent_env=_freeze_env(agent_env),
            kas_telemetry=bool(kas_telemetry),
            codex_external_sandbox=bool(codex_external_sandbox),
            trust_scope=trust_scope or ("", "", ""),
            tool_surface_pinned=bool(tool_surface_pinned),
            kas_chat_flags=kas_chat_flags,
            mask_tree=mask_tree,
        )


#: The key fields a KAS session carries per session, so a KAS key leaves them
#: empty (see :class:`ChatRuntimeKey`). ``work_dir`` joins them where neither macOS's
#: per-folder binding nor Windows' lock on a process's current directory needs it keyed.
KAS_PER_SESSION_FIELDS: Final[frozenset[str]] = frozenset(
    {"agent", "model", "reasoning_effort", "spec_generation", "launch_agent"}
    | (set() if sys.platform in ("darwin", "win32") else {"work_dir"})
)


def _covered(paths: Iterable[str]) -> tuple[str, ...]:
    """Those of *paths* that exist, each with the object it reaches now.

    A bind covers that object. One put in its place by a rename, or made again after a
    delete, is open in an engine that started before.
    """
    found = ((path, object_at(path)) for path in dict.fromkeys(paths))
    return tuple(f"{path}\0{there}" for path, there in found if there is not None)


def project_seal_of(work_dir: str | Path | None) -> tuple[str, ...]:
    """The project MCP files of *work_dir* a spawn there would seal: those that exist.

    Part of the key's ``sealed_paths`` (:class:`ChatRuntimeKey`). Blocking (stats files);
    call it off the event loop.
    """
    from kiro_crew.project_mcp_files import project_mcp_targets

    if not work_dir:
        return ()
    return _covered(t for t in project_mcp_targets(os.fspath(work_dir)) if os.path.isfile(t))


def hidden_credential_paths(sandbox_mode: str, work_dir: str | Path) -> tuple[str, ...]:
    """The credential folders and files a *sandbox_mode* spawn hides that exist now.

    The tier's own in the home, ``~/.ssh`` at the strict tier, and the stores the gateway's
    environment moves elsewhere (``sandbox_moved_stores``). The spawn may leave one inside
    *work_dir* open, by rules of its own on how the folder is reached, so such a store is
    named with the folder as given: that engine serves no other folder, whatever the spawn
    decides. One left open for another reason is named as hidden: that costs an engine when
    it is replaced, never a mask.

    Part of the key's ``sealed_paths`` (:class:`ChatRuntimeKey`). Linux only: Seatbelt
    denies a path that does not exist yet too. The data home's own entries are left out:
    every spawn makes the missing ones first. Blocking.
    """
    if not sys.platform.startswith("linux"):
        return ()
    from kiro_crew import sandbox_tiers as tiers
    from kiro_crew.sandbox_moved_stores import _inside

    mode = tiers.effective_sandbox_mode(sandbox_mode)
    if mode == "off":
        return ()
    tier = tiers._mode_to_level(mode)
    if tier == "standard":
        names = list(tiers._STANDARD_DIRS)
    else:
        policy = tiers._sandbox_policy()
        names = [*(policy.cc_dirs() if tier == "cc" else policy.strict_dirs()), *tiers._CC_FILES]
    if tier == "strict":
        names.append(".ssh")
    crew = tuple(f"{prefix}/" for prefix in tiers._CREW_HOME_PREFIXES)
    paths = [os.path.join(Path.home(), n) for n in names if not n.startswith(crew)]
    folder = os.path.realpath(work_dir)
    stores = (
        f"{s}\0{work_dir}" if _inside(os.path.realpath(s.partition("\0")[0]), folder) else s
        for s in _covered(_moved_stores(names))
    )
    return (*_covered(paths), *stores)


def _moved_stores(names: Container[str]) -> Iterator[str]:
    """Where the gateway's environment says the stores *names* hides at home are.

    As the launcher reads each value: ``gh`` and ``docker`` clean theirs as text, so a
    ``..`` drops the name before it, and an AWS file's variables and ``~`` are expanded."""
    from kiro_crew.sandbox_moved_stores import _MOVED_STORE_VARS

    for entry, variable, leaf, _is_file in _MOVED_STORE_VARS:
        value = os.environ.get(variable, "") if entry in names else ""
        for path in value.split(os.pathsep) if variable == "KUBECONFIG" else (value,):
            if entry in (".config/gh", ".docker") and path:
                path = os.path.normpath(os.path.join(path, leaf))
            elif entry == ".aws":
                path = os.path.expanduser(os.path.expandvars(path))
            if os.path.isabs(path):
                yield path


#: Per harness: the key fields its sessions carry per session, so sessions that
#: differ only in them may share one process (a lead and its workers, say). The one
#: place a harness opts into that; a harness not listed keys every field, so its
#: sessions share only when everything matches. A harness joins with its own PR.
PER_SESSION_FIELDS_BY_BACKEND: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {ACP_BACKEND_KAS: KAS_PER_SESSION_FIELDS, ACP_BACKEND_CLAUDE: CLAUDE_PER_SESSION_FIELDS}
)


def per_session_fields(backend: str) -> frozenset[str]:
    """The key fields *backend* takes per session (empty for an unlisted harness)."""
    return PER_SESSION_FIELDS_BY_BACKEND.get(backend, frozenset())


__all__ = [
    "BOT_SHARING_BACKENDS",
    "KAS_CHAT_SHARING_MIN_ENGINE",
    "KAS_NATIVE_SUBAGENT_SHARING_MIN_ENGINE",
    "KAS_PER_SESSION_FIELDS",
    "PER_SESSION_FIELDS_BY_BACKEND",
    "POOL_PRINCIPAL",
    "SHAREABLE_ORIGINS",
    "SHARING_ON_BY_DEFAULT",
    "ChatRuntimeKey",
    "chat_runtime_cap",
    "chat_sharing_ineligible_reason",
    "engine_shares_chats",
    "kas_chat_sharing_ready",
    "last_kas_ready",
    "member_scope_of",
    "note_kas_ready",
    "per_session_fields",
    "project_seal_of",
    "share_principal_of",
    "trust_scope_for",
]
