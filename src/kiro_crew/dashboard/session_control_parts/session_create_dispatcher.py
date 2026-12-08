"""Who dispatches a session ``session_create`` opens, and where the child runs.

Split from :mod:`.session_create` (the file-line cap); that module re-exports
the names, so it stays the import path callers use.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.config.loader import KiroCrewConfig, member_template_id
from kiro_crew.config.sections import KiroCrewAgentConfig
from kiro_crew.dashboard.session_control_parts.caller_access import SessionControlError
from kiro_crew.execution_context import ExecutionContext, member_config_for_id

logger = logging.getLogger("kiro_crew.dashboard.session_control")


def _dispatching_crewmate(
    cfg: KiroCrewConfig, caller_execution: ExecutionContext | None, kit: bool = False
) -> KiroCrewAgentConfig | None:
    """The ``config.agents`` record of the crewmate the caller runs as, or ``None``.

    Read from the caller's protected execution record alone: a ``member``
    selection names the crewmate by its persisted id (which survives a rename)
    or, for a member that never got one, by its selection name AND its own
    template. A caller whose record is a TEMPLATE is not a crewmate -- a worker
    a crewmate dispatched keeps that crewmate's store but runs as the template,
    and its own children must not re-inherit a profile it does not carry; the
    id-less member's worker keeps ``member`` as its selection, so there the
    template is what tells it apart. The one template caller that IS answered as
    its crewmate is the Bot's own worker holding the conducting kit (*kit*,
    ``mate_worker_conducts.holds_conducting_kit``: thread-born, and its running
    handle took the session-control mount at start), so until its next start its
    children are the Bot's own workers as the thread's are. A caller with no
    record is no crewmate: its slot's agent name is metadata a later write can
    change, not an attested identity.

    Read-only: a lookup miss is ``None``, never a refusal, because inheriting a
    model is a convenience and a missing record simply leaves the default.
    """
    from kiro_crew.mate_worker import is_own_worker_execution

    if caller_execution is not None:
        if caller_execution.selection_kind != "member" and not (
            kit and is_own_worker_execution(caller_execution)
        ):
            return None
        if caller_execution.member_id is not None:
            try:
                return member_config_for_id(cfg, caller_execution.member_id)[1]
            except Exception:  # noqa: BLE001 - a missing or ambiguous id is "no crewmate"
                return None
        record = cfg.agents.get(caller_execution.selection_name)
        # An id-less member's template worker keeps the member's selection
        # (the record cannot say "this member, under that template"), so the
        # template is the only thing that tells the worker from the crewmate:
        # a record running under another template is such a worker. Read through
        # the chat rule, so a record naming the crewmate's own file is the
        # conductor it chats on.
        from kiro_crew.mate_worker import member_chat_template

        if record is None or member_chat_template(
            caller_execution.template_id
        ) != member_template_id(record):
            return None
        return record
    return None


def _bot_worker_environment(dispatcher: KiroCrewAgentConfig | None) -> str:
    """The Bot's ``worker_environment``, or "" when *dispatcher*
    (``_dispatching_crewmate``) names none."""
    return dispatcher.worker_environment.strip() if dispatcher is not None else ""


def _environment_unavailable(reason: str) -> SessionControlError:
    return SessionControlError(
        f"{reason}. Pick another in the bot's Settings (Workers run on), or This machine",
        status=503,
        code="environment_unavailable",
    )


async def _refuse_unusable_worker_environment(
    dispatcher: KiroCrewAgentConfig | None, backend: str
) -> None:
    """Refuse (503 ``environment_unavailable``) a Bot's worker on harness *backend*
    its ``worker_environment`` cannot take, before the dry-run return, so a preview
    never passes a create the real call refuses. Writes nothing;
    :func:`_bind_child_environment` binds."""
    from kiro_crew.dashboard.handlers.session_environments import worker_environment_refusal

    wanted = _bot_worker_environment(dispatcher)
    if not wanted:
        return
    reason = await asyncio.to_thread(worker_environment_refusal, wanted, backend)
    if reason is not None:
        raise _environment_unavailable(reason)


async def _bind_child_environment(
    state: Any, child: Any, dispatcher: KiroCrewAgentConfig | None, backend: str
) -> str:
    """Bind *child* to the session environment it runs on; the profile id, or
    "" for this machine.

    A Bot's worker (*dispatcher*, ``_dispatching_crewmate``) runs on the Bot's
    ``worker_environment`` when one is set; *backend* is the harness the child
    starts on. A choice that cannot be honoured refuses the create (503
    ``environment_unavailable``) rather than letting the child run here. Not
    wrapped in a task: the bind must take the session's switch lock before this
    coroutine first suspends (``apply_default_environment``). Its write runs to
    completion even when the create is cancelled, so the retraction that follows
    (:func:`_forget_child_environment`) sees any row it wrote.
    """
    from kiro_crew.dashboard.handlers.session_environments import bind_worker_environment
    from kiro_crew.session_environment import SessionEnvironmentUnavailable

    wanted = _bot_worker_environment(dispatcher)
    if not wanted:
        return ""
    try:
        return await bind_worker_environment(child, state, wanted, backend)
    except SessionEnvironmentUnavailable as exc:
        raise _environment_unavailable(str(exc)) from exc


async def _forget_child_environment(child: Any, dispatcher: KiroCrewAgentConfig | None) -> None:
    """Drop any choice :func:`_bind_child_environment` wrote for a *child* the
    create then retracted, so no placement row outlives a session that never
    existed. Keyed on the Bot's request rather than on the bind's answer, which a
    cancellation can leave unassigned. Best effort: the create's own error is
    what the caller raises."""
    if not _bot_worker_environment(dispatcher):
        return
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion
    from kiro_crew.dashboard.handlers.session_environments import _choices

    key = effective_session_key(child)

    def _drop() -> None:
        choices = _choices()
        if choices.get(key) is not None:
            choices.set(key, None)

    try:
        await run_to_completion(asyncio.to_thread(_drop))
    except Exception:  # noqa: BLE001 -- never masks the create's own error
        logger.warning("create_session: could not drop %s's environment choice", key, exc_info=True)
