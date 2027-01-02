"""Notify-only approval hook events: ``ApprovalRequested`` and ``ApprovalDecided``.

A maintainer decision (see ``docs/decisions/``). ``ApprovalRequested`` fires once
when the approval card for a dashboard chat turn's own tool call starts waiting
for an answer.
``ApprovalDecided`` fires once when that card is answered or ends, with
``decision`` set to ``approved``, ``rejected`` or ``expired``, and always after
that prompt's ``ApprovalRequested`` run has finished.

Both are Hooks-page events only (the store's own hooks, never an agent spec's
or a ``~/.kiro/hooks`` file's), ignore exit code and stdout, and run as their own
task, so nothing here can allow, deny or delay the call. The payload is
``hook_event_name``, ``cwd``, ``session_key``, ``request_id`` and ``tool_name``
(the tool's own name, never the call's title or command line), plus
``decision`` on ``ApprovalDecided``. No tool input and no sub-agent key. A prompt
is named by ``session_key`` and ``request_id`` together: ``request_id`` alone
repeats across sessions.

Not fired for: a native sub-agent's request shown on this turn's card, a spawned
sub-agent's, a scheduled run's or a task run's approvals (those are not raised
by the dashboard prompt), an MCP server's request for input, and a
messaging-channel turn.

``dashboard/chat_turn/permission_prompt.py`` starts ``ApprovalRequested`` and
``dashboard/chat_turn/approval_close.py`` starts ``ApprovalDecided``, on every path
that closes the card (the turn's own wait, or one that outlives it). Like
``notifications.bridge_approval_note.schedule_pending_approval`` it starts each
fire as its own task and never awaits it, holding the task in the gateway's
background set (else this module's) until it is done.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.constants import DENY_CAUSE_APPROVAL_TIMEOUT
from kiro_crew.hooks import HOOK_EVENT_APPROVAL_DECIDED, HOOK_EVENT_APPROVAL_REQUESTED

logger = logging.getLogger(__name__)

#: Fires kept alive when the state holds no background-task set; asyncio keeps
#: only a weak reference to a task, so an unheld one could vanish mid-run.
_TASKS: set[asyncio.Task] = set()


def owns_request(event: Any) -> bool:
    """Whether a permission request is the chat turn's OWN tool call.

    A native KAS sub-agent's request (``native_child_call``) and a foreign-session
    child's (``sub_session_id``) are shown on this turn's card but are not its own.
    """
    return not getattr(event, "native_child_call", False) and not getattr(
        event, "sub_session_id", ""
    )


def decision_of(outcome: str, *, host_deny_cause: str = "", host_cancelled: bool = False) -> str:
    """The ``decision`` an ``ApprovalDecided`` hook reads.

    ``approved`` means the prompt was approved (the call can still be refused
    after that). ``expired`` means nobody answered: the window ran out or the turn
    ended under the open card. Every other end is ``rejected``.
    """
    if outcome in ("approved", "approved_trust_reads"):
        return "approved"
    if host_deny_cause == DENY_CAUSE_APPROVAL_TIMEOUT or host_cancelled:
        return "expired"
    return "rejected"


def _spawn(state: Any, coro) -> asyncio.Task | None:
    try:
        task = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:  # no running loop: nothing to notify from
        coro.close()
        return None
    tasks = getattr(state, "_background_tasks", None)
    if not isinstance(tasks, set):
        tasks = _TASKS
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return task


async def _fire(
    store: Any,
    event_name: str,
    *,
    session_key: str,
    request_id: str,
    tool_name: str,
    match_names: tuple[str, ...],
    decision: str | None = None,
) -> None:
    try:
        await store.fire(
            event_name,
            tool_name=tool_name,
            session_key=session_key,
            tool_match_names=match_names or None,
            request_id=request_id,
            approval_decision=decision,
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        # Notify-only: a failing hook or store must never reach the prompt.
        logger.warning("%s hook fire failed", event_name, exc_info=True)


def _tool_name(event: Any) -> str:
    """The tool's own name, or the harness's tool id's name (``claude#Edit``), never
    the title or input, which carry the call's arguments."""
    return getattr(event, "tool_name", "") or (
        str(getattr(event, "harness_tool_id", "") or "").rpartition("#")[2]
    )


def _match_names(event: Any) -> tuple[str, ...]:
    """Every name the tool matcher compares, as PreToolUse's does."""
    try:
        from kiro_crew.hooks import pre_tool_match_names

        names, _spec = pre_tool_match_names(
            getattr(event, "title", "") or "",
            tool_identity=getattr(event, "tool_name", "") or "",
            mcp_server=getattr(event, "mcp_server_name", "") or "",
            harness_tool_id=getattr(event, "harness_tool_id", "") or "",
        )
        return tuple(n for n in (names or ()) if n)
    except Exception:
        logger.debug("approval hook match names unavailable", exc_info=True)
        name = getattr(event, "tool_name", "") or ""
        return (name,) if name else ()


def schedule_approval_requested(state: Any, event: Any, *, session_key: str) -> asyncio.Task | None:
    """Start the ``ApprovalRequested`` fire for a card that will really wait.

    Returns the task (pass it to :func:`schedule_approval_decided`), or ``None``
    when nothing fires: no hook store, or a request that is not the turn's own.
    Never awaits, so a caller holding an approval open adds no await point.
    """
    store = getattr(state, "_hook_store", None)
    if store is None or not owns_request(event):
        return None
    return _spawn(
        state,
        _fire(
            store,
            HOOK_EVENT_APPROVAL_REQUESTED,
            session_key=session_key,
            request_id=str(getattr(event, "request_id", "")),
            tool_name=_tool_name(event),
            match_names=_match_names(event),
        ),
    )


def schedule_approval_decided(
    state: Any,
    event: Any,
    requested: asyncio.Task | None,
    *,
    session_key: str,
    decision: str,
) -> asyncio.Task | None:
    """Start the ``ApprovalDecided`` fire, only for a prompt that fired the first.

    It waits for that prompt's ``ApprovalRequested`` run to finish first, so a
    hook always sees the two in order.
    """
    store = getattr(state, "_hook_store", None)
    if requested is None or store is None:
        return None
    return _spawn(state, _after_requested(store, event, requested, session_key, decision))


async def _after_requested(
    store: Any, event: Any, requested: asyncio.Task, session_key: str, decision: str
) -> None:
    try:
        await asyncio.shield(requested)
    except asyncio.CancelledError:
        if not requested.done():
            raise  # this task was cancelled (shutdown), not the first fire
    except Exception:  # noqa: BLE001 -- the first fire's outcome is not ours to judge
        pass
    await _fire(
        store,
        HOOK_EVENT_APPROVAL_DECIDED,
        session_key=session_key,
        request_id=str(getattr(event, "request_id", "")),
        tool_name=_tool_name(event),
        match_names=_match_names(event),
        decision=decision,
    )
