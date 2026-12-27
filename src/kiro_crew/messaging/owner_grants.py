"""Keep the owner's grants away from work a non-owner's channel turn dispatches.

Telegram, Discord, Webex and Teams decide per turn whether its sender gets the
owner's grants: the YOLO grant, the room's Trust and the sub-agent spawn
auto-approve hook (``ChannelTurn.honor_auto_approve``, Telegram's ``_is_owner``).
Another allow-listed sender's own calls get none of them. A sub-agent that such a
turn starts, continues or steers, and every run under it, gets none of them either:
the transport marks the session while the turn runs (:class:`withheld_turn`), the
spawn and task routes read the mark when the request arrives (:func:`dispatch_withheld`),
and the run keeps it (``SubagentInfo._owner_grants_withheld``,
``Project.owner_grants_withheld``). What ``agent.approval_mode`` and
``hooks.auto_approve_subagent_tools`` give is unchanged.
"""

from __future__ import annotations

import contextlib
import contextvars
import threading
from collections.abc import Awaitable, Callable, Iterator
from typing import Any, TypeVar

T = TypeVar("T")

_lock = threading.Lock()
#: Session key -> how many turns whose sender the transport denies the owner's grants
#: are running on it now. In-process, written only by :class:`withheld_turn`.
_withheld_turns: dict[str, int] = {}

#: Set by a spawn or continue route while it admits a run a non-owner's turn asked
#: for, and read once by the admission gate on the run's first entry.
DISPATCH_WITHHELD: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "owner_grants_dispatch_withheld", default=False
)
#: Whether the run whose start or tool call this task asks a person about carries the
#: mark, read by the gateway's approver (:func:`asking_run_withheld`).
ASKING_WITHHELD: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "owner_grants_asking_withheld", default=False
)


class withheld_turn:
    """Marks *session_key* as running a turn the owner's grants do not reach.

    A no-op when *honored* (the owner's turn). Counted, so two such turns on one
    session cannot clear each other's mark.
    """

    def __init__(self, session_key: str, honored: bool) -> None:
        self._key = "" if honored else session_key

    def __enter__(self) -> None:
        if self._key:
            with _lock:
                _withheld_turns[self._key] = _withheld_turns.get(self._key, 0) + 1

    def __exit__(self, *_exc: object) -> None:
        if self._key:
            with _lock:
                left = _withheld_turns.get(self._key, 0) - 1
                if left > 0:
                    _withheld_turns[self._key] = left
                else:
                    _withheld_turns.pop(self._key, None)


def turn_withheld(session_key: str) -> bool:
    """Whether a turn runs on *session_key* now whose sender gets none of the owner's grants."""
    with _lock:
        return _withheld_turns.get(session_key, 0) > 0


def _live_run_withheld(subagents: Any, session_key: str) -> bool:
    """Whether a live run on *session_key* (``subagent:<id>``) carries the mark."""
    agents = getattr(subagents, "_agents", None) or {}
    return any(
        getattr(run, "_owner_grants_withheld", False) is True
        for run in list(agents.values())
        if not getattr(run, "done", True)
        and (getattr(run, "conversation_key", "") or f"subagent:{getattr(run, 'id', '')}")
        == session_key
    )


def _task_run_withheld(run: Any, session_key: str) -> bool:
    """Whether *run*, the Task Runner run whose own session *session_key* is (a step, its
    review or runtime; never a ``:chat:`` tab the owner continues it in), carries the mark."""
    if run is None or session_key.startswith(f"taskrunner:{getattr(run, 'task_id', '')}:chat:"):
        return False
    return getattr(run, "owner_grants_withheld", False) is True


def dispatch_withheld(
    state: Any, session_key: str, *, run_of_key: Callable[[Any, str], Any]
) -> bool:
    """Whether work *session_key* dispatches now gets none of the owner's grants.

    A channel session running a non-owner's turn, or a sub-agent or Task Runner step
    whose run carries the mark (*state* holds ``subagents`` and ``task_runner``; the
    dashboard's *run_of_key* matches a ``taskrunner:`` key to its run). Read when the
    request arrives, before the handler awaits anything.
    """
    if not session_key:
        return False
    if session_key.startswith("subagent:"):
        return _live_run_withheld(getattr(state, "subagents", None), session_key)
    if session_key.startswith("taskrunner:"):
        return _task_run_withheld(run_of_key(state, session_key), session_key)
    return turn_withheld(session_key)


def admitted_withheld(
    manager: Any, parent_session_key: str, carried: bool, from_queue: bool
) -> bool:
    """The mark a run admitted now carries: *carried* by its queued row, else the
    route's (:data:`DISPATCH_WITHHELD`, never for a row drained *from_queue*, which
    another request's context may drain), else its parent run's."""
    if carried or (not from_queue and DISPATCH_WITHHELD.get()):
        return True
    return parent_session_key.startswith("subagent:") and _live_run_withheld(
        manager, parent_session_key
    )


def withheld_of(run: Any) -> bool:
    """Whether *run* (a ``SubagentInfo``) carries the mark."""
    return getattr(run, "_owner_grants_withheld", False) is True


def withhold_run(run: Any) -> None:
    """Mark *run* (a ``SubagentInfo``), which a non-owner's turn steers, for the rest of
    its life. The caller saves the mark into the run's ``state.json`` first, except for a
    run whose record is not written yet: the session record writes the mark there."""
    run._owner_grants_withheld = True


@contextlib.contextmanager
def dispatching(withheld: bool) -> Iterator[None]:
    """Set :data:`DISPATCH_WITHHELD` for the admission a route makes inside the block."""
    token = DISPATCH_WITHHELD.set(withheld)
    try:
        yield
    finally:
        DISPATCH_WITHHELD.reset(token)


@contextlib.contextmanager
def asking_for(withheld: bool) -> Iterator[None]:
    """Set :data:`ASKING_WITHHELD` while this task asks about a run *withheld* says of."""
    token = ASKING_WITHHELD.set(withheld is True)
    try:
        yield
    finally:
        ASKING_WITHHELD.reset(token)


async def asked_about(withheld: bool, answer: Awaitable[T]) -> T:
    """Await *answer*, an approver's call about a run, under :func:`asking_for`."""
    with asking_for(withheld):
        return await answer


def asking_run_withheld() -> bool:
    """Whether the run this task asks about carries the mark, read per request."""
    return ASKING_WITHHELD.get()


def revoked_unless_owner(info: Any, revoked: Any) -> Any:
    """*revoked*, also answering True once a run whose inherited ``"auto"`` rests on
    the owner's grants carries the mark (a non-owner's turn steered it)."""

    def _revoked() -> bool:
        if withheld_of(info) and getattr(info, "_auto_rests_on_owner_grant", False) is True:
            return True
        return revoked is not None and revoked() is True

    return _revoked
