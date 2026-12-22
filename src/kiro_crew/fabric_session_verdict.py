"""The facts the runtime fabric reads about one session's placement, and three answers.

Fabric-only: with the ``runtime_fabric`` switch off nothing imports it. The share
placement (``providers.chat_share_fabric``) asks :func:`join_refusal`, and a sub-agent or
workflow step about to run on its parent chat's engine asks the same question through
:func:`child_may_ride`. The idle sweep (``session_hibernate``) asks
:func:`may_hibernate_early` and the HTTP front's session setup asks
:func:`http_replace_scope`. An answer decides only from the facts here; the checks a caller
already makes stay with it
(``chat_sharing_ineligible_reason``, ``session_idle_clock.hibernate_limit``,
``fabric_runtime_session_setup.session_confined``), and every one of them must agree.

The answers:

* :func:`join_refusal` (:func:`may_join_shared_engine` is the boolean over it): why the
  session keeps an engine of its own.
* :func:`http_replace_scope`: which MCP entries the HTTP front may replace.
* :func:`may_hibernate_early`: whether an idle session may leave before the ordinary
  idle timeout.

Facts describe the session, never a person: every caller of the gateway shares one pool.
"""

from __future__ import annotations

import asyncio
import enum
import logging
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final, Literal

logger = logging.getLogger(__name__)


class Tri(enum.Enum):
    """A fact that is read and may be unreadable. An unset fact is ``None``, not UNKNOWN."""

    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


#: Why a session gave up a shared engine mid-placement (``acp.engine_native_leave``).
ENGINE_NATIVE_LEAVE: Final = "engine_native_leave"

#: :func:`join_refusal`'s code for an engine that starts MCP servers itself. The one refusal
#: a session goes past, and only back to the engine that may still hold it
#: (``providers.chat_share_fabric``), with those servers held back.
SESSION_ENGINE_NATIVE: Final = "session_engine_native"

HttpScope = Literal["all", "control_plane", "none"]


@dataclass(frozen=True)
class SessionFacts:
    """One session's facts for one placement; a new placement reads them again.

    Each slot has one owner, the only code that fills it and the only rule that acts on
    it. ``None`` is a slot its owner does not fill: no answer changes on it.

    * ``bound_work_dir``: the session runs in a folder of its own
      (``session_mounts.confined``).
    * ``remote_workspace``: the placement is in a session environment, as the start
      passes it to ``resolve_chat_share``.
    * ``hard_limits``: whether the gateway's ``dashboard.shared_crew.hard_limits`` is on.
      Owner: the share placement; decides joining.
    * ``masks``: whether the edition hides or seals any directory for the session
      (``platform.interfaces.SessionMasks``, both lists). UNKNOWN: unreadable.
      Owner: the share placement; decides joining (:func:`mask_tree`).
    * ``registry_declared``: whether the host declares an MCP registry. Owner: the
      HTTP front's session setup; decides the HTTP scope.
    * ``org_rule_start``: the organization's sandbox rule the placement starts from, one
      of ``mcp_gateway.http_rule.VERDICTS`` (``http_rule.start_rule``, kept per chat
      across a hibernation). Owner: the same setup; decides the HTTP scope.
    * ``resumable``: whether a later ``session/load`` can bring the session back
      (``session_hibernate.resumable``). Owner: the idle sweep; decides early hibernation.
    * ``engine_native``: whether the engine starts MCP servers of its own for the
      session, outside Crew's session scope (``agent_sdk.kas_engine_native``). UNKNOWN:
      unreadable, which counts as YES. Owner: the share placement; decides joining, and
      whether a child rides its parent's engine (:func:`child_may_ride`). A re-injection
      reads it again for a session on a shared engine (``acp.engine_native_leave``).
    """

    bound_work_dir: bool = False
    remote_workspace: bool = False
    hard_limits: bool = False
    masks: Tri | None = None
    registry_declared: bool | None = None
    org_rule_start: str | None = None
    resumable: bool | None = None
    engine_native: Tri | None = None


@dataclass(frozen=True)
class RefusalRow:
    """One code a start's join refusal can carry; ``main_twin`` is main's code for the
    same refusal, ``None`` for one only the fabric gives."""

    code: str
    main_twin: str | None


#: Every join refusal code the package gives. ``test_fabric_session_verdict.py`` reads
#: the codes from the source and fails on one missing here, so a new code joins this
#: table, and ``metrics.chat_runtime_share.FABRIC_REFUSAL_REASONS`` when main has no twin
#: of it, in the same change.
JOIN_REFUSALS: Final[tuple[RefusalRow, ...]] = (
    RefusalRow("sharing_disabled", "sharing_disabled"),
    RefusalRow("backend_not_chat_shareable", "backend_not_chat_shareable"),
    RefusalRow("harness_switched_off", "harness_switched_off"),
    RefusalRow("kas_engine_not_shareable", "kas_engine_not_shareable"),
    RefusalRow("mcp_registry_governed", "mcp_registry_governed"),
    RefusalRow("session_environment", "session_environment"),
    RefusalRow("session_workspace", "session_workspace"),
    RefusalRow("memory_mode_not_shareable", "memory_mode_not_shareable"),
    RefusalRow("origin_not_dashboard", "origin_not_dashboard"),
    RefusalRow("member_session", "member_session"),
    RefusalRow("auto_permission_mode", "auto_permission_mode"),
    RefusalRow("native_subagents", "native_subagents"),
    RefusalRow("session_masks_unreadable", None),
    RefusalRow("shared_crew_hard_limits", None),
    RefusalRow("session_engine_native", None),
)


def facts_in_memory(session_key: str | None, *, remote_workspace: bool) -> SessionFacts:
    """The facts of *session_key* that need no read, for a caller on the event loop."""
    from kiro_crew import session_mounts

    return SessionFacts(
        bound_work_dir=session_mounts.confined(session_key),
        remote_workspace=remote_workspace,
        hard_limits=hard_limits_in_memory(),
    )


def hard_limits_in_memory() -> bool:
    """Shared Crew's hard mode as the adopted config has it, for the readers on the event
    loop (prices and limits). The placement reads the file (:func:`facts_at_placement`);
    here too a config that cannot be read counts as on."""
    from kiro_crew.config import live
    from kiro_crew.shared_crew.preview import preview_enabled

    if not preview_enabled():
        return False
    try:
        return live.adopted().dashboard.shared_crew.hard_limits is True
    except Exception:  # noqa: BLE001 - main's limits are the safe answer
        return True


def facts_at_placement(
    session_key: str | None,
    *,
    remote_workspace: bool,
    backend: str,
    agent: str,
    work_dir: str | Path | None,
) -> SessionFacts:
    """The facts of *session_key*'s placement that have a reader today. Blocking: the
    edition's masks may read the filesystem, the agent's spec is a file, and hard mode is
    read as a launch reads it (``shared_crew.containment.hard_limits_on``: fresh, an
    unreadable config counts as on)."""
    from kiro_crew.shared_crew.containment import hard_limits_on

    facts = facts_in_memory(session_key, remote_workspace=remote_workspace)
    return replace(
        facts,
        hard_limits=hard_limits_on(),
        masks=read_masks(session_key),
        engine_native=read_engine_native(session_key, backend, agent, work_dir),
    )


def read_engine_native(
    session_key: str | None, backend: str, agent: str, work_dir: str | Path | None
) -> Tri:
    """Whether the engine starts MCP servers itself for *agent* in *work_dir*. Blocking."""
    from kiro_crew.agent_sdk.kas_engine_native import engine_native

    return engine_native(backend, agent, work_dir, session_key or "")


def read_masks(session_key: str | None) -> Tri:
    """Whether the edition hides or seals any directory for *session_key*. Blocking.

    Asked with the identity the spawn asks with (``acp.launch.resolve_session_masks``),
    and either list counts: two sessions whose read-only folders differ run under
    different masks too. A failed answer is UNKNOWN, so the session starts a process of
    its own, where the spawn's own resolution refuses it. An edition without the method
    has asked for nothing.
    """
    from kiro_crew.platform.context import current_context
    from kiro_crew.platform.interfaces import SpawnIdentity

    try:
        ask = getattr(current_context().sandbox, "session_masks", None)
        if ask is None:
            return Tri.NO
        masks = ask(SpawnIdentity(session_key or ""))
        return Tri.YES if tuple(masks.hidden_dirs) or tuple(masks.readonly_dirs) else Tri.NO
    except Exception:  # noqa: BLE001 - unreadable is an answer: an engine of its own
        logger.warning("the session masks of %s are unreadable", session_key, exc_info=True)
        return Tri.UNKNOWN


def mask_tree(facts: SessionFacts | None, session_key: str) -> str:
    """The session tree a process with *facts*' masks serves, ``""`` when it has none.

    The masks are the process's (``platform.interfaces.SpawnIdentity``: one process, one
    session tree), so a masked session shares only inside its own tree, as on main. Reads
    the gateway's live slots: call it on the event loop.
    """
    if facts is None or facts.masks is not Tri.YES:
        return ""
    from kiro_crew.agent_sdk.chat_runtime_sharing import share_tree_placement_of

    return share_tree_placement_of(session_key)[0]


def join_refusal(facts: SessionFacts) -> str:
    """The :data:`JOIN_REFUSALS` code that keeps the session on its own engine, or ``""``.

    The two refusals main has too, in the order ``chat_sharing_ineligible_reason`` asks,
    then Shared Crew's hard mode, then masks that could not be read, then an engine that
    starts MCP servers itself. Hard mode promises each admitted turn its person's slice,
    and a shared engine runs in the instance slice.
    Masks that were read refuse nothing: they key the process (:func:`mask_tree`).
    """
    if facts.remote_workspace:
        return "session_environment"
    if facts.bound_work_dir:
        return "session_workspace"
    if facts.hard_limits:
        return "shared_crew_hard_limits"
    if facts.masks is Tri.UNKNOWN:
        return "session_masks_unreadable"
    if _engine_native(facts):
        return "session_engine_native"
    return ""


def _engine_native(facts: SessionFacts | None) -> bool:
    return facts is not None and facts.engine_native in (Tri.YES, Tri.UNKNOWN)


def may_join_shared_engine(facts: SessionFacts) -> bool:
    """Whether no fact here keeps the session off a shared engine."""
    return not join_refusal(facts)


def child_may_ride(
    parent: SessionFacts | None, child: SessionFacts | None, *, serves_other_chats: bool
) -> bool:
    """Whether a sub-agent or a workflow step may run on its parent chat's engine.

    An engine that serves only the parent's tree takes every child, as on main. One other
    chats share takes a child only when the engine starts no MCP server itself for the
    parent or for the child. *child* is ``None`` until it was read (:func:`child_facts`),
    as when a spawn is priced: the run asks again before it starts.
    """
    return not serves_other_chats or not (_engine_native(parent) or _engine_native(child))


def _shared_kas_host(sessions: Any, parent_key: str) -> tuple[Any, Any] | None:
    """The provider and runtime of *parent_key*'s chat when it is a KAS engine other chats
    may share, else ``None``."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    get_provider = getattr(sessions, "get_provider", None)
    provider = get_provider(parent_key) if get_provider is not None and parent_key else None
    client = getattr(provider, "_client", None)
    runtime = getattr(client, "_runtime", None)
    shared = getattr(client, "_shared_runtime", False) is True
    if shared and getattr(runtime, "acp_backend", None) == ACP_BACKEND_KAS:
        return provider, runtime
    return None


async def child_facts(
    sessions: Any, parent_key: str, child_key: str, *, agent: str, work_dir: str | Path | None
) -> SessionFacts | None:
    """The facts :func:`rides_parent` asks of a child about to start, read off the loop.

    ``None`` when the parent's engine is its own, which reads nothing. An unnamed agent or
    folder is the engine's own, as ``AcpRuntime.create_session`` resolves them.
    """
    host = _shared_kas_host(sessions, parent_key)
    if host is None:
        return None
    runtime = host[1]
    native = await asyncio.to_thread(
        read_engine_native,
        child_key,
        runtime.acp_backend,
        agent or getattr(runtime, "_agent", "") or "",
        work_dir or getattr(runtime, "_work_dir", None),
    )
    return SessionFacts(engine_native=native)


def rides_parent(sessions: Any, parent_key: str, child: SessionFacts | None) -> bool:
    """:func:`child_may_ride` for the chat *parent_key* as it stands now. Reads memory only."""
    host = _shared_kas_host(sessions, parent_key)
    if host is None:
        return True
    parent = getattr(host[0], "_session_facts", None)
    return child_may_ride(
        parent if isinstance(parent, SessionFacts) else None, child, serves_other_chats=True
    )


def http_replace_scope(facts: SessionFacts) -> HttpScope:
    """Which MCP entries the HTTP front may replace: ``"all"``, only Kiro Crew's own
    (``"control_plane"``), or ``"none"``.

    Under a declared MCP registry the engine drops every entry that is not a registry
    pointer, and only a stdio entry can carry the mark, so nothing is replaced. A session
    whose other servers were handed back to the engine keeps them as main's entries.
    """
    from kiro_crew.mcp_gateway.http_rule import HAND_BACK

    if facts.registry_declared:
        return "none"
    return "control_plane" if facts.org_rule_start == HAND_BACK else "all"


def may_hibernate_early(facts: SessionFacts) -> bool:
    """Whether no fact here holds an idle session to the ordinary idle timeout.

    A remote workspace does (ending the runtime stops the commands still running there),
    and so does a session that cannot be resumed: its next start would know nothing of
    the conversation.
    """
    return not facts.remote_workspace and facts.resumable is not False
