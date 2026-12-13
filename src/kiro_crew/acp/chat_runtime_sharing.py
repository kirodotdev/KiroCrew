"""Which chat sessions may share one agent process, and which one.

Subagents already multiplex sessions onto their parent's process. This module
extends the same demux to top-level dashboard chat slots, which otherwise spawn
one process each. It follows the ``runtime_fabric`` feature preview
(``dashboard.feature_previews``), off by default: with it off every start keeps
its own process, exactly as before.

The lease table that holds the runtimes is
:class:`kiro_crew.runtime_ownership.RuntimeOwnership` -- one registry for every
runtime in the gateway, consulted by the kill gate. This module supplies the two
things that registry deliberately does not decide, plus the cap:

``eligible_for_chat_sharing``
    Whether a session may share at all. A cron, hook or task-runner session keeps
    its own process, and so does an incognito or temporary session -- see the
    function's own reasoning. A Bot (crew-member) session whose member record cannot
    be read is refused with the ``member_session`` reason.

:class:`ChatRuntimeKey`
    WHICH process, as the registry's compatibility key. Two sessions may land on
    one process only when every PROCESS-LEVEL spawn input matches AND they share one
    trust scope: the same person (:func:`share_principal_of`) and, on a harness not
    in :data:`BOT_SHARING_BACKENDS`, the same Bot and memory store
    (:func:`member_scope_of`, :func:`trust_scope_for`). A per-session input (the
    ACP ``cwd``, the session key, the crew identity) is deliberately absent from
    the key, because ``create_session`` carries it per session. On KAS the agent,
    its spec, the model and the effort are per session too (sent in each
    ``session/new`` and ``session/set_config_option``), so a KAS key leaves them
    out. An input whose scope is ambiguous is IN the key: a key that is too narrow
    costs memory, while one that is too wide runs a session under another
    session's process configuration.

``chat_runtime_cap``
    How many sessions one process may serve, which is the blast radius of that
    process dying. Forced to 1 whenever sharing is off, so the switch cannot be
    defeated by a stored cap.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final

from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_KAS,
    ACP_BACKENDS_CHAT_RUNTIME_SHARING,
    CHAT_RUNTIME_SHARING_HARNESSES,
)
from kiro_crew.messaging.link import telemetry_channel_of
from kiro_crew.runtime_ownership import CHAT_RUNTIME_CAP

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.agent_sdk.tool_search import ToolSearchSettings

logger = logging.getLogger(__name__)

#: The retired feature preview (``dashboard.feature_previews``) that once turned
#: chat runtime sharing on by hand. What it holds has no effect: sharing follows
#: the ``runtime_fabric`` preview (:func:`chat_runtime_sharing_enabled`).
CHAT_RUNTIME_SHARING_PREVIEW: Final[str] = "chat_runtime_sharing"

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
#:   failure. Its person is the job's owner tab (``person_owner_key``).
#:
#: A channel thread, a task-runner step, a workflow stage (unless people are not
#: isolated, :data:`SHAREABLE_ORIGINS_POOLED`) and a sub-agent keep
#: their own process here: each kills or recycles by its own path, and a sub-agent
#: already shares its parent's (``ACP_BACKENDS_SESSION_SHARING``). Background
#: sessions (``_bg``, ``_consolidate``) are already multiplexed on one runtime of
#: their own, and serve every person, so they never join a person's process.
SHAREABLE_ORIGINS: Final[frozenset[str]] = frozenset({"dashboard", "cron"})

#: The origins that also share while people are not isolated
#: (:func:`isolates_people` off): an app's agent turn (``<app>-<agent>-...``, read as
#: ``other``, as is a Bot's ``memory-consolidation:<store>:<call>`` session), a
#: consolidation lane (``consolidation``), and a workflow step: a warm pool worker
#: (``wf-pool:<run>:<n>``, ``workflow_pool``), a cold stage (``wf:<run>:<n>``,
#: ``workflow``) and an unpooled step (``wf-unpooled:``, read as ``other``). Each is
#: ended by the provider's shared shutdown like a chat: a pool worker's
#: ``destroy`` and hard reset, and a cold stage's ``destroy``, all go through
#: ``AcpSessionProvider.shutdown``, which leaves a shared process to its last holder.
SHAREABLE_ORIGINS_POOLED: Final[frozenset[str]] = SHAREABLE_ORIGINS | {
    "other",
    "consolidation",
    "workflow_pool",
    "workflow",
}

#: The share principal every session takes while people are not isolated: one pool.
POOL_PRINCIPAL: Final = "pool"


def isolates_people() -> bool:
    """Whether :func:`share_principal_of` keeps one confirmed person per process.

    ``agent.chat_runtime_sharing_isolate_people`` when the operator wrote a bool,
    in either direction. Unset, it follows Shared Crew
    (``shared_crew.preview.preview_enabled``, the gate that lets anyone but the
    owner in): off on a gateway one person drives, so every caller shares one pool;
    on while Shared Crew is on, so two people never share a process. A gate that
    cannot be read isolates: other people may be in.
    """
    try:
        from kiro_crew.config import live

        cfg = live.snapshot()
        stored = getattr(getattr(cfg, "agent", None), "chat_runtime_sharing_isolate_people", None)
    except Exception:  # noqa: BLE001 - an unreadable config is unset
        stored = None
    if isinstance(stored, bool):
        return stored
    try:
        from kiro_crew.shared_crew.preview import preview_enabled

        return preview_enabled()
    except Exception:  # noqa: BLE001 - unknown Shared Crew state isolates
        global _isolate_warned
        if not _isolate_warned:
            _isolate_warned = True
            logger.warning(
                "chat-runtime-sharing: people are isolated because the Shared Crew "
                "switch could not be read",
                exc_info=True,
            )
        return True


#: Whether :func:`isolates_people` has logged an unreadable Shared Crew switch once.
_isolate_warned = False


#: The engine package's manifest below one kiro-cli engine extract
#: (``kas_extract_repair.SERVER_ENTRY_PARTS`` names its server entry).
_RELAY_ENGINE_PACKAGE_PARTS: Final = ("node_modules", "@kiro", "agent", "package.json")

#: Where kiro-cli unpacks its engine below its data dir, as ``(folder, below the
#: version folder)``: ``kas/<version>-<sha256>/`` through 3.9, and
#: ``runtime/<version>-<sha256>/kas/`` from 3.10, whose version folder also holds
#: kiro-cli's own node and bun.
_RELAY_ENGINE_LAYOUTS: Final = (("kas", ()), ("runtime", ("kas",)))


def _relay_engine_extracts(data_dir: Path, prefix: str) -> list[Path]:
    """Every engine extract under kiro-cli's *data_dir* whose version folder starts
    with *prefix* (``"3.10.2-"``), in both layouts. Files beside the version
    folders (kiro-cli's ``.lock``) are not extracts."""
    extracts: list[Path] = []
    for folder, below in _RELAY_ENGINE_LAYOUTS:
        root = data_dir / folder
        if not root.is_dir():
            continue
        for entry in root.iterdir():
            if entry.name.startswith(prefix) and entry.is_dir():
                extracts.append(entry.joinpath(*below))
    return extracts


def chat_runtime_sharing_enabled(cfg: Any) -> bool:
    """Whether chat runtime sharing is on: exactly when the runtime fabric is.

    Read from the value frozen at gateway start (``edition_locks.runtime_fabric_on``),
    so *cfg* is not consulted, and a stored ``chat_runtime_sharing`` has no effect
    either way. With the fabric on, a chat shares only with chats of its own trust
    scope (:class:`ChatRuntimeKey`) and only on an engine at
    :data:`KAS_CHAT_SHARING_MIN_ENGINE` or above. An LTS build keeps it off.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    return runtime_fabric_on()


def chat_runtime_sharing_preview_on(cfg: Any) -> bool:
    """Whether sharing was turned on by hand: never. The by-hand preview is retired
    (sharing follows the runtime fabric), so the engine route only it moved a KAS
    spawn onto (``kas_route``) stays closed whatever is stored."""
    return False


#: Harnesses whose chats share by default with the runtime fabric on; any other shares
#: only once its own switch (``agent.chat_runtime_sharing_harnesses``) is stored on.
SHARING_ON_BY_DEFAULT: Final[frozenset[str]] = frozenset({ACP_BACKEND_KAS})


def chat_runtime_sharing_harness_enabled(cfg: Any, backend: str) -> bool:
    """Whether *backend*'s own switch under the preview is on in *cfg*.

    The switch is ``agent.chat_runtime_sharing_harnesses[backend]``; one that is
    absent or not a bool takes its default in ``CHAT_RUNTIME_SHARING_HARNESSES``. A
    backend outside that table is False whatever is stored.
    """
    if backend not in CHAT_RUNTIME_SHARING_HARNESSES:
        return False
    stored = getattr(getattr(cfg, "agent", None), "chat_runtime_sharing_harnesses", None)
    value = stored.get(backend) if isinstance(stored, Mapping) else None
    return value if isinstance(value, bool) else CHAT_RUNTIME_SHARING_HARNESSES[backend]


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


def _bundle_engine_version() -> str | None:
    """The engine the bundle route runs: the installed pinned bundle's record.

    Read the way the spec ``permissions`` gate reads it (``installed_bundle``,
    never a spawn). Not installed yet is unknown.
    """
    from kiro_crew.acp import kas_bundle  # noqa: PLC0415

    installed = kas_bundle.installed_bundle()
    return installed.version if installed is not None else None


def relay_engine_version(cli: tuple[int, int, int] | None = None) -> str | None:
    """The engine kiro-cli's relay runs, or ``None`` when it cannot be known.

    *cli* is the kiro-cli version when the caller already read it; else it is read
    here (``installed_kiro_cli_version``).

    kiro-cli unpacks its embedded engine into ``<data dir>/kas/<version>-<sha256>/``
    (through 3.9, :mod:`kiro_crew.acp.kas_extract_repair`) or
    ``<data dir>/runtime/<version>-<sha256>/kas/`` (from 3.10) and runs it from
    there; kiro-cli's ``--version`` names no engine and the relay's ``initialize``
    carries no ``agentInfo``. So the version is that extract's ``@kiro/agent``
    manifest, for the kiro-cli version Crew spawns. No extract yet (kiro-cli never
    ran v3 here), or a manifest that does not read, is unknown. Several extracts for
    one kiro-cli version, in either layout, answer the OLDEST, so a stale one can
    only refuse.
    """
    from kiro_crew.identity_stores import state_db_candidates  # noqa: PLC0415
    from kiro_crew.kiro_cli import installed_kiro_cli_version  # noqa: PLC0415
    from kiro_crew.mcp_hot_reload import parse_kiro_cli_version  # noqa: PLC0415

    if cli is None:
        cli = installed_kiro_cli_version()
    if cli is None:
        return None
    prefix = ".".join(str(n) for n in cli) + "-"
    found: list[tuple[tuple[int, int, int], str]] = []
    data_dirs = {db.parent for db in state_db_candidates(sys.platform, Path.home(), os.environ)}
    for data_dir in data_dirs:
        for extract in _relay_engine_extracts(data_dir, prefix):
            manifest = extract.joinpath(*_RELAY_ENGINE_PACKAGE_PARTS)
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            raw = data.get("version") if isinstance(data, dict) else None
            if not isinstance(raw, str):
                return None
            parsed = parse_kiro_cli_version(raw)
            if parsed is None:
                return None
            found.append((parsed, raw))
    return min(found)[1] if found else None


def relay_engine_shares_chats() -> bool:
    """Whether the engine kiro-cli's relay runs may host several chats. Blocking; never raises."""
    try:
        return engine_shares_chats(relay_engine_version())
    except Exception:  # noqa: BLE001 - an unreadable extract is not a shareable engine
        return False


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
    (:func:`_chat_floor` by default): on the bundle route the installed
    pinned bundle (:func:`_bundle_engine_version`), on the relay the engine
    kiro-cli unpacked (:func:`relay_engine_version`). A kiro-cli version alone
    is not enough: kiro-cli 3.1.0 through 3.2.1 ship engines that queue chats.
    With the preview on the route is the bundle (``kas_route`` rule
    ``REASON_SHARING_PREVIEW``); until the first spawn has installed it, there is
    no installed engine and the chat keeps its own process. *pin* is the
    session's own Bot pin, which decides the route as the spawn decides it.
    An unreadable version or route answers False: absence of evidence keeps the
    session on its own process. KAS machine mode (``agent_sdk/kas_machine.py``)
    answers False too: the sharing key does not carry its token file and cell, so
    a start under it neither founds nor joins a shared process. Each refusal is
    logged with its cause. Blocking (reads config and files, may run
    ``kiro-cli --version`` once); call it off the event loop.
    """
    floor = floor or _chat_floor()
    try:
        from kiro_crew.acp.kas_route import resolve_kas_route
        from kiro_crew.agent_sdk.kas_machine import configured_machine_auth

        if configured_machine_auth() is not None:
            logger.info("chat-runtime-sharing: KAS machine mode; not sharing")
            return False

        route = resolve_kas_route(pin=pin)
        if route.bundle:
            version = _bundle_engine_version()
        else:
            version = relay_engine_version()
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


#: Memory modes that may share a process. A shared process OUTLIVES any single
#: session on it, because the other sessions hold the reference -- so an
#: incognito or temporary session's teardown cannot take the process (and the
#: scratch files it wrote) with it, which is exactly what that mode promises.
#: ``create_session`` also latches ``recording_allowed`` off for the WHOLE
#: runtime when it starts a non-persistent session, so one such session joining
#: would stop recording for every other session on the process.
_SHAREABLE_MEMORY_MODES = frozenset({"persistent"})


def chat_runtime_cap(*, sharing_enabled: bool, configured: int) -> int:
    """How many sessions one chat runtime may serve.

    ``CHAT_RUNTIME_CAP`` -- 1 -- whenever sharing is off, whatever the stored
    value says. The switch is the thing an operator turns, so a cap left behind
    from an earlier experiment must not be able to pool sessions after it is
    turned off, and a cap of 1 makes every acquisition found its own entry: one
    process per session, which is the unshared behaviour.

    0 is no cap, and so is ``KIROCREW_NO_LIMITS`` lifting ``session_cap``
    (:mod:`kiro_crew.limits_off`). A negative value is read as 1 rather than
    refused. The loader already clamps it, so this is the second line of the same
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

    # 0 is "no cap", as is the measuring switch (``limits_off``).
    if int(configured) == 0 or limits_off.lifted(limits_off.SESSION_CAP):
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

    The decision itself lives here, and :func:`eligible_for_chat_sharing` is the
    boolean over it, so there is exactly one place the branches are written. The
    reason is returned rather than only logged because a refusal is invisible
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
    if memory_mode not in _SHAREABLE_MEMORY_MODES:
        return "memory_mode_not_shareable"
    origins = SHAREABLE_ORIGINS if isolates_people() else SHAREABLE_ORIGINS_POOLED
    if telemetry_channel_of(session_key) not in origins:
        return "origin_not_dashboard"
    if member_context and not member_scope_known:
        return "member_session"
    return ""


def eligible_for_chat_sharing(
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
) -> bool:
    """Whether this session may join (or found) a shared chat runtime.

    Scoped to dashboard chat slots. ``telemetry_channel_of`` is the repository's
    single classification of a session key's origin, and it answers
    ``"dashboard"`` only for a chat slot -- a cron, hook, task-runner, subagent
    or channel-bound key classifies as something else, so each keeps its own
    process without this function naming any of them.

    A chat slot is necessary but NOT sufficient. ``backend`` must also be a host
    that may share a runtime under a top-level CHAT slot, asked as membership in
    ``ACP_BACKENDS_CHAT_RUNTIME_SHARING`` -- a set decided SEPARATELY from the
    subagent ``ACP_BACKENDS_SESSION_SHARING`` on purpose (harness-parity H6):
    serving several subagent sessions on one process does not establish that a
    top-level chat session may, because the chat teardown is different and it is
    the chat teardown this membership asserts is safe. A host outside it is served
    by ``AcpRuntime`` yet its ``destroy()`` may not leave THIS session's resume
    record intact: the shared teardown destroys this session's handle to leave a
    process it may not kill, so on such a host every ordinary chat close would
    discard its own resume record. Membership is asked rather than a specific host
    being excluded, so a host added later is out until someone puts it in
    deliberately -- and it names the CHAT set, so a backend that shares subagent
    sessions is not silently granted chat sharing on top.

    This cannot be settled by the compatibility key: two sessions on the SAME
    unsupported backend have equal keys, so they would share with each other,
    which is the broken case rather than a safe one.

    A Bot (crew-member) session shares only within its own person (``trust_scope_for``).
    On a harness in :data:`BOT_SHARING_BACKENDS` the key leaves the Bot and store out,
    so one person's Bots share a process; on any other harness the key carries the
    member and its store, so two Bots' keys never match. A member whose record cannot
    be read (``member_scope_known`` False) is refused. What a member session
    needs per session (the member resource projection, the DM dashboard mount,
    the memory stub's token) is carried by ``create_session`` for that session.
    """
    return not chat_sharing_ineligible_reason(
        session_key=session_key,
        memory_mode=memory_mode,
        member_context=member_context,
        sharing_enabled=sharing_enabled,
        backend=backend,
        remote_workspace=remote_workspace,
        kas_engine_ready=kas_engine_ready,
        member_scope_known=member_scope_known,
        harness_enabled=harness_enabled,
    )


#: Reads the principal a dashboard session key's work runs for: the slot's creator,
#: as this gateway stamped it (``shared_crew.attribution.live_slot_creator``). Wired by the gateway
#: (``DashboardState``); unset in a process with no chat slots.
_principal_reader: Callable[[str], Any] | None = None


def set_share_principal_reader(reader: Callable[[str], Any] | None) -> None:
    """Install the gateway's session-key -> creator-principal reader (``None`` removes it)."""
    global _principal_reader
    _principal_reader = reader


#: Reads a dashboard session key's tree root (the top of its creator chain, by
#: the rule the slot list nests on) and whether that placement is verified
#: (``crew_mode.share_tree_placement``). Wired by the gateway (``DashboardState``);
#: unset in a process with no chat slots.
_tree_placement_reader: Callable[[str], tuple[str, bool]] | None = None


def set_share_tree_placement_reader(reader: Callable[[str], tuple[str, bool]] | None) -> None:
    """Install the gateway's session-key -> (root, verified) reader (``None`` removes it)."""
    global _tree_placement_reader
    _tree_placement_reader = reader


def share_tree_placement_of(session_key: str) -> tuple[str, bool]:
    """``(root, verified)`` for *session_key*; unverified as its own root when unreadable."""
    reader = _tree_placement_reader
    if reader is None or not session_key:
        return session_key, False
    try:
        root, verified = reader(session_key)
    except Exception:  # noqa: BLE001 - an unreadable lineage is unverified
        logger.debug(
            "chat-runtime-sharing: a session's tree placement is unreadable", exc_info=True
        )
        return session_key, False
    if not isinstance(root, str) or not root:
        return session_key, False
    return root, verified is True


def share_tree_root_of(session_key: str) -> str:
    """The root of *session_key*'s session tree, read once at its start.

    A session with no creator is its own root. With no reader wired, a reader that
    fails or one that answers nothing, the session is also its own root.
    """
    return share_tree_placement_of(session_key)[0]


def share_principal_of(session_key: str, owning_app: str = "") -> str:
    """The person *session_key*'s process is shared for, read once at its start.

    *owning_app* is the session's trusted app (``AcpProvider.owning_app``, set by
    session allocation). An app's sessions pool per app: the answer gains
    ``#app:<app>``, which only splits a scope, and a scope of one stays one.

    With :func:`isolates_people` off every session answers
    :data:`POOL_PRINCIPAL`: one pool for every caller. The rest of this docstring is
    the rule it turns on.

    The slot's creator, from the gateway's reader (a cron run's job owner there),
    when the one judgement (``shared_crew.attribution.individual_principal_id``) says
    it is one known person. Anything else (no reader, a failing reader, Unknown, a
    system component such as an app token or the internal secret, a tagged machine)
    is a scope of its own: it shares with nobody, which is the safe direction.

    With Shared Crew admission on, the person admission bound to the session
    (``scope_principal_for_session``, whose slice the process spawns in) only SPLITS
    the scope further, never joins it: that value is an admission budget key, so
    every unattributed caller and every unattended run share one bucket of it, and
    it names who sent the message, not whose session this is.

    Why the person is in the key at all: every session on one process can read
    the process's environment and scratch, so a co-tenant can present a sibling's
    stub token (``dashboard/token_auth_callers.py``). One process is one trust
    domain, and two people never share one.
    """
    principal = _person_scope(session_key)
    if owning_app and principal and principal != session_key:
        return f"{principal}#app:{owning_app}"
    return principal


def _person_scope(session_key: str) -> str:
    """:func:`share_principal_of` before the app split."""
    if not session_key:
        return session_key
    if not isolates_people():
        return POOL_PRINCIPAL
    try:
        from kiro_crew.shared_crew.admission_gate import scope_principal_for_session
        from kiro_crew.shared_crew.attribution import individual_principal_id

        reader = _principal_reader
        principal = individual_principal_id(reader(session_key) if reader is not None else None)
        if not principal:
            return session_key
        admitted = scope_principal_for_session(session_key)
    except Exception:  # noqa: BLE001 - an unreadable person is a scope of one
        logger.debug(
            "chat-runtime-sharing: principal unreadable for %s", session_key, exc_info=True
        )
        return session_key
    return f"{principal}|{admitted}" if isinstance(admitted, str) and admitted else principal


def member_scope_of(session_key: str) -> tuple[str, str]:
    """``(member id, memory store id)`` of *session_key*: ``""`` for no member.

    Read from the session's execution record, the same trusted record session
    allocation reads ``member_context`` from. A session with no record is on the
    default store, ``("", "")``. A chat that is no Bot's still names its store, so
    one person's chats on two stores never share a process (a co-tenant could
    present the other store's memory stub token). An unreadable record answers a
    store no other session names, so the session shares with nobody, and a Bot's
    member stays ``""``, which refuses it. Blocking (reads disk); call it off the
    event loop.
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


#: Harnesses whose processes one person's Bots share: everything a Bot is reaches
#: the process per session. On KAS each ``session/new`` carries the session's own
#: agent (``customAgents``), MCP array and stub token (so its memory stub, App
#: tools and member dispatch are its own), its own ``member_context`` projection,
#: and permission requests route back by ``sessionId``; ``resolve_spawn`` reads
#: no member input. A mirrored host (codex and the rest) still confirms a member
#: projection against the PROCESS's member flag, so it keeps the Bot in the key.
BOT_SHARING_BACKENDS: Final[frozenset[str]] = frozenset({ACP_BACKEND_KAS})


def trust_scope_for(
    backend: str, principal: str, member_scope: tuple[str, str]
) -> tuple[str, str, str]:
    """The key's ``(person, Bot, memory store)``: Bot and store empty where Bots share.

    Not a second sharing judgement: *principal* is :func:`share_principal_of`'s
    answer, the one place that decides who a session is shared for. This only
    says whether, for one person, the Bot and store split the process further.
    """
    if backend in BOT_SHARING_BACKENDS:
        return principal, "", ""
    return principal, *member_scope


def _freeze_env(extra_env: dict[str, str] | None) -> tuple[tuple[str, str], ...]:
    """A hashable, order-independent form of the child's extra environment."""
    if not extra_env:
        return ()
    return tuple(sorted((str(k), str(v)) for k, v in extra_env.items()))


def _freeze_path(value: str | Path | None) -> str:
    """A comparable spelling of a path-shaped spawn input (``""`` when unset).

    Both spellings of one directory have to land on the same key, and a bare
    ``str()`` does not deliver that: on Windows a ``Path`` stringifies with
    backslashes while a caller's plain string keeps the separators it was
    written with, so the same work directory would key two processes and a
    session would spawn instead of sharing. Coercing through ``Path`` first
    gives one spelling per platform, and it also folds a trailing separator,
    which is the same directory by every other measure.

    Deliberately NOT ``resolve()``: this runs on the placement path for every
    session start, and resolving touches the filesystem and can raise. The key
    compares what the caller asked to spawn with, which is what the pre-spawn
    gates judge too.
    """
    if not value:
        return ""
    return str(Path(value))


def _freeze_tool_search(settings: "ToolSearchSettings | None") -> tuple[object, ...]:
    """The Tool Search choice as sent at ``initialize``, or ``()`` when unset.

    Sent once per process in ``clientCapabilities``, so a session cannot carry
    its own -- a session joining a process configured differently would run with
    a setting it did not ask for.
    """
    if settings is None:
        return ()
    return (
        bool(settings.enabled),
        int(settings.min_pct),
        int(settings.min_tokens),
    )


@dataclass(frozen=True)
class ChatRuntimeKey:
    """Every process-level spawn input of one ``AcpRuntime``.

    One line per field on why it cannot vary between two sessions on a process:

    ``work_dir``
        Keyed for every harness but KAS off macOS (see below). The child's own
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
    ``kas_code_intelligence``
        kiro-cli's ``chat.enableCodeIntelligence`` for the session's own folder
        (``kas_cli_settings.kiro_cli_code_intelligence_enabled``). KAS takes it once,
        in ``initialize``, from the founder's folder, so a session whose folder says
        otherwise founds its own process. Always True for other backends.
    ``trust_scope``
        ``(person, Bot, memory store)``: the person the session's work runs for
        (:func:`share_principal_of`), then the Bot (crew member) and memory store
        of the session (:func:`member_scope_of`, ``""`` for a session that is no
        member). Not a spawn input: it is the sharing SCOPE. Every session on one
        process can read the process's environment and scratch, so co-tenants
        can act as one another; the scope keeps that inside one person. Two
        people never share. On KAS (:data:`BOT_SHARING_BACKENDS`) the Bot and
        store slots are empty, so one person's Bots share a process: each
        session's tools, memory stub and approvals are its own, and the sandbox
        never was a boundary between one operator's Bots (``memory_stores`` is
        readable to the operator's own agents, ``sandbox_leaves``). Elsewhere two
        Bots never share. A person whose sessions spawn in a containment
        slice of their own (Shared Crew admission) keys that slice too.
    ``tool_surface_pinned``
        Whether the session's agent decides the process's MCP Tool Search alone
        (:func:`agent_pins_tool_surface`: Tool Search on, spec grants no loader).
        Such a session keys ``agent`` and ``spec_generation`` even on KAS, so it
        neither joins another spec's process nor lets another spec join its own.

    On KAS, ``agent``, ``model``, ``reasoning_effort``, ``spec_generation`` and
    ``launch_agent`` are left EMPTY (:data:`KAS_PER_SESSION_FIELDS`). Each reason
    above is about ``kiro-cli`` reading the field once at startup (``--agent``,
    ``--model``, the ``cli.json`` effort row). KAS has no ``--agent`` and no
    ``--model``: each session sends its own agent in ``session/new``'s
    ``customAgents``, activates it with ``session/set_mode``, and sets its model and
    ``effortLevel`` with ``session/set_config_option``; and the spec freshness and
    fork-governance gates run for every session when its payload is built.
    Off macOS, ``work_dir`` is per session on KAS too. Each session sends its own
    folder as ``session/new``'s ``cwd``, KAS runs that session's shell and file
    tools there, and Crew builds the session's payload (agent spec, steering,
    hooks consent, project MCP holds, spec gates) from that folder
    (``AcpRuntime._kas_custom_agents``). The OS sandbox hides the same
    credential paths whatever the folder, so a joiner's folder is as reachable
    as it would be from a process of its own. The one per-folder OS rule is the
    read-only seal on the folder's project MCP files, made at spawn, so it is
    keyed instead as ``project_seal``. On macOS a delegated runtime is bound to
    one folder by descriptor (``bind_voice_safe_agent_workspace``) and Seatbelt
    seals absent names too, so ``work_dir`` stays keyed there.
    ``project_seal``
        The project MCP files of the session's folder that exist now: the files
        the founder's spawn seals read-only (``project_mcp_targets``; the Linux
        launcher binds only files that exist). Empty when ``work_dir`` is keyed,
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
    trust_scope: tuple[str, str, str] = ("", "", "")
    tool_surface_pinned: bool = False
    project_seal: tuple[str, ...] = ()
    kas_code_intelligence: bool = True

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
        trust_scope: tuple[str, str, str] | None = None,
        tool_surface_pinned: bool = False,
        spawn_sandbox_mode: str | None = None,
        project_seal: tuple[str, ...] = (),
        kas_code_intelligence: bool = True,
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
        *project_seal* is :func:`project_seal_of` for *work_dir*, read by the caller
        off the event loop; it is keyed only where ``work_dir`` is not.
        """
        per_session = per_session_fields(acp_backend)
        if tool_surface_pinned:
            per_session = per_session - TOOL_SURFACE_FIELDS
        folder_per_session = "work_dir" in per_session
        return cls(
            work_dir="" if folder_per_session else _freeze_path(work_dir),
            project_seal=tuple(sorted(project_seal)) if folder_per_session else (),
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
            trust_scope=trust_scope or ("", "", ""),
            tool_surface_pinned=bool(tool_surface_pinned),
            kas_code_intelligence=bool(kas_code_intelligence),
        )


#: The key fields a KAS session carries per session, so a KAS key leaves them
#: empty (see :class:`ChatRuntimeKey`). ``work_dir`` joins them off macOS only.
KAS_PER_SESSION_FIELDS: Final[frozenset[str]] = frozenset(
    {"agent", "model", "reasoning_effort", "spec_generation", "launch_agent"}
    | (set() if sys.platform == "darwin" else {"work_dir"})
)


def project_seal_of(work_dir: str | Path | None) -> tuple[str, ...]:
    """The project MCP files of *work_dir* a spawn there would seal: those that exist.

    The key's ``project_seal`` (:class:`ChatRuntimeKey`). Blocking (stats files);
    call it off the event loop.
    """
    from kiro_crew.project_mcp_files import project_mcp_targets

    if not work_dir:
        return ()
    return tuple(t for t in project_mcp_targets(os.fspath(work_dir)) if os.path.isfile(t))


#: The key fields a claude session carries per session, so a claude key leaves them
#: empty. claude-agent-acp takes no ``--agent`` and no ``--model``: the spawn
#: (``ClaudeHarness.resolve_spawn``) reads none of them, each session writes its own
#: settings seed and ``_meta.claudeCode`` envelope from its own agent and model
#: (``ClaudeHarness.prepare_session``, which also runs the spec freshness gate for
#: that agent), and sets its model and effort with ``session/set_model`` and
#: ``session/set_config_option``.
CLAUDE_PER_SESSION_FIELDS: Final[frozenset[str]] = frozenset(
    {"agent", "model", "reasoning_effort", "spec_generation", "launch_agent"}
)

#: Per harness: the key fields its sessions carry per session, so sessions that
#: differ only in them may share one process (a lead and its workers, say). The one
#: place a harness opts into that; a harness not listed keys every field, so its
#: sessions share only when everything matches. A harness joins with its own PR.
PER_SESSION_FIELDS_BY_BACKEND: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {ACP_BACKEND_KAS: KAS_PER_SESSION_FIELDS, ACP_BACKEND_CLAUDE: CLAUDE_PER_SESSION_FIELDS}
)

#: Harnesses whose founder's spec decides the process's MCP tool surface at
#: ``initialize`` (:func:`agent_pins_tool_surface`). claude-agent-acp takes each
#: session's MCP array and tools in that session's own ``session/new``, so no spec
#: of its sessions pins the process.
FOUNDER_TOOL_SURFACE_BACKENDS: Final[frozenset[str]] = frozenset({ACP_BACKEND_KAS})


def keys_tool_surface(backend: str) -> bool:
    """Whether a session of *backend* may have to key its spec for the tool surface:
    the harness takes the spec per session, and its founder's spec decides the
    process's tool surface."""
    return backend in FOUNDER_TOOL_SURFACE_BACKENDS and bool(
        per_session_fields(backend) & TOOL_SURFACE_FIELDS
    )


def per_session_fields(backend: str) -> frozenset[str]:
    """The key fields *backend* takes per session (empty for an unlisted harness)."""
    return PER_SESSION_FIELDS_BY_BACKEND.get(backend, frozenset())


#: The key fields that name the agent spec. KAS takes the spec per session, but
#: MCP Tool Search is decided once per process at ``initialize`` from the
#: founder's spec (``runtime_spawn_launch`` handshake), and a session whose spec
#: grants no ``tool_search`` loader is refused on a process that defers
#: (``_refuse_if_loader_unreachable``). Such a session keeps these fields keyed.
TOOL_SURFACE_FIELDS: Final[frozenset[str]] = frozenset({"agent", "spec_generation"})


def agent_pins_tool_surface(
    work_dir: str | Path | None, agent: str, tool_search: "ToolSearchSettings | None"
) -> bool:
    """Whether *agent* must not share a process founded by another agent spec.

    The founder's spec decides two things for the whole process at spawn: whether
    MCP runs at all (a spec that mounts nothing switches it off,
    ``_send_mcp_off_if_toolless``) and, whenever Tool Search settings are sent
    (enabled or not), the deferral and its ``neverDefer`` list. So the session
    keys its own agent and spec when its projected spec mounts nothing, when
    Tool Search settings are sent and the spec grants no loader, or when the
    spec cannot be read. A loader-granting agent with tools
    shares across agents: whatever the founder's ``neverDefer`` leaves deferred,
    its own loader can still reach. Blocking (reads the spec); call it off the
    event loop.

    shortcut: a loader-granting joiner's job tools may sit behind the loader when
    the founder is another agent; key ``job_tool_ids`` too if that costs turns.
    """
    try:
        from kiro_crew.acp.client_mcp_array import spec_is_toolless
        from kiro_crew.acp.harness.kas import resolve_projected_spec
        from kiro_crew.agent_sdk.tool_search import spec_grants_tool_search
        from kiro_crew.config.paths import kiro_agents_dir

        # A read, not a spawn: no materialization here. A spec not written yet is
        # unreadable, which pins the session to its own agent (the safe answer).
        spec = resolve_projected_spec(kiro_agents_dir(), agent, work_dir)[0]
    except Exception:  # noqa: BLE001 - an unreadable spec keeps its own agent's process
        logger.debug("chat-runtime-sharing: tool surface unreadable for %s", agent, exc_info=True)
        return True
    if spec_is_toolless(spec):
        return True
    # Any Tool Search settings on the wire, enabled or not, carry the founder's
    # ``neverDefer`` list, which KAS applies even with ``enabled`` false.
    if tool_search is None:
        return False
    return not spec_grants_tool_search(spec)


#: Largest agent spec this will hash. A spec is a few kilobytes of JSON or
#: markdown; a file past this bound is not one, and hashing an arbitrary number of
#: bytes on the placement path of every eligible start is not a cost this may take.
#: Exceeding it FRAGMENTS rather than hashing a prefix: a prefix hash would answer
#: "same" to a rewrite past the cap, which is the exact evasion the hash exists to
#: catch.
_SPEC_READ_CAP_BYTES = 1 << 20


def _observe_spec_bytes(path: Path) -> str | None:
    """One spec file's content token, or None when it cannot be observed.

    Read through ``pinned_fs.open_fenced_for_read``, the repository's own gate,
    rather than ``Path.read_bytes``. An agents directory is agent-writable, so a
    by-name read is a check-to-open window: the name can be re-pointed at a
    credential file between the resolution and the read. That reader refuses a
    link at the final component, refuses a non-regular or hardlinked file, reads
    the kernel's own path back off the descriptor and asks the sensitive-path
    fence about it. Hashing a spec must not become a way to hash ``~/.aws``.

    One DESCRIPTOR serves the read and the security check: the size check, the
    read and the sensitive-path identity all come from the same open inode, so a
    link cannot be swapped in between opening and reading. Two brackets guard
    against a write landing DURING the observation. The fd is fstat'd before and
    after the read, which catches an IN-PLACE rewrite (its mtime moves on the same
    inode). A by-name re-stat afterwards catches a write delivered by RENAME,
    which the fd bracket cannot: an atomic replace swaps a new inode under the
    name while the still-open fd keeps reading the old one, so only the NAME's
    identity reveals it. A mismatch on either fragments rather than hashing bytes
    the spawn will not load.

    The token carries the byte length beside the digest. The digest alone would
    do; the length makes a log line or a failing assertion readable without
    hashing anything to compare against.
    """
    from kiro_crew.pinned_fs import open_fenced_for_read
    from kiro_crew.security import is_sensitive_canonical_path

    try:
        fd = open_fenced_for_read(path, fence=is_sensitive_canonical_path)
    except (OSError, ValueError):
        return None
    try:
        before = os.fstat(fd)
        if before.st_size > _SPEC_READ_CAP_BYTES:
            return None
        data = os.read(fd, _SPEC_READ_CAP_BYTES)
        after = os.fstat(fd)
        if (before.st_mtime_ns, before.st_size, before.st_ino, before.st_dev) != (
            after.st_mtime_ns,
            after.st_size,
            after.st_ino,
            after.st_dev,
        ):
            return None
        if len(data) != after.st_size:
            # A short read is not the file: hashing what arrived would answer
            # "same" for two files sharing a prefix.
            return None
        # The fd bracket above catches an IN-PLACE rewrite (its mtime moves on the
        # same inode), but it is BLIND to a write delivered by RENAME: a
        # ``write_text`` / atomic replace unlinks the observed inode and swaps a
        # NEW one in under the name, so the still-open fd keeps reading the old,
        # now-orphaned inode -- ``before`` and ``after`` on it stay identical while
        # the name the spawn will actually load has changed underneath. Re-stat by
        # NAME and compare against the inode this observation was pinned to; a
        # rename moves the name's ``(ino, dev)`` (and its mtime), so the mismatch
        # fragments rather than hashing a generation the child will not load.
        try:
            by_name = os.stat(path)
        except OSError:
            return None
        if (by_name.st_ino, by_name.st_dev, by_name.st_mtime_ns, by_name.st_size) != (
            before.st_ino,
            before.st_dev,
            before.st_mtime_ns,
            before.st_size,
        ):
            return None
    except OSError:
        return None
    finally:
        os.close(fd)
    return f"{len(data)}-{hashlib.sha256(data).hexdigest()}"


def agent_spec_generation(work_dir: str | Path | None, agent: str) -> str:
    """A token that CHANGES whenever the spec the spawn will load changes.

    ``kiro-cli`` resolves ``--agent`` against ``<work_dir>/.kiro/agents`` before
    the user-level directory, and reads what it finds once at startup. Both
    scopes are therefore observed, in that order, and both go into the token:
    which one wins is the child's decision, not this function's, and an edit to
    either is a different process configuration.

    The observation is the file's CONTENT, hashed, and not its stat metadata. A
    stat triple of mtime, size and inode is cheaper and is what this repository's
    freshness gates compare, but they compare it to detect a change they will then
    react to, while this one has to survive a change made deliberately to look
    like none: a revocation rewritten to the same byte length with its mtime
    restored keeps every field of that triple, and the key would stay equal while
    the granted surface differed. Hashing is the only answer that cannot be
    dressed up, and a spec is a small file read once per eligible start.

    Bracketed stat-read-stat, the same rule the derived-spec gate uses: the file
    is stat'd, read, and stat'd again, and a mismatch means a write landed inside
    the read -- so the bytes may be half of one spec and half of another. That is
    not an observation, and it fragments rather than being reported.

    Blocking I/O: call it off the event loop.

    An absent spec contributes ``-``, which is a REAL answer rather than a
    failure: both sides agree the file is not there, and the child falls back the
    same way for both. A name that is not a registered agent is NOT such an
    answer -- it is a refusal that resolves to no path in any scope -- so it
    fragments to a unique token instead of folding to ``-``. Every other failure
    -- unstattable, unreadable, unstable across the bracket, or larger than the
    read cap -- contributes a unique token too, so a start that cannot prove the
    generation founds its own process rather than joining on an unproven match.
    Absence of evidence must not admit a join.
    """
    parts: list[str] = []
    candidates: list[Path | None] = []
    try:
        from kiro_crew.agent import (
            agent_spec_path,
            is_registered_agent_name,
            kiro_agents_dir_path,
        )
        from kiro_crew.config.paths import project_agents_dir

        # A name that is not a registered agent -- malformed, path-shaped, or
        # simply unknown -- is a REFUSAL, not an absence: agent_spec_path returns
        # None for it in every scope, which would otherwise fold to the same "-"
        # a genuinely-absent spec contributes, so a start whose agent name cannot
        # be resolved would share a runtime with one whose spec is really gone.
        # Fragment instead, so such a start founds its own process.
        if not is_registered_agent_name(agent):
            return f"unresolved-{uuid.uuid4().hex}"

        # Both resolved through the repository's own helpers rather than spelled
        # out here: the workspace scope is the directory kiro-cli itself searches
        # first (no upward walk), and the user scope honours KIRO_HOME, so a
        # literal would reintroduce the split brain those resolvers exist to close.
        scopes: list[Path] = []
        if work_dir:
            scopes.append(project_agents_dir(work_dir))
        scopes.append(kiro_agents_dir_path())
        # The crewmate folder too: KAS resolves the Bot conductor and worker, and a
        # Bot's own spec, from there (``acp.harness.kas.resolve_projected_spec``),
        # so an edit there is a different process configuration as well.
        from kiro_crew.config.paths import mate_agents_dir

        scopes.append(mate_agents_dir())
        for scope in scopes:
            try:
                candidates.append(agent_spec_path(agent, agents_dir=scope))
            except Exception:
                # An ambiguous or malformed resolution is not a generation this
                # function may guess at, so it fragments like an unstattable file.
                return f"unresolved-{uuid.uuid4().hex}"
    except Exception:
        return f"unresolved-{uuid.uuid4().hex}"
    for path in candidates:
        if path is None:
            parts.append("-")
            continue
        observed = _observe_spec_bytes(path)
        if observed is None:
            return f"unobservable-{uuid.uuid4().hex}"
        parts.append(observed)
    return "|".join(parts)


#: Tool entries that put kiro-cli's native subagent tool on an agent's surface.
_NATIVE_SUBAGENT_TOOLS = frozenset(
    {"*", "@builtin", "subagent", "use_subagent", "invoke_sub_agent"}
)


def spec_grants_native_subagents(spec: object) -> bool:
    """Whether an agent spec can start the harness's own (native) subagents.

    On kiro-cli and codex such a subagent's frames name its own session, which
    the runtime can route to the chat only while exactly ONE session is registered
    (``runtime_frame_accounting``); beside a co-tenant its approval requests are
    auto-rejected. So a chat whose agent can start them keeps its own process,
    except on a KAS engine at or above :data:`KAS_NATIVE_SUBAGENT_SHARING_MIN_ENGINE`,
    whose sub-agent frames carry the parent's ``sessionId``
    (``providers.chat_share.resolve_chat_share``).

    Fails closed: anything that is not a readable spec with a tools list answers
    True, because the default agent kiro-cli falls back to grants every built-in.
    """
    if not isinstance(spec, dict):
        return True
    excluded_raw = spec.get("excludedTools")
    excluded = (
        {t for t in excluded_raw if isinstance(t, str)} if isinstance(excluded_raw, list) else set()
    )
    if "*" in excluded or excluded & {"subagent", "use_subagent", "invoke_sub_agent"}:
        return False
    raw = spec.get("tools")
    if raw == "*":
        return True
    if not isinstance(raw, list):
        return True
    entries = {t for t in raw if isinstance(t, str)}
    if entries & _NATIVE_SUBAGENT_TOOLS:
        return True
    return any(t.startswith(("subagent/", "@builtin/subagent")) for t in entries)


def agent_spawns_native_subagents(
    work_dir: str | Path | None, agent: str, backend: str = ""
) -> bool:
    """:func:`spec_grants_native_subagents` for the spec a spawn of *agent* loads.

    On KAS, the spec KAS is handed (``resolve_projected_spec``), which also finds
    the Bot conductor and worker in the crewmate folder. Elsewhere, kiro-cli's
    order (the work directory's agents, then the user's, which for the Bot
    conductor and worker is the crewmate folder, ``paths.spec_dir_for``), with
    the projection's own reader. Blocking: call it off the event loop. Any
    failure to find or read the spec answers True (fail closed).

    shortcut: read once before placement, not re-confirmed after acquisition
    like the keyed inputs; a spec edited to grant subagents in that window can
    still join once. Upgrade by keying the answer if it proves to matter.
    """
    try:
        from kiro_crew.agent import is_registered_agent_name, kiro_agents_dir_path
        from kiro_crew.agent_sdk.agent_specs import agent_spec_absent, load_agent_spec
        from kiro_crew.config.paths import project_agents_dir, spec_dir_for

        if not is_registered_agent_name(agent):
            return True
        if backend == ACP_BACKEND_KAS:
            from kiro_crew.acp.harness.kas import resolve_projected_spec
            from kiro_crew.config.paths import kiro_agents_dir

            spec = resolve_projected_spec(kiro_agents_dir(), agent, work_dir)[0]
            return spec_grants_native_subagents(spec)
        scopes: list[Path] = []
        if work_dir:
            scopes.append(project_agents_dir(work_dir))
        # The user level as every by-name spec reader resolves it: the Bot
        # conductor and worker are read from the crewmate folder (``spec_dir_for``).
        scopes.append(spec_dir_for(agent, kiro_agents_dir_path()))
        for scope in scopes:
            if scope.is_dir() and not agent_spec_absent(scope, agent):
                return spec_grants_native_subagents(load_agent_spec(scope, agent))
    except Exception:
        return True
    return True


__all__ = [
    "CHAT_RUNTIME_SHARING_PREVIEW",
    "KAS_CHAT_SHARING_MIN_ENGINE",
    "KAS_NATIVE_SUBAGENT_SHARING_MIN_ENGINE",
    "SHAREABLE_ORIGINS",
    "CLAUDE_PER_SESSION_FIELDS",
    "FOUNDER_TOOL_SURFACE_BACKENDS",
    "KAS_PER_SESSION_FIELDS",
    "PER_SESSION_FIELDS_BY_BACKEND",
    "TOOL_SURFACE_FIELDS",
    "ChatRuntimeKey",
    "agent_pins_tool_surface",
    "agent_spawns_native_subagents",
    "agent_spec_generation",
    "chat_runtime_cap",
    "chat_runtime_sharing_enabled",
    "chat_runtime_sharing_preview_on",
    "chat_runtime_sharing_harness_enabled",
    "chat_sharing_ineligible_reason",
    "keys_tool_surface",
    "per_session_fields",
    "eligible_for_chat_sharing",
    "engine_shares_chats",
    "kas_chat_sharing_ready",
    "member_scope_of",
    "relay_engine_shares_chats",
    "relay_engine_version",
    "set_share_principal_reader",
    "share_principal_of",
    "share_tree_root_of",
    "spec_grants_native_subagents",
    "trust_scope_for",
    "BOT_SHARING_BACKENDS",
]
