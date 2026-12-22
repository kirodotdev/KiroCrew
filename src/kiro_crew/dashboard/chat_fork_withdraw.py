"""Withdrawing a fork child whose fork is answered with a failure (``chat_fork``)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from kiro_crew.dashboard.chat_utils import drained_to_thread, effective_session_key

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

# The original module's logger name, which log filters and caplog assertions key on.
logger = logging.getLogger("kiro_crew.dashboard.chat_fork")


def _forget_fork_child_binding(child_key: str) -> None:
    """Withdraw what the memory bind published for a fork child that failed.

    The bind writes the live execution carrier and, for a persistent child, the
    identity fields of a transcript record that holds no message yet. The child
    key is freshly minted, so a record with no message row is the bind's own and
    goes with the child. A record that holds messages is left alone. File IO, so
    callers run it off the loop.

    Best-effort: the caller is already answering a failure, and its structured
    response and audit record must still go out if this cleanup raises too.
    """
    from kiro_crew.execution_context import clear_session_execution
    from kiro_crew.history import ConversationLog

    clear_session_execution(child_key)
    try:
        # The same log the bind wrote through (``bind_session_execution``).
        log = ConversationLog()
        if log.has_log(child_key) and not log.has_messages(child_key):
            log.delete_session(child_key)
    except Exception:
        logger.warning(
            "chat_fork: removing the failed fork child's record for %s raised",
            child_key,
            exc_info=True,
        )


async def _withdraw_fork_child(
    state: DashboardState, new_slot: "_ChatSlot", *, announced: bool
) -> None:
    """Undo a fork child whose fork is answered with a failure.

    One rollback for every failure path (bind, shape, stamp, the destination
    save, a source deleted during that save), so none of them can leave a
    memory identity under a key that the live slot table does not list. The slot
    and its restricted key leave synchronously, before any await, so nothing on
    the loop sees the child half withdrawn. ``announced`` is true once the mint
    block has exited and its flush listed the child; the withdrawal is then
    pushed too, or other sidebars keep the row until the next frame. Never
    raises, so the caller's response and audit always run.
    """
    from kiro_crew.members import note_session_backend_pick

    child_key = effective_session_key(new_slot)
    state._slots.pop(new_slot.key, None)
    state._restricted_keys.discard(child_key)
    # The harness pick the shape published for the child goes with it.
    note_session_backend_pick(new_slot.key, "")
    if announced:
        state.push_slots_update()
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():  # the creating edge is written before the birth save
        from kiro_crew import fabric_session_create as fab

        fab.take_back_edge(new_slot)
    try:
        await drained_to_thread(_forget_fork_child_binding, child_key)
    except Exception:
        # ``clear_session_execution`` raised, or the worker hand-off failed.
        logger.warning(
            "chat_fork: withdrawing the failed fork child %s raised",
            new_slot.key,
            exc_info=True,
        )
