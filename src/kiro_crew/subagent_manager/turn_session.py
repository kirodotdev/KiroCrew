"""What a sub-agent's turn does on its session before the stream starts.

``run_turn._run_inner_impl`` calls these in order: a continuation's protected memory mode
(``restore_memory_mode``, before any session exists), the tool-approval policy the run
inherits (``resolve_parent_policy``), the refusal of a run whose narrowed MCP selection
does not hold (``refuse_unheld_mcp_selection``), the factory kwargs of its session start and
the sharing plan they follow (``start_kwargs``, which reads ``takes_focused_prefix``, the test
by which ``task_message`` puts ``_SYSTEM_PREFIX`` on the task), the session it runs on, shared
or dedicated (``acquire_session``, which holds a new session until its agent spec's MCP servers
report, at most ``mcp_problems.unattended_mcp_wait``), the cleanup identity of that session and the
judgement of its backend's guards (``session_started``, over ``capture_cleanup_identity``),
the refusal of a run whose model pin that session withheld (``refuse_withheld_pin``), the
child's memory, crew activity and folder steering (``prepare_child_context``), the
records and the spawn event a restart and the panel read (``persist_spawn_records``), and
the ``AgentSpawn`` and ``UserPromptSubmit`` hooks with their clock bookkeeping
(``fire_prompt_hooks``). Each takes the run's ``RunEventCoordinator`` as ``self``, except
``restore_memory_mode``, which needs only the run's record, ``refuse_withheld_pin``, which
needs the record and the session, and
``session_start_notice``, the line saying the agent's file refuses every shell command, or
naming a named agent's ``model`` pin a claude session does not apply, which needs the same,
and ``harness_servers``, the servers a fused-name harness was handed, read at each tool
dispatch, which needs only the client.

The turn body runs on ``kiro_crew.subagent``'s globals (``bind_component_globals``), and
tests patch names there (``sel``, ``time``, ``_redact``, the session re-projection
helpers). These functions read those names through ``_facade()`` at call time, so a patch
on the facade reaches them exactly as it reaches the turn body. ``turn_`` and not ``run_``:
every ``run_*.py`` sibling is a module ``RunEventCoordinator`` binds members from, and these
are plain functions the turn body calls.

The manager fields this module reads (it writes none): ``_agents``, ``_await_late_start``,
``_create_shared_session``, ``_ctx_builder``, ``_ensure_dedicated_start_priced``,
``_fire_event``, ``_gate_exit_reset``, ``_gate_wait_mark``, ``_get_parent_runtime``,
``_global_approval_mode``, ``_is_cc_provider``, ``_is_yolo``, ``_note_startup_progress``,
``_parent_steering_dirs``, ``_provider_label_of``, ``_sessions``, ``_sharing_plan``,
``_shutting_down``, ``_write_state_off_loop``, ``hook_store``, ``spawn_dashboard_state``.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from types import ModuleType
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk.mcp_problems import unattended_mcp_wait, wait_for_declared_mcp
from kiro_crew.chat_sandbox_floor import (
    ChatBelowSandboxFloor,
    inherit_floor,
    refuse_below_floor,
    restore_saved_floor,
)
from kiro_crew.dashboard import crash_marks
from kiro_crew.tool_permission import Evidence, Hit, ParentPolicyAuto

from .pid_record import pid_incarnation

if TYPE_CHECKING:
    from kiro_crew.agent_sdk.capabilities import SubagentRun

    from ..subagent import SubagentInfo
    from .run import RunEventCoordinator


def _facade() -> ModuleType:
    """``kiro_crew.subagent``, read from ``sys.modules`` when called: the patch target."""
    return sys.modules["kiro_crew.subagent"]


def _founding_session(conversation_key: str) -> str:
    """The parent session of the run that started *conversation_key*'s conversation.

    A continuation of a continuation names that run's own id, so each record's
    ``conversation_key`` is followed back to the run that started it."""
    run_id, seen = conversation_key.removeprefix("subagent:"), set[str]()
    while run_id not in seen:
        seen.add(run_id)
        state = _facade().read_state(run_id) or {}
        earlier = str(state.get("conversation_key") or "").removeprefix("subagent:")
        if not earlier or earlier == run_id:
            return str(state.get("parent_session") or "")
        run_id = earlier
    return ""


def _run_on(manager: Any, key: str) -> SubagentInfo | None:
    """The run on sub-agent *key*. Every run on the key is a candidate (a continuation
    runs on the original's key): a live one first, then the newest."""
    runs = [
        run
        for run in list(manager._agents.values())
        if (run.conversation_key or f"subagent:{run.id}") == key
    ]
    return max(runs, key=lambda run: (not run.done, run.started)) if runs else None


def _parent_provider(manager: Any, parent_key: str) -> Any:
    """The live provider of the session at *parent_key*, or ``None``.

    A sub-agent parent on a shared runtime keeps its session on its run
    (``_shared_provider``), outside the session registry; any other parent is
    in the registry.
    """
    if not parent_key:
        return None
    run = _run_on(manager, parent_key) if parent_key.startswith("subagent:") else None
    if run is not None and not run.done and run._session_sharing and run._shared_provider:
        return run._shared_provider
    return manager._sessions.get_provider(parent_key)


def _approval_lineage(
    self: RunEventCoordinator, parent_key: str, revocation: int
) -> tuple[tuple[str, int], ...] | None:
    """The ``(session key, revocation stamp)`` pairs a stored ``"auto"`` on *parent_key*
    rests on, root first: the parent's own, after the ones its run recorded when the
    parent is itself a sub-agent (a root's revocation never touches the ``"auto"`` that
    child's session was created with). ``None`` when the run on that sub-agent key holds
    no ``"auto"`` itself, so the stored value is not its trust; with no run left to read,
    the parent key alone."""
    own = (parent_key, revocation)
    run = _run_on(self._manager, parent_key) if parent_key.startswith("subagent:") else None
    if run is None:
        return (own,)
    inherited = run._approval_lineage
    return None if inherited is None else (*inherited, own)


def yolo_session_of(lineage: tuple[tuple[str, int], ...] | None, fallback: str) -> str:
    """The session whose own YOLO keeps a stored ``"auto"`` resting on *lineage* alive
    while the policy denies ``trust``: the lineage's root, the chat the chain of runs
    hangs off. A chat's YOLO reaches every run under it, so a sub-agent of a sub-agent
    answers to that chat, not to its immediate parent (which holds no grant). ``""``
    when the root is itself a sub-agent: no chat to read, so no per-chat YOLO keeps it.
    *fallback* with no lineage (a grant of the spawn's or the operator's own)."""
    if not lineage:
        return fallback
    root = lineage[0][0]
    return "" if root.startswith("subagent:") else root


def parent_trust_revoked(
    sessions: Any, lineage: tuple[tuple[str, int], ...] | None
) -> Callable[[], bool] | None:
    """For ``ParentPolicyAuto``: true while a key of *lineage* has a revocation outstanding
    that it did not have when the run started, or refuses its stored ``"auto"`` now
    (``chat_yolo.refuses_auto``): a continued run rests on every chat of its lineage, not
    only the root. An ``"auto"`` write clears a revocation; an eviction is none."""
    if not lineage:
        return None
    from kiro_crew.dashboard import chat_yolo

    def _revoked() -> bool:
        return any(
            sessions.approval_revocation(key) not in (0, seen) or chat_yolo.refuses_auto(key)
            for key, seen in lineage
        )

    return _revoked


def approval_policy_of(manager: Any, key: str) -> str:
    """The approval policy *key* passes to its spawns and their tool calls: the stored
    one, else, for a live sub-agent on its parent's shared runtime (no session in the
    store), ``"auto"`` while that run's lineage starts at a session that is not a
    sub-agent and is not revoked since. A grant of a sub-agent's own is not passed on.
    A sub-agent's stored ``"auto"`` is refused while any chat of its lineage refuses
    its own, and kept by the root's per-chat YOLO (:func:`yolo_session_of`)."""
    if not key.startswith("subagent:"):
        return manager._sessions.get_approval_policy(key)
    run = _run_on(manager, key)
    lineage = getattr(run, "_approval_lineage", None)
    yolo_session = yolo_session_of(lineage, "")
    from kiro_crew.dashboard import chat_yolo

    # Each chat's refusal vetoes the shared-runtime fallback below too, which reads
    # no stored policy and so never reaches the getter's own veto.
    if any(chat_yolo.refuses_auto(chat) for chat, _ in lineage or ()):
        return ""
    # The keyword only when there is a root chat to name: a store without it
    # answers the plain read.
    policy = (
        manager._sessions.get_approval_policy(key, yolo_session=yolo_session)
        if yolo_session
        else manager._sessions.get_approval_policy(key)
    )
    if policy == "auto" and yolo_session:
        # A stored "auto" inherited from a root chat must not outlive that chat's
        # re-derive: the root's write away from "auto" stamps a revocation.
        stamped = parent_trust_revoked(manager._sessions, getattr(run, "_approval_lineage", None))
        if stamped is not None and stamped():
            return ""
    if policy:
        return policy
    if run is None or run.done or run._session_sharing is not True:
        return ""
    lineage = run._approval_lineage
    if not lineage or lineage[0][0].startswith("subagent:"):
        return ""
    revoked = parent_trust_revoked(manager._sessions, lineage)
    return "auto" if revoked is not None and not revoked() else ""


def is_jobs_own(manager: Any, parent_key: str, root: str, follows: bool | None) -> bool:
    """Whether what *parent_key* asks is the own work of the scheduled job behind the session
    *root*: its turn asks (*follows*), or a run such a turn started, whoever steered it since."""
    if not root.startswith("cron:"):
        return False
    run = _run_on(manager, parent_key) if parent_key.startswith("subagent:") else None
    return follows is True or getattr(run, "_jobs_own", False) is True


def mark_jobs_own(manager: Any, info: SubagentInfo) -> None:
    """Note on the admitted run *info* whether it is a scheduled job's own work."""
    parent = info.parent_session_key or ""
    root = info.root_session_key or parent
    info._jobs_own = is_jobs_own(manager, parent, root, info._deny_follows_chat_mode)


async def holds_at_start(
    manager: Any, parent: str, agent: str, params: dict[str, Any]
) -> tuple[str, ...]:
    """What holds the queued spawn *params* for a person as it starts
    (``subagent_backend_guards.spawn_holds``), read off the loop. The scheduled job behind it
    is read from the store too: it can have left Trust while the row waited."""
    from kiro_crew.dashboard import answering_mode
    from kiro_crew.subagent_backend_guards import spawn_holds

    root = str(params.get("_root_session_key") or "") or parent
    await answering_mode.refresh_job(root, getattr(manager, "spawn_dashboard_state", None))
    return await asyncio.to_thread(spawn_holds, manager, parent, agent, params)


def job_withdrew(manager: Any, parent_key: str, root: str, follows: bool | None) -> bool:
    """Whether the scheduled job behind *root* is off Trust now, for its own work
    (:func:`is_jobs_own`): an ``"auto"`` stored or forwarded while it was on then counts no
    more. The caller has read the job from the store (``answering_mode.refresh_job``)."""
    from kiro_crew.cron_service import run_mode

    return is_jobs_own(manager, parent_key, root, follows) and not run_mode.trusts(root)


def parent_auto_starts_spawn(
    manager: Any, parent_key: str, root_key: str = "", follows: bool | None = False
) -> bool:
    """Whether *parent_key*'s ``"auto"`` starts a spawn with no prompt.

    Its policy is ``"auto"`` (:func:`approval_policy_of`), and not an ``"auto"`` that
    rests on the chat's own YOLO alone for a spawn a turn that does not follow the
    chat's mode asked for (*follows* is ``SubagentInfo._deny_follows_chat_mode``;
    ``child_deny_override.spawn_not_reached_by_chat_yolo``).
    """
    if not parent_key or approval_policy_of(manager, parent_key) != "auto":
        return False
    from kiro_crew.dashboard.child_deny_override import spawn_not_reached_by_chat_yolo

    return not spawn_not_reached_by_chat_yolo(root_key or parent_key, follows=follows is True)


def mode_answers_with_no_chat(state: Any, info: SubagentInfo) -> bool:
    """Whether a mode answers now for run *info* and no chat is behind it: the Trust of the
    scheduled job its spawn tree started from, the one its Bot lends it included, or the
    gateway's YOLO. Read on each request, so a lowered job or Bot stops it. A chat's own
    mode is its stored policy's and its approver's to answer."""
    from kiro_crew.dashboard import answering_mode

    followed = answering_mode.followed_session(info, state)
    return answering_mode.of_run(state, info, followed).with_no_chat


def job_mode_starts(manager: Any, info: SubagentInfo) -> bool:
    """Whether the spawn *info* starts with no prompt on the mode of the scheduled job behind
    it (:func:`mode_answers_with_no_chat`), which its parent's stored policy does not carry
    when the job's Bot lends it."""
    from kiro_crew.dashboard.deny_override import SPAWN_DASHBOARD_STATE

    state = SPAWN_DASHBOARD_STATE.get() or getattr(manager, "spawn_dashboard_state", None)
    return bool(info.parent_session_key) and mode_answers_with_no_chat(state, info)


class ParentMode(ParentPolicyAuto):
    """The mode of the parent a run follows: its stored ``"auto"``, else what *answers* says
    of the scheduled job behind it now (:func:`mode_answers_with_no_chat`)."""

    def __init__(self, parent_policy: str, answers: Callable[[], bool], **held: Any) -> None:
        super().__init__(parent_policy, **held)
        self._answers = answers

    async def offer(self, ask: Any) -> Hit | None:
        hit = await super().offer(ask)
        if hit is not None or not self._answers():
            return hit
        return Hit("parent_policy_auto", Evidence.NONE)


async def restore_memory_mode(info: SubagentInfo) -> None:
    """Restore a continuation's protected memory mode, off the loop, on *info*.

    The mode becomes the tighter of the original conversation's and this run's. A
    conversation identity that is not a sub-agent's, or a mode that cannot be read, fails
    the run with ``memory_unavailable``.
    """
    from kiro_crew.subagent_persistence import tighten_run_memory_mode
    from kiro_crew.workflows.registry import _await_owned

    if not info.conversation_key.startswith("subagent:"):
        raise ValueError("memory_unavailable: unrecognized conversation identity")
    original_id = info.conversation_key.removeprefix("subagent:")
    requested_mode = info.memory_mode

    def restore_mode():
        mode = tighten_run_memory_mode(original_id, requested_mode)
        return tighten_run_memory_mode(info.id, mode)

    owned = asyncio.create_task(asyncio.to_thread(restore_mode))
    info._state_drain_active = True
    try:
        info.memory_mode = await _await_owned(owned)
        info._memory_mode_ready = True
    except (OSError, ValueError):
        raise ValueError("memory_unavailable: conversation memory mode is unavailable") from None
    finally:
        info._state_drain_active = False


async def _chain_chat_asks(state: Any, root: str) -> bool:
    """Whether *root*, the session a chain of sub-agents started from, is a person's open
    chat whose own mode asks (``slot_approval_seed.open_chat_policy``)."""
    from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key
    from kiro_crew.dashboard.deny_override import live_dashboard_state, slot_takes_chat_mode
    from kiro_crew.dashboard.slot_approval_seed import open_chat_policy

    if await open_chat_policy(state, root) != "":
        return False
    slot = live_dashboard_state(state)._slots.get(dashboard_slot_key(root))
    return slot is not None and slot_takes_chat_mode(slot)


async def resolve_parent_policy(self: RunEventCoordinator, info: SubagentInfo) -> tuple[str, str]:
    """The approval policy the child's tool calls inherit, and the session its prompts are
    asked under: the parent session's policy, else ``auto`` from the spawn's own
    ``approval_mode``, yolo, the global config (only with no live parent, and not where the
    parent, or the chat a chain of runs started from, is open and asks by its own mode:
    :func:`_chain_chat_asks`) or
    ``auto_approve_subagent_tools``, each fallback audited. A continuation from another
    session keeps the parent's ``auto`` only when the session that started the
    conversation has it too. Otherwise its prompts are asked under that founder when the
    parent has ``auto``, and under no session when it does not, since a parent's Trust
    can live on its tab without reaching this policy. Records on *info* the lineage the
    grant's per-request re-check reads (``()`` for a fallback or a grant of the spawn's or
    the operator's own, ``None`` with no ``"auto"``), and the parent's own where such a
    grant stands beside it (``_parent_auto_lineage``); a stored ``"auto"`` without one is
    not inherited."""
    _sa = _facade()
    sessions = self._manager._sessions
    ask_key = info.parent_session_key
    # The stamp before the policy: the store writes them the other way round.
    revocation = sessions.approval_revocation(ask_key)
    parent_policy = approval_policy_of(self._manager, ask_key)
    founder_lineage: tuple[tuple[str, int], ...] | None = ()
    if info.conversation_key:
        founder = await asyncio.to_thread(_founding_session, info.conversation_key)
        if founder != ask_key:
            founder_revocation = sessions.approval_revocation(founder)
            founder_lineage = (
                _approval_lineage(self, founder, founder_revocation)
                if sessions.get_approval_policy(founder) == "auto"
                else None
            )
            if founder_lineage is None:
                if parent_policy == "auto":
                    parent_policy, ask_key = "", founder
                else:
                    ask_key = ""
    lineage: tuple[tuple[str, int], ...] | None = ()
    if parent_policy == "auto" and info.parent_session_key:
        lineage = _approval_lineage(self, info.parent_session_key, revocation)
        if lineage is None:
            parent_policy = ""
        else:
            lineage = (*(founder_lineage or ()), *lineage)
    # The parent's or founder's stored "auto" (the room's Trust) and YOLO are the
    # owner's grants: a run a non-owner's channel turn reached keeps neither
    # (``messaging.owner_grants``).
    withheld = getattr(info, "_owner_grants_withheld", False) is True
    if withheld and parent_policy == "auto":
        parent_policy, lineage = "", None
    info._parent_auto_lineage = (lineage or ()) if parent_policy == "auto" else ()
    rests_on_owner = parent_policy == "auto"
    # Explicit approval_mode from spawn caller (e.g. Mochi bg agent)
    # A spawn's own or the config's ``auto`` is a session Trust: a policy that denies
    # ``trust`` refuses both, and the child asks instead.
    from kiro_crew.approval_mode_policy import session_mode_permitted

    trust_ok = session_mode_permitted("trust")
    if not parent_policy and info.approval_mode == "auto" and trust_ok:
        parent_policy = "auto"
        _sa.sel().log_api_access(
            caller=info.parent_session_key or f"subagent:{info.id}",
            operation="subagent.approval_mode_auto_policy",
            outcome="ok",
            source="subagent",
            resources=f"subagent_id={info.id}",
        )
    if not parent_policy and not withheld and self._manager._is_yolo and self._manager._is_yolo():
        parent_policy, rests_on_owner = "auto", True
        _sa.sel().log_api_access(
            caller=info.parent_session_key,
            operation="subagent.yolo_policy_fallback",
            outcome="ok",
            source="subagent",
            resources=f"subagent_id={info.id}",
        )
    if not parent_policy and self._manager._global_approval_mode == "auto" and trust_ok:
        # Apply global config as fallback only when parent is absent or
        # confirmed garbage-collected (absent from the session store).
        # If parent session still exists but returned no policy, deny by
        # default — the session is alive and intentionally non-auto. So is an open
        # chat that has no session yet (after a restart, or before its first turn) and
        # whose own mode asks. A sub-agent on a shared runtime has no session of its own,
        # so its sub-agents go by the chat the chain started from.
        denied = ""
        if not info.parent_session_key:
            _parent_gone = True  # no_parent
        elif self._manager._sessions.has_session(info.parent_session_key) is False:
            from kiro_crew.dashboard.deny_override import SPAWN_DASHBOARD_STATE
            from kiro_crew.dashboard.slot_approval_seed import open_chat_policy

            state = SPAWN_DASHBOARD_STATE.get() or getattr(
                self._manager, "spawn_dashboard_state", None
            )
            chat = await open_chat_policy(state, info.parent_session_key)
            if info.parent_session_key.startswith("subagent:"):
                # Asked under the chat, as its direct sub-agent is: the card shows there,
                # and a Trust that expires is read again for each call.
                if await _chain_chat_asks(state, info.root_session_key):
                    chat, ask_key = "", info.root_session_key
            elif chat == "auto" and founder_lineage is None:
                # As under a live session: the founder's own mode has to allow it too.
                chat = await open_chat_policy(state, founder)
                ask_key = founder if chat == "" else ask_key
            if chat == "":
                denied = "parent_chat_open"
            _parent_gone = not denied  # parent_gc
        else:
            _parent_gone = False  # parent alive or store error → deny
            denied = "parent_alive_or_store_error"
        if denied:
            _sa.sel().log_api_access(
                caller=f"subagent:{info.id}",
                operation="subagent.config_policy_fallback",
                outcome="denied",
                source="subagent",
                resources=f"subagent_id={info.id},reason={denied}",
            )
        if _parent_gone:
            parent_policy = "auto"
            _reason = "parent_gc" if info.parent_session_key else "no_parent"
            _sa.sel().log_api_access(
                caller=f"subagent:{info.id}",
                operation="subagent.config_policy_fallback",
                outcome="ok",
                source="subagent",
                resources=f"subagent_id={info.id},reason={_reason}",
            )
    # auto_approve_subagent_tools auto-approves tool calls inside
    # subagents (separate from the spawn gate, deny-by-default).
    hooks = self._manager._ctx_builder.hooks if self._manager._ctx_builder else None
    tools_auto = bool(hooks and hooks.auto_approve_subagent_tools is True)
    if not parent_policy and tools_auto:
        parent_policy = "auto"
        _sa.sel().log_api_access(
            caller=info.parent_session_key or f"subagent:{info.id}",
            operation="subagent.auto_approve_subagent_tools_policy",
            outcome="ok",
            source="subagent",
            resources=f"subagent_id={info.id}",
        )
    # The spawn's own mode or the operator's setting would grant it without the parent.
    # A channel's spawn keeps its own "auto" only on the room's Trust; the operator's
    # ``auto_approve_subagent_tools`` is not the owner's grant.
    if info.approval_mode == "auto" or tools_auto:
        lineage, rests_on_owner = (), not tools_auto
    info._approval_lineage = (lineage or ()) if parent_policy == "auto" else None
    info._auto_rests_on_owner_grant = rests_on_owner and parent_policy == "auto"
    return parent_policy, ask_key


async def refuse_unheld_mcp_selection(execution: Any, backend: str | None) -> None:
    """Stop the run when its session's narrowed MCP selection does not hold here.

    Raises ``RuntimeError`` with ``worker_mcp_selection.run_refusal``'s text. A narrowed
    selection is the runtime fabric's: with it off nothing is read, as on main.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return
    from kiro_crew.worker_mcp_selection import run_refusal  # noqa: PLC0415 -- on only

    if refused := await run_refusal(execution, backend):
        raise RuntimeError(refused)


def takes_focused_prefix(info: SubagentInfo) -> bool:
    """Whether the run's task goes out under ``_SYSTEM_PREFIX``: a focused sub-agent.

    Every run but one whose spawn named a registered agent: an unnamed ``spawn_run``,
    a ``spawn_sub_agents`` child, a Bot's own worker, and a member dispatch whose name
    ``is_registered_agent_name`` rejects. It reads ``info.agent``, the name the spawn
    asked for, never the agent the run resolved to, so only an explicitly requested
    agent skips the prefix (defense-in-depth). A workflow's ``ctx.agent()`` step never
    comes here: it runs on ``workflows/agent_exec.py``.
    """
    return not (info.agent and _facade().is_registered_agent_name(info.agent))


def subagent_run_kind(info: SubagentInfo) -> SubagentRun:
    """The kind of run its session is started for (``agent_sdk.capabilities.SubagentRun``)."""
    return "focused" if takes_focused_prefix(info) else "named"


def task_message(info: SubagentInfo, raw_task: str) -> str:
    """The run's task as its model reads it, before any notice goes ahead of it.

    A focused sub-agent's goes out under ``_SYSTEM_PREFIX`` (``takes_focused_prefix``). A
    run that continues an earlier run's conversation opens with ``_NEXT_TASK_NOTE``, a named
    agent's too.
    """
    facade = _facade()
    message = facade._SYSTEM_PREFIX + raw_task if takes_focused_prefix(info) else raw_task
    return facade._NEXT_TASK_NOTE + message if info.conversation_key else message


async def start_kwargs(
    self: RunEventCoordinator, info: SubagentInfo, kind: str, execution: Any
) -> tuple[dict[str, Any], Any]:
    """The factory kwargs of the run's session start, and the sharing plan they follow.

    Returns ``(extra_kwargs, plan)``. A required run's ``required_pick`` is not set here:
    the turn body adds it, before it acquires the session.
    """
    extra_kwargs: dict[str, Any] = {
        "crew_agent": execution.selection_name if kind == "member" else "",
    }
    # The owning app the spawn was vetted for (the turn body's ``_vet_spawn_governance``)
    # is the child session's app too: its provider's ``owning_app`` is what
    # the child's own governance reads, its git proxy's egress checks among
    # them, so an app-owned chat's subagent keeps the app's profile. Passed as
    # ``owning_app``, not ``app_name``: the child keeps the model the spawn
    # path resolves and reports (``_spawn_effective_model``), not the app's pin.
    if info.app:
        extra_kwargs["owning_app"] = info.app
    # An explicit per-spawn model wins; otherwise fall back to the
    # configured sub-agent role model (agent.role_models['subagent']). When
    # that role is unpinned the helper returns "" so we omit the kwarg and
    # defer to the provider's configured default.
    #
    # The one sharing decision (``_sharing_plan``), which admission also read
    # to price this start: template execution, not ``keep``, the eligibility
    # predicate, no reasoning-effort pin the run's own process would apply, and
    # a model only where the parent's runtime takes one per session.
    #
    # An UNPINNED start may take a model from ``model.route``'s derived tiers
    # (``decisions.model_route_derive``, off by default). Decided before the
    # sharing plan, which reads the routed model as a pin.
    _sa = _facade()
    await _sa._route_unpinned_start(info, kind, self._manager._sessions)
    from kiro_crew.config import load_memo
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = await asyncio.to_thread(
        load_memo.memoized, "context.config", KiroCrewConfig.load, lambda c: c
    )
    # A crewmate worker can start on a different backend from the gateway even
    # when the call named none. Resolve the admitted execution's backend off the
    # loop before a kind model is scoped or allowed to displace a role pin.
    from kiro_crew.mate_worker import subagent_start_backend

    try:
        start_backend = await asyncio.to_thread(
            subagent_start_backend, cfg, info.execution_context, info.backend
        )
    except Exception:
        start_backend = None
    child_aws_profile = await self._resolve_child_aws_profile(info)
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on() and not info.keep:  # a kept or continued run never shares
        from kiro_crew.fabric_session_verdict import child_facts

        sessions = self._manager._sessions
        info._engine_native_facts = await child_facts(
            sessions,
            info.parent_session_key or "",
            info.conversation_key or f"subagent:{info.id}",
            agent=start_agent(info),
            work_dir=info.cwd or str(getattr(sessions, "_pool_cwd", "") or ""),
        )
    plan = self._manager._sharing_plan(
        info, cfg=cfg, child_aws_profile=child_aws_profile, start_backend=start_backend
    )
    # The drop verdict reads agent files, so off the loop, and only when the
    # effort is what keeps the run off the shared arm.
    if plan.reason == _sa._EFFORT_PIN_REASON and await asyncio.to_thread(
        _sa._dedicated_start_drops_effort, info, plan, start_backend
    ):
        plan = self._manager._sharing_plan(
            info,
            cfg=cfg,
            child_aws_profile=child_aws_profile,
            start_backend=start_backend,
            effort_dropped=True,
        )
    eff_model = plan.eff_model
    # Record the EFFECTIVE pin (per-spawn, else the role pin for the kind of work
    # the spawn names, else the role_models['subagent'] pin) as the requested side
    # of the downgrade comparison — keying off the bare per-spawn ``model`` would
    # miss a config-pinned run served a different model.
    # For completely unpinned spawns (no per-spawn pin, no role pin) ``eff_model``
    # is ``""``; fall back to the literal ``"auto"`` sentinel so the frontend
    # can show a neutral chip instead of nothing at all.
    info.requested_model = eff_model or "auto"
    if eff_model:
        extra_kwargs["model"] = eff_model
    # Sub-agent reasoning effort (per-call override -> the kind's role effort ->
    # role_efforts['subagent'] -> chat default). Passed as an override so it wins
    # over the factory's agent-derived default; "" leaves it to that default.
    eff_effort = plan.eff_effort
    if eff_effort:
        extra_kwargs["reasoning_effort_override"] = eff_effort
    # The per-spawn backend (spawn_run ``backend``). ``is not None``: ``""``
    # is a Kiro request and must reach the factory under a non-Kiro default.
    if info.backend is not None:
        extra_kwargs["backend_override"] = info.backend
    if info.bare:
        extra_kwargs["bare"] = True
    if info.allowed_tools:
        extra_kwargs["allowed_tools"] = info.allowed_tools
    if info.cwd:
        extra_kwargs["cwd"] = info.cwd
    # A run that withholds memory keeps the harness's own memory out too.
    if not info.include_memory:
        extra_kwargs["include_memory"] = False
    # The claude session leaves out the built-ins this kind of run has no use for
    # (``_claude_session_meta``).
    extra_kwargs["subagent_run"] = subagent_run_kind(info)
    # A dedicated process joins its parent's session tree: the parent's
    # ``$KIROCREW_SCRATCH`` is mounted beside the child's own scratch and is
    # what the child's ``$KIROCREW_SCRATCH`` names, so a brief the parent
    # staged there is readable (agent_scratch). Inert on the shared-runtime
    # arm, where the child already runs in the parent's process; None when
    # the parent has no live provider or spawned without scratch. Also the
    # signal that skips the warm pool, whose mounts were fixed at pre-spawn.
    if info.parent_session_key:
        from kiro_crew.session_allocation_parts.companions import parent_scratch

        shared_scratch = await parent_scratch(self._manager._sessions, info.parent_session_key)
        if shared_scratch is not None:
            extra_kwargs["shared_scratch"] = shared_scratch
        extra_kwargs["scratch_parent"] = info.parent_session_key
    return extra_kwargs, plan


async def acquire_session(
    self: RunEventCoordinator,
    info: SubagentInfo,
    session_key: str,
    agent: str,
    *,
    parent_policy: str,
    extra_kwargs: dict[str, Any],
    use_session_sharing: bool,
) -> tuple[Any, bool, bool, bool, bool]:
    """Start the run's session on the parent's shared runtime or a dedicated process.

    Returns ``(client, is_new, resumed, is_cc, use_session_sharing)``; the last is False
    when the shared runtime was unavailable and the run fell back to a dedicated process.

    Every start path of a run passes here: the shared runtime, its replacement session,
    the fallback to a dedicated process and a dedicated process. A start that fails
    leaves the run the adaptive controller's id for the timed-out ``session/new`` it
    failed with (``_timed_out_start_sample``), or 0, so the controller counts that start
    and the run's failure as one timeout.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        from kiro_crew.session_scratch_fabric import follow_parent

        # On either kind of process the run works in its parent's scratch folder.
        follow_parent(session_key, info.parent_session_key)
    try:
        return await _start_session(
            self,
            info,
            session_key,
            agent,
            parent_policy=parent_policy,
            extra_kwargs=extra_kwargs,
            use_session_sharing=use_session_sharing,
        )
    except BaseException as exc:
        # BaseException: a run its deadline or a reap cancels while it waits for its
        # timed-out start's late answer failed with that start too.
        info._timed_out_start_sample = _timed_out_start_sample(exc)
        raise


def _timed_out_start_sample(exc: BaseException) -> int:
    """The ``start_sample`` of the ``AcpSessionStartTimeout`` on *exc*'s chain, or 0.

    The provider raises its own error from the timeout and the late-start wait raises
    while it handles one, so the timeout is often a cause of *exc*, not *exc* itself.
    """
    seen: set[int] = set()
    link: BaseException | None = exc
    while link is not None and id(link) not in seen:
        seen.add(id(link))
        sample = getattr(link, "start_sample", 0)
        if isinstance(sample, int) and sample > 0:
            return sample
        link = link.__cause__ or link.__context__
    return 0


def _is_start_request_timeout(exc: BaseException) -> bool:
    """Whether *exc* is a control-plane timeout a new start may clear, such as ``set_mode``'s.

    The dashboard chat's predicate (``_on_request_timeout``): a transient
    ``AcpRequestTimeout`` that is not a ``session/new`` or ``session/load`` stall
    (``session_start_failed``, the adaptive controller's congestion signal) and not
    a missed MCP-readiness deadline. ``AcpRuntimeOverloaded`` is not transient.
    """
    from kiro_crew.agent_sdk.drivers.acp_vocab import AcpRequestTimeout

    return (
        isinstance(exc, AcpRequestTimeout)
        and _facade().acp_error_is_transient(exc)
        and getattr(exc, "session_start_failed", False) is not True
        and getattr(exc, "mcp_readiness_timeout", False) is not True
    )


def _claim_with_one_retry(
    self: RunEventCoordinator, info: SubagentInfo, claim: Callable[[], Any]
) -> Callable[[], Any]:
    """*claim*, run once more when a control-plane timeout ended its process's start.

    A dedicated claim runs the whole ACP start: spawn, ``session/new`` and the
    agent's ``session/set_mode``. A timeout there means no prompt was sent. The
    failed claim dispatches a kill of its process before it raises, and the retry
    waits ``transient_retry_delay(1)`` before it starts the replacement. The
    caller passes the returned claim both as the first claim and as the re-claim
    ``reproject_claimed_session`` makes for a stale session, so the run gets one
    retry across both. A timeout after that retry ends the run with an error that
    says the start was retried.
    """
    retried = False

    async def claim_or_retry() -> Any:
        nonlocal retried
        try:
            return await claim()
        except Exception as exc:
            if not _is_start_request_timeout(exc):
                raise
            if retried:
                raise RuntimeError(
                    f"start_timeout: the session start timed out again after one retry: {exc}"
                ) from exc
            if (
                info.user_stopped
                or info.reaped
                or info._reap_started
                or info.done
                or self._manager._shutting_down
            ):
                raise
            first = exc
        retried = True
        _sa = _facade()
        delay = _sa.transient_retry_delay(1)
        _sa.logger.warning(
            "Subagent %s: its session start timed out before any prompt; "
            "starting it once more in %.1fs: %s",
            info.id,
            delay,
            first,
        )
        await self._manager._fire_event("subagent_retrying", info, {"attempt": 1, "max": 1})
        await asyncio.sleep(delay)
        return await claim_or_retry()

    return claim_or_retry


async def _start_session(
    self: RunEventCoordinator,
    info: SubagentInfo,
    session_key: str,
    agent: str,
    *,
    parent_policy: str,
    extra_kwargs: dict[str, Any],
    use_session_sharing: bool,
) -> tuple[Any, bool, bool, bool, bool]:
    """``acquire_session``'s start, shared or dedicated, with the same arguments and result."""
    _sa = _facade()
    root_key = getattr(info, "root_session_key", "") or ""
    for chat_key in (info.parent_session_key or "", root_key):
        await restore_saved_floor(chat_key)
    inherit_floor(info.parent_session_key or "", root_key)
    inherit_floor(session_key, info.parent_session_key)
    # Each arm judges the backend it is about to start on before the session is
    # asked for; ``run_turn`` judges the session that came back once more.
    from kiro_crew import subagent_backend_guards as guards

    if use_session_sharing:
        from kiro_crew.agent_sdk.drivers.acp_vocab import AcpRequestTimeout as _StartTimeout
        from kiro_crew.agent_sdk.drivers.acp_vocab import (
            AcpScopeAdmissionTimeout as _ScopeAdmissionTimeout,
        )

        host = guards.planned_host_backend(self, info)
        await guards.check_start(self, info, session_key, agent, host)
        # The parent's process this start is planned on; re-checked once the session is back.
        planned_own = self._manager._get_parent_runtime(info.parent_session_key)
        try:
            client = await self._manager._create_shared_session(info, session_key, agent)
        except _StartTimeout as exc:
            # CONGESTION is never a reason for a dedicated process (RFC
            # §4.4): a timed-out session/new may still create its session,
            # and a second runtime here would double the load that caused
            # the timeout. The StartCollector attached to the exception
            # owns the outstanding request; wait for its verdict and either
            # continue on the adopted session or end this attempt.
            client = await self._manager._await_late_start(info, session_key, exc)
            is_new = True
            _resumed = False
            is_cc = False
        except _ScopeAdmissionTimeout as exc:
            # The companion runtime's spawn waited past its bound for the user
            # systemd manager to admit its scope. That is congestion too: a
            # dedicated process would ask the same manager for one more scope. The
            # attempt ends the way ``_await_late_start`` ends an ``initialize``
            # timeout that has no collector. No L3 failure is counted: the runtime
            # never started, and an L4 escalation cannot make the manager faster.
            raise RuntimeError(f"start_timeout: {exc}") from exc
        except Exception as exc:
            # The shared runtime itself is unavailable (dead, spawn failed):
            # not congestion. The failure is counted on the ladder's L3
            # rung for the parent's runtime (two inside the cooldown
            # escalate to L4, one notice); the dedicated process stays the
            # per-run recovery because the shared runtime's rebuild belongs
            # to the session that owns it, not to a child run.
            from kiro_crew.recovery.ladder import L3_ACP_RUNTIME, default_ladder

            try:
                default_ladder().observe_failure(
                    L3_ACP_RUNTIME,
                    f"runtime:{info.parent_session_key or 'companion'}",
                    reason=f"shared runtime unavailable: {exc}"[:200],
                    task_id=info.id,
                )
            except Exception:
                _sa.logger.debug("ladder L3 observe_failure failed", exc_info=True)
            _sa.logger.warning(
                "Subagent %s: shared runtime unavailable (%s), using a dedicated process",
                info.id,
                exc,
            )
            info._session_sharing = False
            info._shared_slot_reserved = False
            info._shared_provider = None
            use_session_sharing = False
            # Admitted at the shared price; the process this launches was
            # never reserved. Top up (and re-check the floor) first.
            await self._manager._ensure_dedicated_start_priced(info)
            planned = await guards.planned_dedicated_backend(info)
            await guards.check_start(self, info, session_key, agent, planned)

            def _fallback_claim():
                return self._manager._sessions.get_or_create(
                    session_key,
                    agent=agent or None,
                    approval_policy=parent_policy,
                    on_gate_acquired=self._manager._gate_exit_reset(info),
                    on_gate_queued=self._manager._gate_wait_mark(info),
                    **extra_kwargs,
                )

            # Same claim-time re-check as the dedicated arm below.
            fallback_claim = _claim_with_one_retry(self, info, _fallback_claim)
            client, is_new, _resumed = await _sa.reproject_claimed_session(
                self._manager._sessions, session_key, agent, await fallback_claim(), fallback_claim
            )
            is_cc = self._manager._is_cc_provider(client)
        else:
            is_new = True
            _resumed = False
            is_cc = False
        if use_session_sharing:
            # The parent can be marked to restart on the current sign-in while this start
            # waits, and its next turn then replaces it: a session opened on the planned
            # process is ended and opened again while the parent is marked or moved off it.
            retiring = getattr(self._manager._sessions, "is_retiring", None)
            if planned_own is not None and getattr(client, "_runtime", None) is planned_own:
                if (
                    callable(retiring) and retiring(info.parent_session_key) is True
                ) or self._manager._get_parent_runtime(info.parent_session_key) is not planned_own:
                    await client.shutdown()
                    client = await self._manager._create_shared_session(info, session_key, agent)
            # A shared session's batch is built during its session/new; a
            # PreToolUse hook added meanwhile is not in it, and nothing else
            # re-checks a session this run owns outright. Replaced if stale.
            client = await _sa.replace_stale_shared_session(
                client,
                agent,
                lambda: self._manager._create_shared_session(info, session_key, agent),
            )
            # A shared plan carries an effort only when the run's own process would
            # drop it; the factory that logs such a drop never ran for this session.
            if extra_kwargs.get("reasoning_effort_override"):
                _sa.logger.warning(
                    "reasoning effort '%s' will not be applied (session %s) — the model "
                    "or harness the sub-agent resolves to takes no effort level, so it "
                    "runs on its parent's runtime",
                    extra_kwargs["reasoning_effort_override"],
                    session_key,
                )
    else:
        # The dedicated process's ``session/new`` runs under the same
        # ``SessionStartGate`` as a shared session's; hand it the same
        # gate clock callbacks (``_gate_wait_mark`` at entry,
        # ``_gate_exit_reset`` at exit), threaded through the provider
        # factory to ``AcpProvider``.
        #
        # A kept KAS session whose registered batch auto-approves what a
        # PreToolUse hook now covers is reset first, so the claim re-projects.
        await _sa.invalidate_stale_kas_session(self._manager._sessions, session_key, agent)
        # Admission may have priced this start shared and the decision
        # turned dedicated since (parent gone, sharing off, a role pin set
        # while it waited): reserve the process before launching it.
        await self._manager._ensure_dedicated_start_priced(info)
        # This arm owns its process: a flag an earlier shared attempt of the
        # run left (a cancel-recovery respawn) would hand this process's
        # teardown to the shared arm. The old attempt's teardown, which read
        # it, has finished before this one runs.
        info._session_sharing = False
        info._shared_slot_reserved = False
        info._shared_provider = None
        planned = await guards.planned_dedicated_backend(info)
        await guards.check_start(self, info, session_key, agent, planned)

        def _claim():
            return self._manager._sessions.get_or_create(
                session_key,
                agent=agent or None,
                approval_policy=parent_policy,
                on_gate_acquired=self._manager._gate_exit_reset(info),
                on_gate_queued=self._manager._gate_wait_mark(info),
                **extra_kwargs,
            )

        # Decided again under the lease: the pre-claim reset is declined for a
        # session another turn holds, and this claim may have waited for it.
        claim = _claim_with_one_retry(self, info, _claim)
        client, is_new, _resumed = await _sa.reproject_claimed_session(
            self._manager._sessions, session_key, agent, await claim(), claim
        )
        is_cc = self._manager._is_cc_provider(client)
    if is_new:
        # A spawn prompts the moment its session opens, and nobody reconnects a
        # slow server mid-run: hold the first prompt (bounded) for the agent
        # spec's servers, as every other unattended run does. Not for one the
        # parent's session on this host has given up on (failed, or hung): a
        # dead server would cost every spawn the whole bound.
        parent = _parent_provider(self._manager, info.parent_session_key)
        # Longer on a shared process, whose one engine starts every co-tenant's servers.
        bound = unattended_mcp_wait(shared_runtime=use_session_sharing)
        await wait_for_declared_mcp(client, bound, seen_by=parent)
    if use_session_sharing:
        try:
            for floored in (session_key, info.parent_session_key):
                refuse_below_floor(getattr(client, "_runtime", None), floored)
        except ChatBelowSandboxFloor:
            await client.shutdown()
            raise
    return client, is_new, _resumed, is_cc, use_session_sharing


def capture_cleanup_identity(
    self: RunEventCoordinator, info: SubagentInfo, session_key: str, client: Any, *, is_cc: bool
) -> None:
    """Record the acquired session's cleanup identity on ``info`` and publish it live."""
    _sa = _facade()
    # Capture cleanup identity immediately after successful session
    # acquisition. Every later step can fail and tombstone the run, so
    # delaying this until the state write leaves provider files unidentified.
    try:
        from kiro_crew.agent_sdk.codex_transcripts import (
            is_codex_provider_label,
            recorded_codex_home,
        )

        cleanup_session_id = str(client.session_id or "") if hasattr(client, "session_id") else ""
        cleanup_provider = self._manager._provider_label_of(client)
        # The prune and spawn_release have no session, so a Codex run records its store now.
        cleanup_codex_home = (
            recorded_codex_home(client) if is_codex_provider_label(cleanup_provider) else ""
        )
        # Continuations use this record to recover their project on every
        # backend, even when continuing a follow-up after gateway restart.
        provider_cwd = getattr(client, "cwd", "")
        cleanup_cwd = provider_cwd if isinstance(provider_cwd, str) and provider_cwd else info.cwd
        if not cleanup_cwd and is_cc:
            inner = getattr(client, "client", None)
            work_dir = getattr(inner, "_work_dir", None)
            if work_dir:
                cleanup_cwd = str(work_dir)
        setattr(info, "_session_id", cleanup_session_id)
        setattr(info, "_session_provider", cleanup_provider)
        setattr(info, "_session_cwd", cleanup_cwd)
        setattr(info, "_session_codex_home", cleanup_codex_home)
        self._publish_identity(
            info.id,
            session_id=cleanup_session_id,
            provider=cleanup_provider,
            cwd=cleanup_cwd,
            keep=info.keep,
            conversation_key=session_key if info.keep else "",
            codex_home=cleanup_codex_home,
        )
    except Exception:
        _sa.logger.debug("Failed to capture live cleanup identity for %s", info.id, exc_info=True)


def start_agent(info: SubagentInfo) -> str:
    """The agent the run's session starts: the one it asks for, else its template."""
    from kiro_crew.requested_start_agent import requested_start_agent

    execution = info.execution_context
    template = execution.template_id if execution is not None else None
    return requested_start_agent(info.agent, None, template) or ""


async def session_started(
    self: RunEventCoordinator,
    info: SubagentInfo,
    session_key: str,
    agent: str,
    client: Any,
    *,
    is_cc: bool,
) -> None:
    """Record the acquired session's cleanup identity, then judge the session that came back.

    The identity goes first, so the teardown of a start the judgement refuses
    (``subagent_backend_guards.check_started``) closes that session.
    """
    from kiro_crew import subagent_backend_guards as guards

    capture_cleanup_identity(self, info, session_key, client, is_cc=is_cc)
    await guards.check_started(self, info, session_key, agent, client)


def refuse_withheld_pin(info: SubagentInfo, client: Any) -> None:
    """Fail CLOSED on a spawn whose own model pin the session withheld: the backend
    default would answer in its place, and the parent would read that answer as the
    named model's."""
    _sa = _facade()
    refused_pin = _sa._refused_spawn_pin(info, client)
    if refused_pin:
        info.error_code = "model_unavailable"
        raise RuntimeError(
            f"model_unavailable: model {_sa._redact(refused_pin)!r} was not applied when "
            "the session started, so the run stopped before its prompt instead of running "
            "on the backend default. Spawn again on the backend that serves this model or "
            "without model."
        )


async def prepare_child_context(
    self: RunEventCoordinator,
    info: SubagentInfo,
    session_key: str,
    execution: Any,
    *,
    own_worker: bool,
) -> str | None:
    """Prepare the child's memory store, record crew activity and read the parent's folder
    steering into ``info.steering_dirs``; return the project the prompt is scoped to."""
    _sa = _facade()
    # The child's own memory silo. Without it every subagent reads the
    # operator's global store however the parent crew is bound, which makes
    # a crew's isolation end at the moment it delegates.
    #
    # Prepare before the offloaded build because vector initialization is
    # blocking file IO. A private store that cannot be prepared refuses the
    # turn; it cannot continue with Global memory.
    from kiro_crew.context import prepare_store_vectors
    from kiro_crew.memory_startup import MemoryStartupUnavailable

    if info.memory_mode != "temporary":
        try:
            await prepare_store_vectors(
                self._manager._ctx_builder, info.memory_store, session_key=session_key
            )
        except MemoryStartupUnavailable:
            # Not an optional-recall miss: the gateway's memory fence is
            # closed (still preparing, stopped, or this store's restore
            # failed). A chat turn is refused at admission in that state;
            # a run admitted here would execute with its memory silently
            # absent, so it fails with the fence's own reason instead.
            raise
        except (OSError, ValueError, RuntimeError):
            # Learned recall is optional for prompt construction. Explicit
            # memory tools still report the unavailable captured store.
            _sa.logger.debug("Subagent learned memory is unavailable", exc_info=True)
    from kiro_crew.session_work_dir import is_subagent_work_dir

    # A continuation of a run spawned without a cwd restores that run's
    # per-run scratch directory as info.cwd; it is still not a project.
    _is_scratch = bool(info.cwd) and await asyncio.to_thread(is_subagent_work_dir, info.cwd)
    _project: str | None = None if _is_scratch else (info.cwd or None)
    if info.crew:
        from kiro_crew.members import record_activity

        activity_member = execution.selection_name
        if own_worker:
            # A worker record names the worker template, not the crewmate; the
            # crewmate is the one its member id names (the alias it has now).
            from kiro_crew.config.loader import KiroCrewConfig as _Config
            from kiro_crew.execution_context import member_config_for_id

            _cfg = await asyncio.to_thread(_Config.load)
            try:
                activity_member, _ = member_config_for_id(_cfg, execution.member_id or "")
            except ValueError:
                activity_member = info.crew

        # A respawn of this run re-enters with the same key; the dedupe keeps one entry.
        await asyncio.to_thread(
            record_activity,
            activity_member,
            session_key,
            execution.memory_mode,
            project=_project or "",
            via="spawn",
            dedupe_session=True,
        )
    # The parent's folder steering, so a child spawned from a chat filed in a
    # folder follows the same guides its parent does. build_message gates the
    # section on the project group, so a run that withheld it skips the read.
    info.steering_dirs = ()
    steering_resolver = self._manager._parent_steering_dirs
    if steering_resolver is not None and info.include_project and info.parent_session_key:
        try:
            info.steering_dirs = tuple(await steering_resolver(info.parent_session_key))
        except Exception:  # noqa: BLE001 - steering is optional; it must never fail the run
            _sa.logger.warning(
                "Folder steering unavailable for subagent %s", info.id, exc_info=True
            )
    return _project


async def persist_spawn_records(
    self: RunEventCoordinator, info: SubagentInfo, session_key: str, agent: str, client: Any
) -> None:
    """Persist the run's model provenance, cleanup identity, PID and session record, and
    fire ``subagent_spawn``, in the order a gateway restart needs them on disk."""
    _sa = _facade()
    # Reports inherited agent (not just info.agent) so telemetry shows
    # the actual agent used for this subagent session.
    #
    # Read back the model the live session actually resolved to serve, so
    # the panel shows what ran rather than only what was requested.
    # Best-effort at spawn: the ACP session/new response already
    # carries the served id (readable now, even on the backend default),
    # while the raw CC path only knows it after the first turn — so this is
    # refreshed authoritatively at completion in ``run_turn``. Only overwrite a prior
    # non-empty value with another non-empty one, so a spawn-time read that
    # succeeded is never clobbered back to "" by a transient later miss.
    _spawn_model = _sa._resolved_model_of(client)
    if _spawn_model:
        info.resolved_model = _spawn_model
    # Persist provenance to disk BEFORE the spawn event so a gateway restart
    # in the window between the event and the later session_id state write
    # cannot lose it — orphan recovery reads these from disk. Off-loop and
    # drained on cancellation via _write_state_off_loop (see
    # that helper for why a detached worker is the hazard). Best-effort with
    # ONE bounded retry: this write is the SINGLE owner of these two fields
    # on the spawn path — the later session_id write does not
    # double as a fallback, so a transient failure gets its second chance
    # HERE rather than from a second writer downstream. update_state reports
    # a silently-skipped merge (unreadable state) as False, which counts as a
    # failure for the retry — only a REPORTED write ends the loop. A
    # persistence hiccup must still never block the spawn. A cancellation
    # ends the loop instead of retrying: `except Exception` does not catch
    # CancelledError, so the helper's post-drain re-raise propagates rather
    # than starting a second writer for the same fields.
    for _provenance_attempt in range(2):
        try:
            _wrote = await self._manager._write_state_off_loop(
                info,
                "model provenance",
                requested_model=info.requested_model,
                resolved_model=info.resolved_model,
                # What a continuation after a restart keeps: the caller's own
                # pin, not ``requested_model`` (which also holds a kind pin,
                # role pin or routed tier), and the effort.
                pinned_model=info.model,
                reasoning_effort=info.reasoning_effort,
                **({"task_kind": info.task_kind} if info.task_kind else {}),
            )
            if _wrote:
                break
            _sa.logger.debug("Provenance write skipped (unreadable state) for %s", info.id)
        except Exception:
            _sa.logger.debug("Failed to persist model provenance for %s", info.id, exc_info=True)
    # The live generation was published synchronously at acquisition so
    # terminal tombstones are cancellation-safe. Persist the sidecar only
    # after the drained provenance write: cancellation during provenance must
    # not prevent its required model fields from landing, and cancellation
    # here still leaves the live tombstone snapshot complete.
    try:
        await self._remember_identity_off_loop(
            info,
            session_id=str(getattr(info, "_session_id", "")),
            provider=str(getattr(info, "_session_provider", "")),
            cwd=str(getattr(info, "_session_cwd", "")),
            keep=info.keep,
            conversation_key=session_key if info.keep else "",
            codex_home=str(getattr(info, "_session_codex_home", "")),
        )
    except Exception:
        _sa.logger.debug("Failed to persist cleanup identity for %s", info.id, exc_info=True)
    await self._manager._fire_event(
        "subagent_spawn",
        info,
        {
            "task": _sa._redact(info.task),
            "agent": agent or "",
            # Caller free text like ``task``, so redacted the same way.
            "label": _sa._redact(info.label),
            "model": info.resolved_model,
            # The requested pin is caller-supplied (spawn_run.model), so it
            # is redacted like every other free-text field on the frame -- an
            # unavailable/AKIA-shaped pin must never reach the dashboard
            # socket raw.
            "requested_model": _sa._redact(info.requested_model),
            # The sub-agent's own session key (see build_subagent_snapshot):
            # lets a client fetch this node's own context-trace.
            "child_session": info.conversation_key or f"subagent:{info.id}",
        },
    )
    # Stream results to disk for orchestrated chat.

    # Record PID for orphan recovery. Off-loop and drained on cancellation
    # via _write_state_off_loop: update_state ends in a
    # synchronous fsync, and the reaper, every chat turn and the heartbeat
    # share this loop. Off-loop also means the write TAKES update_state's
    # per-agent lock, which on-loop callers skip, so it cannot
    # interleave with another pool writer's read-merge-rewrite.
    try:
        pid = self._manager._sessions.get_pid(session_key)
        if pid:
            info._pid = pid  # make available for _write_tombstone
            # Out of startup: a queued spawn held by the in-startup bound
            # may start now (``_note_startup_progress``).
            self._manager._note_startup_progress(info)
            await self._manager._write_state_off_loop(
                info,
                "PID record",
                pid=pid,
                pid_recorded_at=_sa.time.time(),
                pid_incarnation=pid_incarnation(pid),
            )
    except Exception:
        _sa.logger.debug("Failed to record PID for %s", info.id, exc_info=True)

    # Persist the cleanup identity captured immediately after session
    # acquisition, together with mutable retention intent.
    try:
        state_update: dict[str, object] = {
            # Diagnostics only; continuation uses the protected agent.json.
            "agent": agent,
            "session_id": str(getattr(info, "_session_id", "")),
            "provider": str(getattr(info, "_session_provider", "")),
            # Model provenance (requested_model/resolved_model) is NOT
            # re-written here: the crash-safe write BEFORE the
            # subagent_spawn event above is the single owner of those two
            # fields on the spawn path, and a transient failure there is
            # handled by that write's own bounded retry.
            "keep": info.keep,
            "conversation_key": session_key if info.keep else "",
            # The start that ran it: only that start's crash continues it.
            "boot": crash_marks.current_boot_id(),
        }
        # Whether a non-owner's channel turn reached the run (``owner_grants``), in the
        # write that records its session: a restart resumes only a record naming a
        # session, so a marked run's record never names one without its mark.
        if getattr(info, "_owner_grants_withheld", False) is True:
            state_update["owner_grants_withheld"] = True
        cleanup_cwd = str(getattr(info, "_session_cwd", ""))
        if cleanup_cwd:
            state_update["cwd"] = cleanup_cwd
        # Same off-loop, drained write as the PID record above.
        # This one also carries `keep`, the field the two remaining
        # on-loop writers (promote / release) contend for -- taking the
        # per-agent lock here is what orders it against any other pool
        # writer.
        #
        # This write is the SINGLE owner of `cwd`, `session_id` and
        # `owner_grants_withheld` on the spawn path (continuation reads `cwd` back through
        # recorded_cwd), so it gets the same ONE bounded retry as the
        # model-provenance write above: an exception or a reported skip
        # (False -- update_state could not read the state) gets a second
        # chance, and only a reported write ends the loop. CancelledError
        # is not an Exception, so a cancellation still ends the loop
        # instead of starting a second writer. A write that fails both
        # times is logged at WARNING, so a run whose record lacks `cwd` is
        # visible in the log.
        _session_record_written = False
        for _session_record_attempt in range(2):
            try:
                if await self._manager._write_state_off_loop(
                    info, "session record", **state_update
                ):
                    _session_record_written = True
                    break
                _sa.logger.debug("Session record write skipped (unreadable state) for %s", info.id)
            except Exception:
                _sa.logger.debug("Failed to record session_id for %s", info.id, exc_info=True)
        if not _session_record_written:
            _sa.logger.warning(
                "Session record (session_id/cwd) was not persisted for %s after 2 attempts",
                info.id,
            )
    except Exception:
        _sa.logger.debug("Failed to record session_id for %s", info.id, exc_info=True)


async def fire_prompt_hooks(
    self: RunEventCoordinator,
    info: SubagentInfo,
    session_key: str,
    *,
    task: str,
    fresh_session: bool,
    spec: Any,
    client: Any,
) -> str:
    """Fire the child's prompt-start hooks and return the ``[Hook context]`` prefix."""
    _sa = _facade()
    from kiro_crew.subagent_manager.prompt_hooks import prompt_hook_prefix

    # The child's own ACP session id, for its spec hooks only.
    _acp_sid = getattr(client, "session_id", "") if spec.hooks else ""
    # Before the first stream, as a dashboard turn fires them before its own.
    # Hook time is not the runtime's silence: the reaper's startup, first-prompt
    # and stall checks skip the run while they run, the startup clock does not
    # count them, and the activity clock restarts when they end, on every exit.
    info._prompt_hooks_running = True
    _hooks_t0 = _sa.time.monotonic()
    try:
        _hook_prefix = await prompt_hook_prefix(
            self._manager.hook_store,
            info,
            session_key=session_key,
            task=task,
            fresh_session=fresh_session,
            spec_hooks=spec.hooks,
            spec_hooks_cwd=spec.cwd,
            acp_session_id=_acp_sid if isinstance(_acp_sid, str) and _acp_sid else None,
        )
    finally:
        info._prompt_hooks_secs += _sa.time.monotonic() - _hooks_t0
        info.last_activity = _sa.time.time()
        info._last_activity_mono = _sa.time.monotonic()
        info._prompt_hooks_running = False
    return _hook_prefix


#: How long a sub-agent's first prompt waits for the spec read behind its notice.
_SPEC_NOTICE_TIMEOUT_SECS = 10.0


async def session_start_notice(
    client: Any, info: SubagentInfo, session_key: str, *, fresh: bool
) -> str:
    """The block a spawn's new session's first prompt carries when its KAS session
    refuses every shell command by the agent's own file
    (``AcpProvider.shell_refused_notice``), or its claude session leaves the
    named agent's ``model`` pin unapplied (``agent_sdk.spec_builtin_tools``).

    The shell line also goes on the run's ``guard_note``, which its completion and
    ``spawn_status`` carry, since nobody reads a child's own prompt.
    Only on a *fresh* session, so a continuation or a respawn does not repeat it.
    Logged for the operator too. ``""`` for any other run, so the caller prepends it
    as it is; a spec that cannot be read in time adds nothing.
    """
    from kiro_crew.agent_sdk.capabilities import capabilities_of
    from kiro_crew.agent_sdk.spec_builtin_tools import spec_builtin_tools_notice as _notice
    from kiro_crew.agent_sdk.spec_hooks import spec_project_dir

    if not fresh:
        return ""
    refused = getattr(client, "shell_refused_notice", "")
    if isinstance(refused, str) and refused:
        refused = _facade()._redact(refused)
        # One row: ``kirocrew spawn list`` prints the note as a single terminal line.
        # Line breaks only, since the line names a file whose path may hold any spaces.
        row = " ".join(part for part in refused.splitlines() if part)
        if row not in info.guard_note:
            info.guard_note = " ".join(n for n in (info.guard_note, row) if n)
        _facade().logger.warning("Subagent %s (agent %s): %s", info.id, info.agent, refused)
        return f"[Session notice] {refused}\n\n"
    if not info.agent:
        return ""
    try:
        text = await asyncio.wait_for(
            asyncio.to_thread(
                _notice,
                info.agent,
                spec_project_dir(client),
                backend=capabilities_of(client).backend,
                namespace=capabilities_of(client).model_id_namespace,
                session_key=session_key,
            ),
            _SPEC_NOTICE_TIMEOUT_SECS,
        )
    except Exception:  # noqa: BLE001 - an informational line must never fail a run
        _facade().logger.debug(
            "agent spec tools for %r could not be read", info.agent, exc_info=True
        )
        return ""
    if not text:
        return ""
    _facade().logger.warning("Subagent %s (agent %s): %s", info.id, info.agent, text)
    return f"[Session notice] {text}\n\n"


def harness_servers(client: Any, fused_names: Any) -> tuple[str, ...]:
    # A harness with ``names_crew_tools_by_fused_name`` (pi, claude) names a
    # Crew tool only by a fused name, read as Crew's only for a server the
    # session handed the harness; read at each dispatch, since a respawn hands
    # the servers again.
    names = getattr(getattr(client, "client", None), "_harness_mcp_server_names", None)
    if not fused_names or not callable(names):
        return ()
    found = names()
    return tuple(found) if isinstance(found, (tuple, list)) else ()


# The turn body's waits and its shared-slot check. With the runtime fabric on they go
# through ``turn_off_cap`` (off the agent budget's cap, the lifted parent bound, the
# learned throttle cap); off, each does what main's turn body did.


def may_take_slot(turn: Any, info: Any) -> bool:
    """Whether a shared start may take its parent's KAS place."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return not turn._kas_shared_slot_taken(info)
    from kiro_crew.subagent_manager import turn_off_cap  # noqa: PLC0415 -- on only

    return turn_off_cap.may_take_slot(turn, info)


def teach_throttle(exc: BaseException, session_key: str, client: Any) -> None:
    """A throttle teaches the fabric's learned cap; main has none."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        from kiro_crew.subagent_manager import turn_off_cap  # noqa: PLC0415 -- on only

        turn_off_cap.teach_throttle(exc, session_key, client)


def no_model_clears(exc: BaseException) -> bool:
    """Whether a swap cannot clear *exc*: every model shares the limit, or another engine
    process holds the session."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on() and getattr(exc, "held_elsewhere", False) is True:
        return True
    return getattr(exc, "user_rate_limit", False) is True


async def park_for_dependency(session_key: str, manager: Any, info: Any, signal: Any) -> Any:
    """Park the run on its dependency scope (``_yield_for_dependency``)."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return await manager._yield_for_dependency(info, signal)
    from kiro_crew.subagent_manager import turn_off_cap  # noqa: PLC0415 -- on only

    return await turn_off_cap.park_off_cap(session_key, manager, info, signal)


#: The same function, under the short name run_turn's one-line call uses.
park_on_dep = park_for_dependency


async def sleep_before_retry(session_key: str, delay: float) -> None:
    """Sleep *delay* seconds before a transient retry."""
    import asyncio

    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        await asyncio.sleep(delay)
        return
    from kiro_crew.subagent_manager import turn_off_cap  # noqa: PLC0415 -- on only

    await turn_off_cap.sleep_before_retry(session_key, delay)
