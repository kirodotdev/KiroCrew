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
  the last one is back. A chat with a newer pick keeps it, and the others take the press.

Meanwhile the press is one of the owner's decisions about those chats, and a newer one about
the same mode ends it: a mode picked for every chat, a policy that denies Trust or Reads,
whatever the policy says later, and YOLO for the whole gateway, which ends Approve for me in
every chat, for a press of that (:func:`_standing`); and All chats Off for one that raises
(:func:`forget`). The end of a Shared Crew teammate's access ends their own press. YOLO
replaces no other mode, and a press of one, being older, leaves it on.

Which decision is newer goes by when it came in (:func:`arrive`), not by when it got to write:
a press waits for the kept modes to be read and for the press before it, and a mode picked in
a chat that is not back waits for the chat (``mode_scope.overtaken``).

A chat is back once it has all the restore gives it, its approval mode last
(:func:`_is_back`): a slot alone is not enough.

Which chats a press reaches is decided on the slot (``mode_scope.all_chats_targets``). A
chat that is not back is judged by what is known without its slot: the session it runs on,
its Slack link, and whether it is a Bot's (:func:`bots_chats`), which a press never touches.
That judgement only takes away; what a chat is given waits for its slot.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from kiro_crew import kept_grants
from kiro_crew.dashboard import owed_tabs

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

_LATE_ATTR = "_late_all_chats_press"
_EVERY_CHAT_ATTR = "_modes_for_every_chat"
_arrivals = itertools.count(1)


@dataclass(frozen=True)
class LatePress:
    """The newest press the restore still has to carry to the chats it builds."""

    mode: str
    #: Its place among the changes of a mode (:func:`arrive`).
    order: int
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
    #: The press this one replaces, which goes on when this one is refused.
    before: LatePress | None
    #: Whether the Shared Crew teammate who pressed is still admitted; ``None`` for the owner.
    still: Callable[[], bool] | None = None
    #: Who pressed, for the audit; ``""`` for the owner.
    caller: str = ""

    def ended(self) -> bool:
        """Whether the access of the teammate who pressed has ended."""
        return self.still is not None and not self.still()


def arrive() -> int:
    """The place of a mode change that comes in now: higher than any before it. Any thread."""
    return next(_arrivals)


def modes_for_every_chat(state: Any) -> dict[int, bool]:
    """The modes set for every chat since the start, by their :func:`arrive`, the ones still
    being set included. False: All chats, which passes over some (``all_chats_targets``).

    Whoever sets one puts it in when it comes in and takes it out when it is refused.
    """
    modes = getattr(state, _EVERY_CHAT_ATTR, None)
    if not isinstance(modes, dict):
        modes = {}
        setattr(state, _EVERY_CHAT_ATTR, modes)
    return modes


def every_chat_since(state: Any, order: int, *, all_chats: bool = False) -> bool:
    """Whether a mode was set for every chat after *order*; with *all_chats*, an All chats
    press counts too. Any thread."""
    return any(
        at > order and (whole or all_chats)
        for at, whole in list(modes_for_every_chat(state).items())
    )


def _standing(state: Any) -> LatePress | None:
    """The press the restore still has to carry, unless something newer ended it."""
    from kiro_crew.dashboard import chat_trust_restart

    late: LatePress | None = getattr(state, _LATE_ATTR, None)
    if (
        late is None
        or chat_trust_restart.ended_modes(state).get(late.mode, 0) > late.order
        or every_chat_since(state, late.order)
        or late.ended()
    ):
        return None
    return late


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
    order: int | None = None,
    still: Callable[[], bool] | None = None,
    caller: str = "",
) -> LatePress:
    """A press of *mode* starts; *bots* is what :func:`bots_chats` found. On the loop, no await.

    *order* and *picks* are its place and the pick counts when it came in, now by default;
    *still* and *caller* are the teammate's who pressed.
    Kept for the end of the restore while one runs. After it, only what the press takes from
    a chat that is still missing is left to do.
    """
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
        order=arrive() if order is None else order,
        count=sum(
            1
            for key in owed_tabs.coming(state)
            if key not in bots and _reaches(state, key, slot_transcript_key(key))
        ),
        back=frozenset(key for key in state._slots if _is_back(state, key)),
        picks=dict(_pick_gens(state)) if picks is None else picks,
        bots=bots,
        undo=undo,
        before=getattr(state, _LATE_ATTR, None),
        still=still,
        caller=caller,
    )
    if not owed_tabs.over(state):
        setattr(state, _LATE_ATTR, late)
    return late


def refused(state: DashboardState, late: LatePress) -> None:
    """The press *late* was refused: nothing of it is left for the restore, and the press it
    replaced goes on."""
    if getattr(state, _LATE_ATTR, None) is late:
        setattr(state, _LATE_ATTR, late.before)
    late.undo()


async def in_force(state: DashboardState, late: LatePress) -> None:
    """The press *late* is saved: each chat it reaches and that was not back has its mode by hand
    from here on, also when it is the same one (``mode_scope.note_panel_pick``). On the loop."""
    from kiro_crew.dashboard import chat_trust_restart, mode_scope

    kept = chat_trust_restart.pending(state)
    reached = {e.key for e in kept if e.panel and _reaches(state, e.key, e.session)}
    # Off the loop: it takes the record away until the next write.
    await asyncio.to_thread(
        chat_trust_restart.change_pending,
        state,
        lambda e: replace(e, panel=False) if e.key in reached and not late.ended() else e,
    )
    if late.ended():
        return
    picks = mode_scope._pick_gens(state)
    for slot in list(state._slots.values()):
        session = mode_scope._session_of(slot)
        newer = picks.get(session, 0) != late.picks.get(session, 0)
        if slot.key not in late.back and not newer and _reaches(state, slot.key, session):
            mode_scope.note_panel_pick(state, slot, "")


def forget(state: Any, modes: Collection[str] | None = None) -> None:
    """No press goes on to the chats that are not back; with *modes*, none of one of them.

    What the press took from them stays taken.
    """
    late: LatePress | None = getattr(state, _LATE_ATTR, None)
    if late is not None and (modes is None or late.mode in modes):
        setattr(state, _LATE_ATTR, None)


def end_own_yolo(state: DashboardState, late: LatePress, saved: Any) -> None:
    """End the own YOLO of each chat the press reaches and that was not back. BLOCKING.

    One armed since is a newer pick, and stays. So does each one left when the access of the
    teammate who pressed ends.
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
            chat_yolo.end(grant.session, reason="all_chats", unless=late.ended, saved=saved)


async def finish_late_press(state: DashboardState) -> None:
    """Put the chats that came back after a press on its mode. Once, at the restore's end.

    Under the All chats lock, as a press runs, and through the press's own writes: saved
    first where it lets more run. What ends the press (:func:`_standing`) ends it here too,
    for the chats it has not written yet. Never raises: the start goes on.
    """
    if getattr(state, _LATE_ATTR, None) is None:
        return
    from kiro_crew.dashboard import mode_scope

    try:
        async with mode_scope._all_chats_lock(state):
            late = _standing(state)
            try:
                if late is not None:
                    await _reach_the_restored(state, late)
            finally:
                setattr(state, _LATE_ATTR, None)
    except Exception:
        logger.warning("Could not finish an All chats press after the restore", exc_info=True)


async def _reach_the_restored(state: DashboardState, late: LatePress) -> None:
    """Put the chats the restore built since the press *late* on its mode."""
    from kiro_crew.dashboard import mode_scope

    def _stands() -> bool:
        return _standing(state) is late

    restored = owed_tabs.restored(state)
    plan = [
        (slot, seen)
        for slot, seen in await mode_scope.all_chats_plan(state)
        if slot.key in restored
        and slot.key not in late.back
        and seen == late.picks.get(mode_scope._session_of(slot), 0)
    ]
    caller = late.caller or mode_scope._SEL_CALLER
    while plan and await mode_scope.press_plan(state, late.mode, plan, _stands, caller) is None:
        if not _stands():
            return
        gens = mode_scope._pick_gens(state)
        left = [
            (slot, seen) for slot, seen in plan if gens.get(mode_scope._session_of(slot), 0) == seen
        ]
        if len(left) == len(plan):
            # The press was answered long ago: only a note can say it did not reach them.
            state.notify(
                "safety",
                "An approval-mode change may not be saved to disk",
                kept_grants.NOT_SAVED,
            )
            return
        # A mode was picked in one of them while the press was saved for all of them: that
        # chat keeps its pick, and the press is saved again for the others.
        plan = left
