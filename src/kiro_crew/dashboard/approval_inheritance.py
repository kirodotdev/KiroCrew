"""A creator's later approval-mode change reaches the sessions it created.

``session_create`` and ``session_fork`` copy the creator's posture (``_trust`` /
``_trust_reads``) once, at birth. A Bot's worker takes its Profile's mode instead
(``crewmate_approval``) when it is created or revived, and when the Bot's thread
forks it while the Bot's ``worker_conducts`` switch is on. A conductor a person
turns to Trust after it dispatched its workers must not leave each worker asking
on prompts the conductor itself would auto-approve. This walks the creation tree
below a slot whose own mode just changed and works out what each descendant should
hold.

The rules:

* Only a descendant still holding INHERITED posture (``_posture_inherited``) follows.
  A person who set a worker's own mode made an explicit choice, and the creator's
  change leaves it alone; that worker's own descendants follow it, not the root.
* A descendant never ends above its creator: it takes exactly the creator's carried
  posture (``trust_carries``).
* Raising needs the child to be the only slot on its session, so every slot that
  addresses a session agrees on its posture.
* Raising follows only a gateway-authored creation edge: ``_lineage_minted`` with a
  live ``_created_by`` set at mint, or the crew log's creation record
  (``creator_of``). ``created_by`` alone is read back from an agent-editable file
  after a restart, so a forged line must not be a way to collect trust. Lowering
  follows any recorded edge, since asking more often is the safe direction.
* The walk stops at a descendant it does not change for that reason (an explicit
  mode, or a raise it may not make): nothing below such a node moves.
* A crewmate's own worker (``kirocrew-mate-worker``) is skipped: its mode comes from
  the crewmate's Profile Permissions (``crewmate_approval``), on every path.
* Approve for me is a session key (``approve_for_me.approve_for_me_keys``), not a slot
  flag, so the walk is given the keys that carry it. It ranks between Reads and Trust:
  it lets the engine approve writes, which Reads never does.

Pure: it reads slots and returns the plan; the caller writes it.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Any, Literal

from kiro_crew.dashboard.approval_posture import trust_carries

Posture = Literal["trust", "trust_reads", "approve_for_me", "normal"]

_RANK: dict[str, int] = {"normal": 0, "trust_reads": 1, "approve_for_me": 2, "trust": 3}


@dataclass(frozen=True)
class PostureChange:
    """One descendant and the posture it should now hold."""

    slot: Any
    posture: Posture


def _holds_approve_for_me(slot: Any, approve_for_me: Collection[str]) -> bool:
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    return bool(approve_for_me) and effective_session_key(slot) in approve_for_me


def carried_posture(slot: Any, approve_for_me: Collection[str] = frozenset()) -> Posture:
    """The posture *slot* hands to the sessions it creates.

    *approve_for_me* is the session keys whose Approve for me may be handed on.
    """
    if trust_carries(slot):
        return "trust"
    if getattr(slot, "_trust_reads", False):
        return "trust_reads"
    if _holds_approve_for_me(slot, approve_for_me):
        return "approve_for_me"
    return "normal"


def held_posture(slot: Any, approve_for_me: Collection[str] = frozenset()) -> Posture:
    """The posture *slot* holds for its own tools (a card-scoped trust counts)."""
    if getattr(slot, "_trust", False):
        return "trust"
    if getattr(slot, "_trust_reads", False):
        return "trust_reads"
    if _holds_approve_for_me(slot, approve_for_me):
        return "approve_for_me"
    return "normal"


def inherit_posture(child: Any, creator: Any) -> None:
    """Give a just-made *child* what *creator* carries, marked as inherited."""
    child._trust = trust_carries(creator)
    child._trust_owner_set = False
    child._trust_card_scoped = False
    from kiro_crew.dashboard.background_tasks import running_asks_nobody

    # A Bot's job turn asks nobody, so its Trust reads reaches no session it starts.
    child._trust_reads = bool(getattr(creator, "_trust_reads", False)) and not (
        running_asks_nobody(creator)
    )
    child._posture_inherited = True


def _verified_child(child: Any, parent_key: str, *, point: bool = False) -> bool:
    """Whether a gateway-authored record says *parent_key* created *child*.

    The record names the slot, so it vouches only for the session the slot's own
    key addresses. A ``linked_session_key`` points the slot's turns at another
    session, and that link is read back from an editable transcript after a
    restart, so a linked child is never raised. *point* reads the crew log's record
    with one lookup (``recorded_creator``), for a caller on a hot path.
    """
    if getattr(child, "linked_session_key", ""):
        return False
    if getattr(child, "_lineage_minted", False) and child._created_by == parent_key:
        return True
    try:
        from kiro_crew.crew_log import session_tree_projection as tree

        read = tree.recorded_creator if point else tree.creator_of
        return read(str(child.key)) == parent_key
    except Exception:  # noqa: BLE001 - an unreadable tree verifies nothing
        return False


def is_profile_worker(slot: Any) -> bool:
    """Whether *slot* is a crewmate's own worker, whose mode its Profile decides."""
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    return str(getattr(slot, "agent", "") or "") == MATE_WORKER_AGENT


def plan_descendant_postures(
    slots: Iterable[Any],
    root: Any,
    *,
    may_raise: bool,
    approve_for_me: Collection[str] = frozenset(),
) -> list[PostureChange]:
    """What each inheriting descendant of *root* should hold after *root*'s change.

    *root* already carries its new mode. *may_raise* is False for a caller that may
    set only *root* itself (an app or a cron); then the plan only ever lowers.
    *approve_for_me* is the session keys holding Approve for me; *root*'s counts only
    when its key is there (``approve_for_me_lineage.walk_keys``).
    """
    live = [s for s in slots if s is not root]
    by_creator: dict[str, list[Any]] = {}
    for s in live:
        creator = str(getattr(s, "_created_by", "") or "")
        if creator:
            by_creator.setdefault(creator, []).append(s)
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    sessions: dict[str, int] = {}
    for s in [root, *live]:
        key = effective_session_key(s)
        sessions[key] = sessions.get(key, 0) + 1
    plan: list[PostureChange] = []
    seen: set[int] = {id(root)}
    # (creator key, the posture that creator now carries, whether every edge
    # from *root* down to that creator is gateway-authored)
    frontier: list[tuple[str, Posture, bool]] = [
        (str(root.key), carried_posture(root, approve_for_me), True)
    ]
    while frontier:
        parent_key, target, path_verified = frontier.pop()
        for child in by_creator.get(parent_key, []):
            if id(child) in seen or is_profile_worker(child):
                continue
            seen.add(id(child))
            current = held_posture(child, approve_for_me)
            if not getattr(child, "_posture_inherited", False):
                # An explicit choice: this child and everything below it stay. Its
                # children follow it when ITS mode changes, never past it from here,
                # so a walk from above cannot re-hand a grant someone else set on it.
                continue
            raising = _RANK[target] > _RANK[current]
            # A raise also needs the child to be the only slot on its session: the
            # session's stored policy is written once per sharing slot, and a slot
            # that shares it through a link vouches for nothing.
            shared = sessions.get(effective_session_key(child), 0) > 1
            # Every edge above a raise must be gateway-authored, not just the last
            # one: the walk passes through a child whose mode is unchanged, and a
            # restored ``_created_by`` alone must not carry a raise past it.
            verified = may_raise and path_verified and _verified_child(child, parent_key)
            if raising and (shared or not verified):
                # Not raised, so nothing below it is raised by this walk either.
                continue
            if target != current:
                plan.append(PostureChange(child, target))
            # An inherited child carries what it was just given.
            frontier.append((str(child.key), target, verified))
    return plan
