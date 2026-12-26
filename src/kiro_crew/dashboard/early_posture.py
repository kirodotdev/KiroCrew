"""What a worker takes from its creator while a start still brings chats back.

**A worker somebody opens** takes its creator's mode before every chat is back.

The startup restore hands each kept mode to the chat's workers once, after the last chat
(``chat_trust_restart.restore_or_report``). A worker a person opens before that would run its
turn without the mode it follows, and ask for what its conductor's Trust covers. So the
creator of an asked-for worker is built next (:func:`owed_tabs.ask`), and the worker takes
what the creator then holds.

Nothing is given that the last pass would not give: it is the same walk
(``approval_inheritance``), limited to the chats between the creator and the worker, and only
while no chat still to come could be on the worker's session. Only for asked-for chats: the
walk reads every slot.

**A mode somebody picks** on a creator meanwhile is handed to the workers that are back
(``slot_approval._apply_inherited_postures``). :func:`note_walk` remembers that, and
:func:`finish_walks` hands it to the ones built since, once the last chat is back and before
anything works without a person: a worker the restart cut would otherwise go on asking for
what its conductor's Trust covers.
"""

from __future__ import annotations

import logging
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard import boot_tabs, owed_tabs
from kiro_crew.dashboard.chat_utils_slots import slot_history_key

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Walk:
    """One creator's new mode, as it was handed down while chats were still coming back."""

    #: Whether whoever set it may raise a worker, as the walk was told.
    may_raise: bool
    audit_caller: Callable[[str], str]
    #: The chats that were there: the walk has judged those.
    present: frozenset[str]


#: Per start, the last walk below each chat.
_WALKS: weakref.WeakKeyDictionary[DashboardState, dict[str, _Walk]] = weakref.WeakKeyDictionary()


def note_walk(
    state: DashboardState, key: str, *, may_raise: bool, audit_caller: Callable[[str], str]
) -> None:
    """The mode of chat *key* was handed to its workers. Kept while one could be missing."""
    if owed_tabs.over(state):
        return
    walk = _Walk(may_raise, audit_caller, frozenset(state._slots))
    _WALKS.setdefault(state, {})[key] = walk


def finish_walks(state: DashboardState) -> None:
    """Hand each mode of :func:`note_walk` to the workers built since. Once, at the
    restore's end. Never raises: the start goes on."""
    from kiro_crew.dashboard.chat_handlers import (
        _apply_inherited_postures,
        _sweep_pending_approvals,
        sync_session_policies,
    )

    walks = _WALKS.pop(state, {})
    raised: set[str] = set()
    for key, walk in walks.items():
        try:
            slot = state.get_slot(key)
            since = owed_tabs.restored(state) - walk.present
            if slot is None or not since:
                continue
            raised |= _apply_inherited_postures(
                state,
                slot,
                may_raise=walk.may_raise,
                audit_caller=walk.audit_caller,
                only=since,
            )
        except Exception:
            logger.warning("Could not hand the mode of %s to its workers", key, exc_info=True)
    if not walks:
        return
    try:
        # As a pick does: a worker opened meanwhile can wait on a card its new mode answers.
        for worker in raised:
            if (slot := state.get_slot(worker)) is not None:
                _sweep_pending_approvals(
                    state, slot, "trust", lambda _caller: "dashboard:kept_after_restart", None
                )
        sync_session_policies(state)
    except Exception:
        logger.warning("Could not settle the modes handed to restored workers", exc_info=True)


def _may_be_shared(state: DashboardState, slot: Any) -> bool:
    """Whether a chat still to come could write *slot*'s transcript, and so run its session."""
    tabs = boot_tabs.landed(state)
    if tabs is None:
        return True
    own = slot_history_key(slot)
    return any(
        tabs.transcript_key(key) == own
        for key in state.restoring_open_slot_keys
        if key not in state._slots
    )


def follow_creator(state: DashboardState, key: str) -> None:
    """Give the restored worker *key* what its creator carries, now or once that one is back.

    Never raises: the last pass hands the mode down again.
    """
    try:
        # Before the tabs are ordered, which chats share a session is not known.
        if boot_tabs.landed(state) is None and boot_tabs.when_landed(
            state, lambda: follow_creator(state, key)
        ):
            return
        _follow_creator(state, key)
    except Exception:
        logger.warning("Could not hand a creator's mode to %s early", key, exc_info=True)


def _follow_creator(state: DashboardState, key: str) -> None:
    from kiro_crew.dashboard.chat_handlers import _apply_inherited_postures

    between: list[Any] = []
    slot = state.get_slot(key)
    while slot is not None and getattr(slot, "_posture_inherited", False) is True:
        if slot in between:
            return
        between.append(slot)
        creator_key = str(getattr(slot, "_created_by", "") or "")
        slot = state.get_slot(creator_key) if creator_key else None
        if slot is None:
            if owed_tabs.owes(state, creator_key):
                owed_tabs.ask(state, creator_key)
                owed_tabs.when_built(state, creator_key, lambda: follow_creator(state, key))
            return
    # *slot* holds a mode of its own: what the chats below it follow.
    if slot is None or not between or any(_may_be_shared(state, worker) for worker in between):
        return
    _apply_inherited_postures(
        state,
        slot,
        may_raise=True,
        audit_caller=lambda _caller: "dashboard:kept_after_restart",
        only=frozenset(worker.key for worker in between),
    )
