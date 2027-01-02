"""The rungs that start a run the model asked for with no prompt, first match wins.

One ladder for two kinds of start: a sub-agent spawn (``gate.py``) and a dynamic
workflow the model starts while the gateway's approval mode is ``interactive`` or
``reads`` (``dashboard/handlers/workflow_start_ask.py``). Past every rung the start
asks a person through the manager's spawn approval callback, or is refused when
there is none. :func:`starts_unasked` reads the same ladder before a turn nobody reads
is told to split its request.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


def lineage_root(manager: Any, parent_key: str, parent_run_id: str | None) -> str:
    """The session a line of runs started from, for the rung that reads a chat's YOLO.

    *parent_run_id* is the sub-agent run *parent_key* names
    (``admission.taskq_parent_id_for``), ``""`` for any other caller. A sub-agent's
    live record carries its root (else its own parent); any other key is its own root.
    """
    if not parent_run_id:
        return parent_key
    record = next(
        (
            agent
            for agent in list(manager._agents.values())
            if not agent.done
            and (getattr(agent, "conversation_key", "") or f"subagent:{agent.id}") == parent_key
        ),
        manager._agents.get(parent_run_id),
    )
    if record is None:
        return parent_key
    return getattr(record, "root_session_key", "") or record.parent_session_key


def admitting_rung(
    manager: Any,
    parent_key: str,
    root_key: str = "",
    approval_mode: str | None = "",
    *,
    owner_grants: bool = True,
    follows: bool = False,
    job_answers: Callable[[], bool] = lambda: False,
    run_key: str = "",
    jobs_own: bool = False,
) -> str:
    """The rung that starts this request now, or ``""`` when a person must answer.

    ``"yolo"``: the YOLO override is on (``manager._is_yolo``). ``"approval_mode_auto"``:
    the request's own ``approval_mode="auto"``, unless a ``permission_mode`` deny of
    ``trust`` refuses it. ``"parent_trusted"``: the session that asked has an ``auto``
    approval policy (``turn_session.parent_auto_starts_spawn``: Trust on the chat, a
    cron job set to auto; *follows* says the turn that asked follows its chat's mode), or
    *job_answers* says the mode of the scheduled job behind it does, its Bot's Trust
    included. ``"approve_for_me"``: the sub-agent run on *run_key* follows its chat's
    approve-for-me (``dashboard.approve_for_me._run_allows``), on every backend: Kiro Agent
    judges its calls there, and elsewhere they ask. ``"tool_calls_gated"``: ``hooks.auto_approve_subagent_spawn``
    is ``true``. The names are the ``reason`` the start's audit row records. With
    *owner_grants* false (a run a non-owner's channel turn asked for,
    ``messaging.owner_grants``) only the request's own ``approval_mode="auto"`` is read.
    Neither ``"auto"``, the request's or the session's, counts for a scheduled job's own work
    (*jobs_own*, or what *follows* and the asking run say) once the job has left Trust
    (``turn_session.job_withdrew``).
    """
    if owner_grants and manager._is_yolo and manager._is_yolo():
        return "yolo"
    from kiro_crew.approval_mode_policy import session_mode_permitted
    from kiro_crew.subagent_manager.turn_session import job_withdrew, parent_auto_starts_spawn

    job_over = job_withdrew(manager, parent_key, root_key or parent_key, follows or jobs_own)
    if approval_mode == "auto" and session_mode_permitted("trust") and not job_over:
        return "approval_mode_auto"
    if not owner_grants:
        return ""
    if not job_over and parent_auto_starts_spawn(manager, parent_key, root_key, follows):
        return "parent_trusted"
    if job_answers():
        return "parent_trusted"
    from kiro_crew.agent_sdk.kas_approve_for_me import may_stay_on

    if run_key and may_stay_on(run_key):
        return "approve_for_me"
    hooks = manager._ctx_builder.hooks if manager._ctx_builder else None
    if hooks and hooks.auto_approve_subagent_spawn is True:
        return "tool_calls_gated"
    return ""


def session_rung(
    manager: Any, session_key: str, launch: Any, *, owner_grants: bool = True, run_key: str = ""
) -> str:
    """:func:`admitting_rung` for a start that a turn on *session_key* asks for now.

    *launch* is what that turn lends it (``dashboard.workflow_step_mode.launch_read``).
    """
    admission = getattr(manager, "_admission", None)
    run_id = admission.taskq_parent_id_for(session_key) if admission is not None else ""
    return admitting_rung(
        manager,
        session_key,
        lineage_root(manager, session_key, run_id),
        owner_grants=owner_grants,
        follows=launch.follows_now,
        job_answers=lambda: launch.answer().with_no_chat,
        run_key=run_key,
    )


def starts_refused(session_key: str) -> bool:
    """Whether the gateway refuses every sub-agent the turn running on *session_key* asks
    for: one on the owner's remote credential, and one a Dashboard card wrote."""
    from kiro_crew.dashboard import card_send
    from kiro_crew.remote_turn import is_turn

    return is_turn(session_key) or card_send.card_turn_running(session_key)


def starts_unasked(state: Any, session_key: str, execution: Any = None) -> bool:
    """Whether a sub-agent that a turn on *session_key* asks for starts with nobody asked.

    For a turn that plans its work before it asks (``context_assembly.sizing``);
    each start is judged again when it comes. *state* is the dashboard's. A scheduled job's
    mode is read from the job, and *execution* is what its run runs as: the run registers
    that mode only after its prompt is built (``run_mode.begin``). No for a sub-agent at the
    nesting cap, whose start is refused. Memory only, and safe on a worker thread.
    """
    manager = getattr(state, "subagents", None)
    if manager is None:
        return False
    from kiro_crew.cron_service import run_mode
    from kiro_crew.dashboard.deny_override import live_run_on
    from kiro_crew.dashboard.handlers._shared import _run_of_key
    from kiro_crew.dashboard.workflow_step_mode import launch_read
    from kiro_crew.messaging.owner_grants import dispatch_withheld
    from kiro_crew.subagent import _max_spawn_depth

    nested = session_key.startswith("subagent:")
    if nested:
        run = live_run_on(state, session_key)
        if run is None or run.depth >= _max_spawn_depth():
            return False
    elif run_mode.will_trust(getattr(state, "crons", None), session_key, execution):
        return True
    withheld = dispatch_withheld(state, session_key, run_of_key=_run_of_key)
    return bool(
        session_rung(
            manager,
            session_key,
            launch_read(state, session_key),
            owner_grants=not withheld,
            run_key=session_key if nested else "",
        )
    )
