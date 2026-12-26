"""An All chats press made while the startup restore still brings chats back.

The press (``mode_scope.api_all_chats_mode``) never waits for them: somebody who turns every
chat down wants it now. It sets the chats that are back itself. For the rest:

* :func:`begin` runs before the press lists its chats, with no await in between, so each
  chat is on one side or the other. From then on no chat comes back with more than the
  pressed mode: its kept mode is narrowed here and on disk
  (``chat_trust_restart.narrow_kept``), and :func:`end_own_yolo` ends its own YOLO before
  the press is answered. That holds after the restore too, for a chat whose file it could not
  read: the kept mode waits as long as the chat does.
* :func:`finish_late_press` puts the chats the restore built since on the pressed mode, once
  the last one is back. A chat with a newer pick keeps it.

Meanwhile the press is one of the owner's decisions about those chats, and a newer one about
the same mode ends it (:func:`forget`): a mode picked for every chat, All chats Off for one
that raises, a policy that denies Trust or Reads, whatever the policy says later, and YOLO for
the whole gateway, which ends Approve for me in every chat, for a press of that. YOLO replaces
no other mode, and a press of one, being older, leaves it on.

A chat is back once it has all the restore gives it, its approval mode last
(:func:`_is_back`): a slot alone is not enough.

Which chats a press reaches is decided on the slot (``mode_scope.all_chats_targets``). A
chat that is not back is judged by what is known without its slot: the session it runs on,
its Slack link, and whether it is a Bot's (:func:`bots_chats`), which a press never touches.
That judgement only takes away; what a chat is given waits for its slot.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew import kept_grants
from kiro_crew.dashboard import owed_tabs

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

_LATE_ATTR = "_late_all_chats_press"


@dataclass(frozen=True)
class LatePress:
    """The newest press the restore still has to carry to the chats it builds."""

    mode: str
    #: How many chats it still has to reach, for the answer.
    count: int
    #: The chats that were back when it was pressed: the press sets those itself.
    back: frozenset[str]
    #: Each session's pick count then: one that moved since is newer than the press.
    picks: dict[str, int]
    #: The chats that were not back and belong to a Bot: the press leaves them alone.
    bots: frozenset[str]
    #: Puts back what :func:`begin` narrowed, for a press that is refused.
    undo: Callable[[], None]


def _is_back(state: Any, key: str) -> bool:
    """Whether chat *key* has its slot and all the restore gives it."""
    return key in state._slots and not owed_tabs.unsettled(state, key)


def _reaches(state: Any, key: str, session: str) -> bool:
    """Whether an All chats press reaches the chat *key*, which is not back."""
    from kiro_crew.dashboard.session_control import UNATTENDED_SLOT_PREFIXES
    from kiro_crew.dashboard.state import _is_genuine_slack_link
    from kiro_crew.members import DM_SLOT_KEY_PREFIX

    # A chat on any other session than its own is a channel's, a schedule's or a run's.
    if session != f"dashboard:{key}":
        return False
    if key.casefold().startswith((DM_SLOT_KEY_PREFIX, *UNATTENDED_SLOT_PREFIXES)):
        return False
    sessions = getattr(state, "sessions", None)
    return sessions is None or not _is_genuine_slack_link(*sessions.get_slack_link(session))


async def bots_chats(state: DashboardState, mode: str) -> frozenset[str]:
    """The chats a press of *mode* would take something from and that are a Bot's.

    Asked before :func:`begin`. Only for chats that are not back, so with every chat back it
    reads nothing. One whose owner cannot be read is not in it: the press takes from it.
    """
    from kiro_crew.dashboard import chat_trust_restart, chat_yolo, pending_modes

    reached = {
        entry.key
        for entry in chat_trust_restart.pending(state)
        if chat_trust_restart.is_wider(entry, mode) and _reaches(state, entry.key, entry.session)
    }
    reached.update(
        grant.slot
        for grant in chat_yolo.grants()
        if not _is_back(state, grant.slot) and _reaches(state, grant.slot, grant.session)
    )
    if not reached:
        return frozenset()
    bots = await asyncio.to_thread(pending_modes.bots_of, reached)
    return frozenset(key for key, bot in bots.items() if bot)


def begin(
    state: DashboardState,
    mode: str,
    bots: frozenset[str] = frozenset(),
    picks: dict[str, int] | None = None,
) -> LatePress:
    """A press of *mode* starts; *bots* is what :func:`bots_chats` found. On the loop, no await.

    *picks* are the pick counts when the press came in, now by default.
    Kept for the end of the restore while one runs. After it, only what the press takes from
    a chat that is still missing is left to do.
    """
    from kiro_crew.approval_mode_policy import session_mode_permitted
    from kiro_crew.dashboard import chat_trust_restart
    from kiro_crew.dashboard.chat_utils import slot_transcript_key
    from kiro_crew.dashboard.mode_scope import _pick_gens

    undo = chat_trust_restart.narrow_kept(
        state,
        mode,
        lambda entry: entry.key not in bots and _reaches(state, entry.key, entry.session),
    )
    late = LatePress(
        mode=mode,
        count=sum(
            1
            for key in owed_tabs.coming(state)
            if key not in bots and _reaches(state, key, slot_transcript_key(key))
        ),
        back=frozenset(key for key in state._slots if _is_back(state, key)),
        picks=dict(_pick_gens(state)) if picks is None else picks,
        bots=bots,
        undo=undo,
    )
    if not owed_tabs.over(state):
        setattr(state, _LATE_ATTR, late)
        # Asked after it is kept: a policy that denied the mode since the press came in has
        # found no press to end, and one that denies it from here on finds this one.
        if not session_mode_permitted(mode):
            forget(state)
    return late


def refused(state: DashboardState, late: LatePress) -> None:
    """The press *late* was refused: nothing of it is left for the restore."""
    if getattr(state, _LATE_ATTR, None) is late:
        setattr(state, _LATE_ATTR, None)
    late.undo()


def forget(state: Any, modes: Collection[str] | None = None) -> None:
    """Something newer decides the chats that are not back: no press goes on to them.

    What the press took from them stays taken. With *modes*, only a press of one of them
    ends. Any thread.
    """
    late: LatePress | None = getattr(state, _LATE_ATTR, None)
    if late is not None and (modes is None or late.mode in modes):
        setattr(state, _LATE_ATTR, None)


def end_own_yolo(state: DashboardState, late: LatePress, saved: Any) -> None:
    """End the own YOLO of each chat the press reaches and that was not back. BLOCKING.

    One armed since is a newer pick, and stays.
    """
    from kiro_crew.dashboard import chat_yolo
    from kiro_crew.dashboard.mode_scope import _pick_gens

    picks = _pick_gens(state)
    for grant in chat_yolo.grants():
        if (
            grant.slot not in late.bots
            and grant.slot not in late.back
            and picks.get(grant.session, 0) == late.picks.get(grant.session, 0)
            and _reaches(state, grant.slot, grant.session)
        ):
            chat_yolo.end(grant.session, reason="all_chats", saved=saved)


async def finish_late_press(state: DashboardState) -> None:
    """Put the chats that came back after a press on its mode. Once, at the restore's end.

    Under the All chats lock, as a press runs, and through the press's own writes: saved
    first where it lets more run. Never raises: the start goes on.
    """
    if getattr(state, _LATE_ATTR, None) is None:
        return
    from kiro_crew.dashboard import mode_scope

    try:
        async with mode_scope._all_chats_lock(state):
            late: LatePress | None = getattr(state, _LATE_ATTR, None)
            setattr(state, _LATE_ATTR, None)
            if late is None:
                return
            restored = owed_tabs.restored(state)
            plan = [
                (slot, seen)
                for slot, seen in await mode_scope.all_chats_plan(state)
                if slot.key in restored
                and slot.key not in late.back
                and seen == late.picks.get(mode_scope._session_of(slot), 0)
            ]
            if plan and await mode_scope.press_plan(state, late.mode, plan) is None:
                # The press was answered long ago: only a note can say it did not reach them.
                state.notify(
                    "safety",
                    "An approval-mode change may not be saved to disk",
                    kept_grants.NOT_SAVED,
                )
    except Exception:
        logger.warning("Could not finish an All chats press after the restore", exc_info=True)
