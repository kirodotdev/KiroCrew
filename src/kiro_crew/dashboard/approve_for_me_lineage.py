"""A conductor's Approve for me reaches the workers it creates, and the turns it sends them.

Approve for me is a session key (``approve_for_me.approve_for_me_keys``), so the creation
walk (``approval_inheritance``) carries it by key:

* **At birth** (:func:`inherit_at_birth`): a worker the creator makes while the creator's
  own turn holds the owner's turn rights (:func:`creator_turn_holds`) and the creator
  holds Approve for me (:func:`hands_on`) starts with its key in the set, unless it took
  Trust or Reads or runs on a harness that cannot hold it. It is marked inherited
  (``_posture_inherited``), as Trust is.
* **Later picks** (from ``slot_approval._apply_inherited_postures``): a lowering takes the
  key out at once (:func:`drop_key`). The engine reads its switch only when its process
  starts, so only an idle worker takes a raise, through a restart (:func:`raise_idle`):
  a busy one keeps what it holds, as a busy chat refuses a pick of its own and All chats
  skips it, and takes the mode at the conductor's next pick. A Trust above the mode
  still goes at once.
* **While it lasts** (:func:`inherited_key_holds`): an inherited key counts only while
  every creator above it still holds the mode, and a creator's Approve for me ending
  (:func:`lower_descendants`), or its chat closing (:func:`creator_closed`), takes it
  out of its workers.
* **The creator's sends** (:func:`creator_turn_passes`): a worker's running turn keeps
  Approve for me when it runs a live ``session_send`` from its verified creator, sent
  from a creator turn that held the owner's turn rights (:class:`CreatorSend`), with no
  channel text or foreign steer since, while the creator still holds the mode.

What a creator's turn hands on is read when its request arrives (:func:`entry_turn`),
never from a turn that started during the request's awaits.

Every fact here is in memory only, and a restart forgets it. A chat's Approve for me kept
over a restart (``chat_trust_restart``) comes back with its key, and ``_hand_to_workers``
hands it to the chat's inheriting workers again through this walk.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection, Iterable
from types import SimpleNamespace
from typing import Any, NamedTuple

from kiro_crew.dashboard.chat_utils_slots import effective_session_key

logger = logging.getLogger(__name__)

#: The audit caller of an Approve for me a worker takes from its creator when it is made.
_BIRTH_CALLER = "dashboard:mode"
#: The restart tasks this module started, held until they end.
_TASKS_ATTR = "_approve_for_me_lineage_tasks"


class CreatorSend(str):
    """A live sender key (``slot_queue_repository.LIVE_SENDER_KEY``) whose send came from
    a creator turn that held the owner's turn rights.

    It is the sender key itself, so every carrier of that key (a queue entry, a steer's
    meta, a turn's ``_live_sender_key``) carries it unchanged. *people* names every
    teammate whose words that turn ran (``turn_sender.of_turn``), asked again at each call.
    *clean* is whether the send also left the target's wake mark clean when it arrived
    (``background_tasks.creator_vouches``); one that did not never does later, whatever the
    creator's mark says by then. Any copy that drops the type (a JSON write, ``str()``) is
    a plain key, which gives no Approve for me.
    """

    people: tuple[str, ...]
    clean: bool
    #: Set on a running turn's send (``_turn_creator_sent``) when the only text that ended
    #: the turn's chat mode (``_turn_foreign_steered``) was this creator's own steer.
    steered: bool = False

    def __new__(cls, key: str, people: tuple[str, ...] = (), clean: bool = False) -> CreatorSend:
        sent = super().__new__(cls, key)
        sent.people = tuple(people)
        sent.clean = clean
        return sent


def creator_turn_holds(creator: Any) -> bool:
    """Whether *creator*'s running turn may hand Approve for me on: it holds the owner's
    turn rights (``deny_override.turn_is_owners``) and no outside text was steered in."""
    from kiro_crew.dashboard.deny_override import turn_is_owners

    return (
        getattr(creator, "running", False)
        and turn_is_owners(creator)
        and getattr(creator, "_turn_foreign_steered", False) is not True
    )


class CreatorTurn(NamedTuple):
    """What a creator's running turn hands on, read when its request arrives
    (:func:`entry_turn`): the people whose words it ran, and who a birth grant is
    audited under (:func:`_birth_caller`)."""

    people: tuple[str, ...]
    caller: str


def entry_turn(state: Any, caller_session_key: str) -> CreatorTurn | None:
    """The :class:`CreatorTurn` of the caller's running turn when it may hand Approve for
    me on (:func:`creator_turn_holds`), else None. Read only where a request arrives, before
    its first await, so a later turn of the caller's never answers for the one that wrote
    the request; a create, fork, revive or send given no such snapshot hands nothing on.
    Never raises."""
    try:
        from kiro_crew.dashboard.session_control_parts.caller_access import caller_slot_key
        from kiro_crew.shared_crew.turn_sender import of_turn

        key = caller_slot_key(state, caller_session_key) if caller_session_key else ""
        caller = state._slots.get(key) if key else None
        if caller is not None and creator_turn_holds(caller):
            return CreatorTurn(of_turn(caller), _birth_caller(caller))
    except Exception:  # noqa: BLE001 -- unreadable: nothing is handed on
        logger.debug("Could not read the sender's turn", exc_info=True)
    return None


def live_sender(caller_key: str, turn: CreatorTurn | None, *, clean: bool = False) -> str:
    """*caller_key*, as a :class:`CreatorSend` when the turn that wrote the send may hand
    Approve for me on (*turn*, from :func:`entry_turn`); *clean* is
    :attr:`CreatorSend.clean`."""
    if caller_key and turn is not None:
        return CreatorSend(caller_key, turn.people, clean)
    return caller_key


def batch_sender(senders: Iterable[object]) -> str:
    """The one sender of a drained batch: a :class:`CreatorSend` only when every entry's is.

    Empty when they name two, when one names none, or when the batch mixes plain sends with
    a :class:`CreatorSend` that arrived unvouched.
    """
    found = [s if isinstance(s, str) else "" for s in senders]
    if not found or len(set(found)) != 1 or not found[0]:
        return ""
    sends = [s for s in found if isinstance(s, CreatorSend)]
    if len(sends) != len(found):
        if sends:
            logger.debug("A batch mixes sends of %s with and without its owner turn", found[0])
        # A plain key gives no Approve for me. It vouches for the wake mark as a plain send
        # does only when no send in the batch arrived unvouched.
        return str(found[0]) if all(send.clean for send in sends) else ""
    people: tuple[str, ...] = ()
    for send in sends:
        people += tuple(p for p in send.people if p not in people)
    return CreatorSend(found[0], people, all(send.clean for send in sends))


def note_turn_sender(slot: Any, vouched_sender: str) -> None:
    """At a turn's start: the creator's send the turn runs (``_turn_creator_sent``).

    The creation edge is checked here, once a turn (``approval_inheritance._verified_child``),
    not at every tool verdict: a send from a sender the gateway did not record as *slot*'s
    creator gives nothing.
    """
    from kiro_crew.dashboard.approval_inheritance import _verified_child

    if vouched_sender and not isinstance(vouched_sender, CreatorSend):
        logger.debug("A turn of %s runs a send with no owner turn behind it", slot.key)
    verified = isinstance(vouched_sender, CreatorSend) and _verified_child(
        slot, str(vouched_sender), point=True
    )
    slot._turn_creator_sent = vouched_sender if verified else None


def note_steer(
    slot: Any,
    sender_key: str,
    *,
    teammate: bool = False,
    foreign_before: bool = True,
    outside_text: bool = False,
) -> None:
    """Text that is not the owner's steered into *slot*'s running turn.

    Only the same creator's send from a turn that held the owner's turn rights keeps the
    turn's creator send, and so does an admitted Shared Crew teammate's text in a session
    (*teammate*), which has the owner's turn rights there; their admission is asked again
    at each call (``deny_override.contributors_admitted``). Any other text ends it.

    A creator's own steer proves itself for Approve for me: when it alone ended the turn's
    chat mode (*foreign_before* False: the turn was not foreign-steered before it), as a
    teammate-written creator's steer does under the Shared Crew preview, the creator send
    still counts (:func:`creator_turn_passes`). Its wake mark stays as the steer left it.
    A steer of text from outside the crew (*outside_text*) ends it, whoever's key sent
    it and whatever an earlier steer proved.
    """
    if teammate:
        return
    if outside_text:
        slot._turn_creator_sent = None
        return
    held = getattr(slot, "_turn_creator_sent", None)
    if isinstance(sender_key, CreatorSend) and isinstance(held, CreatorSend):
        if str(held) == str(sender_key):
            kept = batch_sender((held, sender_key))
            if isinstance(kept, CreatorSend):
                kept.steered = held.steered or not foreign_before
            slot._turn_creator_sent = kept
            return
    slot._turn_creator_sent = None


def steer_proved(slot: Any, sender_key: object) -> bool:
    """Whether a steer *sender_key* sent, which the turn ended before taking, is the
    creator's send whose own steer alone ended the turn's chat mode (``steered``): no
    other text did, or :func:`note_steer` would have ended the turn's creator send."""
    held = getattr(slot, "_turn_creator_sent", None)
    return (
        isinstance(sender_key, CreatorSend)
        and isinstance(held, CreatorSend)
        and held.steered
        and str(held) == str(sender_key)
    )


def hands_on(state: Any, creator: Any) -> bool:
    """Whether *creator* holds Approve for me it may hand to its workers.

    Its key is set, it is not a Bot's slot, and it passes every ``owner_allows`` check but
    its running turn's (a slot the owner drives, no Trust, Reads, trust scope or YOLO, no
    governance profile, no card turn, and an inherited key whose creators still hold it).
    Never raises.
    """
    try:
        from kiro_crew.dashboard.approve_for_me import owner_allows
        from kiro_crew.dashboard.background_tasks import is_bot_slot

        if creator is None or is_bot_slot(creator):
            return False
        return owner_allows(state, effective_session_key(creator), static_only=True)
    except Exception:  # noqa: BLE001 -- unreadable hands nothing on
        logger.warning("Could not tell whether a creator holds Approve for me", exc_info=True)
        return False


def inherited_key_holds(state: Any, slot: Any) -> bool:
    """Whether *slot*'s Approve for me key may count: its own pick, or one inherited from
    creators that each still hold the mode. Never raises.

    A worker's inherited key is never more than its creator holds, whichever way the
    creator's mode ended (a pick, YOLO, a policy, a governance profile, a closed chat).
    """
    try:
        from kiro_crew.dashboard.approve_for_me import owner_allows
        from kiro_crew.dashboard.background_tasks import is_bot_slot

        seen = {id(slot)}
        node = slot
        while getattr(node, "_posture_inherited", False) is True:
            creator = state._slots.get(str(getattr(node, "_created_by", "") or ""))
            if creator is None or id(creator) in seen or is_bot_slot(creator):
                return False
            seen.add(id(creator))
            key = effective_session_key(creator)
            if not owner_allows(state, key, static_only=True, lineage=False):
                return False
            node = creator
        return True
    except Exception:  # noqa: BLE001 -- unreadable counts nothing
        logger.warning("Could not read an inherited Approve for me", exc_info=True)
        return False


def _takes_it(child: Any) -> bool:
    """Whether *child*, marked inherited, may take Approve for me from its creator."""
    from kiro_crew.dashboard.approve_for_me import offered_on
    from kiro_crew.dashboard.background_tasks import is_bot_slot

    return (
        getattr(child, "_posture_inherited", False) is True
        and offered_on(child)
        and not is_bot_slot(child)
    )


def _backend_takes_it(child: Any, config: Any) -> bool:
    """Whether the harness *child*'s first start selects can hold Approve for me."""
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_APPROVE_FOR_ME
    from kiro_crew.agent_sdk.kas_approve_for_me import engine_supported
    from kiro_crew.dashboard.chat_handlers import configured_backend_for_session

    backend = configured_backend_for_session(effective_session_key(child), config)
    return engine_supported() and backend in ACP_BACKENDS_APPROVE_FOR_ME


def inherit_at_birth(
    state: Any,
    child: Any,
    creator: Any,
    config: Any,
    turn: CreatorTurn | None,
    *,
    audit: bool = True,
) -> bool:
    """Give a just-made *child*, before any process starts for it, its creator's Approve
    for me. *config* is the one the create selected the child's harness under, and *turn*
    the creator's turn when the request arrived (:func:`entry_turn`). Returns whether it
    did. *audit* False leaves the audit row to the caller (:func:`audit_birth`), once the
    birth commits. Never raises."""
    try:
        from kiro_crew.dashboard.approve_for_me import profile_binds
        from kiro_crew.shared_crew.turn_sender import rights_hold

        if (
            _takes_it(child)
            and not (child._trust or child._trust_reads)
            and creator is not None
            and turn is not None
            # Every teammate whose words the creator's turn ran is still admitted now.
            and rights_hold(turn.people)
            and hands_on(state, creator)
            and _backend_takes_it(child, config)
            # A governance profile bound to it holds it off at every verdict anyway.
            and not profile_binds(effective_session_key(child), getattr(child, "agent", "") or "")
            # A start already on its way read the switch off: it takes the mode at the
            # next pick, as a busy worker does.
            and not busy(state, child)
            and state.sessions.get_provider(effective_session_key(child)) is None
        ):
            from kiro_crew.dashboard.approve_for_me import approve_for_me_keys

            approve_for_me_keys(state).add(effective_session_key(child))
            if audit:
                _audit_raise(turn.caller, child, creator)
            return True
    except Exception:  # noqa: BLE001 -- the child starts with it off
        logger.warning("Could not hand Approve for me to a new worker", exc_info=True)
    return False


def grant_birth(state: Any, child: Any, creator_key: str, config: Any, turn: Any) -> None:
    """:func:`inherit_at_birth` for a created *child* whose birth committed, once, while it
    is still the chat its key names (one closed during the write takes nothing)."""
    if state._slots.get(child.key) is child:
        inherit_at_birth(state, child, state.get_slot(creator_key), config, turn)


def _birth_caller(creator: Any) -> str:
    """Who handed a new worker Approve for me: a Shared Crew teammate whose own turn in
    *creator* made it, under their own name, else the owner's label."""
    who = getattr(creator, "_turn_teammate_who", ()) if creator is not None else ()
    if getattr(creator, "_turn_teammate_sent", False) is True and who:
        return ":".join((_BIRTH_CALLER, ",".join(str(w) for w in who)))
    return _BIRTH_CALLER


def audit_birth(child: Any, creator_key: str, turn: CreatorTurn | None) -> None:
    """The audit row of an Approve for me :func:`inherit_at_birth` gave under *turn*, once
    it commits."""
    caller = turn.caller if turn is not None else _BIRTH_CALLER
    _audit_raise(caller, child, SimpleNamespace(key=creator_key))


def forget_birth(state: Any, children: Iterable[Any]) -> None:
    """Take back the keys :func:`inherit_at_birth` gave *children* that were never
    published."""
    from kiro_crew.dashboard.approve_for_me import approve_for_me_keys

    for child in children:
        approve_for_me_keys(state).discard(effective_session_key(child))


def walk_keys(state: Any, root: Any, *, root_carries: bool = True) -> frozenset[str]:
    """The keys a walk below *root* reads: *root*'s only while it may hand the mode on."""
    from kiro_crew.dashboard.approve_for_me import approve_for_me_keys

    keys = set(approve_for_me_keys(state))
    if not (root_carries and hands_on(state, root)):
        keys.discard(effective_session_key(root))
    return frozenset(keys)


def drop_key(state: Any, worker: Any) -> bool:
    """Take *worker*'s Approve for me out, for a walk that lowers it. Returns whether its
    key went, so its idle session restarts (:func:`restart_soon`)."""
    from kiro_crew.dashboard.approve_for_me import approve_for_me_keys

    keys = approve_for_me_keys(state)
    key = effective_session_key(worker)
    if key not in keys:
        return False
    keys.discard(key)
    return True


def lower_descendants(state: Any, roots: Iterable[Any], caller: str = _BIRTH_CALLER) -> list[Any]:
    """Take Approve for me out of the inheriting workers below *roots*, whose own Approve
    for me just ended, audited as *caller*. Returns the workers whose key went, for their
    idle restart.

    It follows every recorded creation edge, as a lowering does, and stops at a worker
    whose own mode a person set. Never raises: an inherited key whose creator lost the
    mode counts for nothing anyway (:func:`inherited_key_holds`).
    """
    roots = list(roots)
    try:
        lowered = _lower_descendants(state, roots)
    except Exception:  # noqa: BLE001 -- the keys left count for nothing
        logger.warning("Could not take Approve for me from the workers", exc_info=True)
        return []
    if lowered:
        _audit_lowered(caller, lowered, roots)
    return lowered


def creator_closed(state: Any, slot: Any) -> None:
    """*slot*'s chat closed for good: the inheriting workers below it lose the Approve for
    me it handed them, as when its mode ends (:func:`lower_descendants`). Their keys go
    now; their idle sessions restart after. Never raises."""
    try:
        lowered = lower_descendants(state, [slot])
        if lowered:
            # The close was already published: the workers' pickers read their keys now.
            state.push_slots_update()
        restart_soon(state, lowered)
    except Exception:  # noqa: BLE001 -- the keys left count for nothing
        logger.warning("Could not take Approve for me from a closed chat's workers", exc_info=True)


def _audit_lowered(caller: str, lowered: list[Any], roots: list[Any]) -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=caller,
            operation="mode_change:inherited",
            outcome="changed",
            resources=",".join(f"{w.key}=normal" for w in lowered)
            + "|from:"
            + ",".join(str(r.key) for r in roots),
        )
    except Exception:  # noqa: BLE001 -- the lowering stands; the audit failure is logged
        logger.warning("SEL audit failed for an inherited Approve for me", exc_info=True)


def _lower_descendants(state: Any, roots: Iterable[Any]) -> list[Any]:
    from kiro_crew.dashboard.approve_for_me import approve_for_me_keys

    keys = approve_for_me_keys(state)
    by_creator: dict[str, list[Any]] = {}
    for slot in list(state._slots.values()):
        creator = str(getattr(slot, "_created_by", "") or "")
        if creator:
            by_creator.setdefault(creator, []).append(slot)
    lowered: list[Any] = []
    seen: set[int] = set()
    frontier = [str(root.key) for root in roots]
    while frontier:
        for child in by_creator.get(frontier.pop(), []):
            if id(child) in seen or getattr(child, "_posture_inherited", False) is not True:
                continue
            seen.add(id(child))
            key = effective_session_key(child)
            if key in keys:
                keys.discard(key)
                lowered.append(child)
            frontier.append(str(child.key))
    return lowered


def busy(state: Any, slot: Any) -> bool:
    """Whether a turn holds *slot*'s session, so no restart may end it now."""
    from kiro_crew.dashboard.chat_handlers import _switch_target_busy

    key = effective_session_key(slot)
    return bool(_switch_target_busy(state, slot, key, state.sessions.get_provider(key)))


async def _restart(state: Any, slot: Any) -> bool:
    from kiro_crew.dashboard.chat_handlers import _restart_for_approve_for_me

    return bool(await _restart_for_approve_for_me(state, slot, effective_session_key(slot)))


def _audit_raise(caller: str, worker: Any, root: Any) -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=caller,
            operation="mode_change:inherited",
            outcome="changed",
            resources=f"{worker.key}=approve_for_me|from:{root.key}",
        )
    except Exception:  # noqa: BLE001 -- the raise stands; the audit failure is logged
        logger.warning("SEL audit failed for an inherited Approve for me", exc_info=True)


def _still_raises(state: Any, worker: Any, root: Any) -> bool:
    """Whether the raise of *worker* from *root* still stands: both live, the worker still
    following on Normal and idle, its key not yet in, and *root* still holding the mode."""
    from kiro_crew.dashboard.approve_for_me import approve_for_me_keys

    return (
        state._slots.get(worker.key) is worker
        and state._slots.get(root.key) is root
        and _takes_it(worker)
        and not (worker._trust or worker._trust_reads)
        and effective_session_key(worker) not in approve_for_me_keys(state)
        and not busy(state, worker)
        and hands_on(state, root)
        # Every creator above it holds the mode now, its own included: a worker raised
        # earlier in this run, or one that held it already.
        and inherited_key_holds(state, worker)
    )


async def raise_idle(
    state: Any, worker: Any, root: Any, caller: str, *, cleared: bool = False
) -> None:
    """Give the idle *worker* the Approve for me *root* hands it, through its restart.

    The walk already put it on Normal. The key goes in only once the harness, policy and
    profiles allow it and nothing changed meanwhile, and stays only when the restart ran:
    a turn that started first, or a restart that raised, leaves it on Normal until the
    conductor's next pick. Every change it makes, or that the walk made for it (*cleared*:
    the walk took its Trust or Reads), gets one ``mode_change:inherited`` row. Never raises.
    """
    from kiro_crew.dashboard.mode_scope import approve_for_me_applies
    from kiro_crew.llm_helpers_parts.model_fallback import slot_switch_session_lock

    try:
        applies = await approve_for_me_applies(state, worker)
    except Exception:  # noqa: BLE001 -- unreadable: it stays on Normal
        logger.warning("Could not tell whether a worker can hold Approve for me", exc_info=True)
        applies = False
    # The two locks a pick on the worker takes, in the same order
    # (``api_chat_slot_approve_for_me``): a person's pick there waits for this raise to
    # land or not, then decides from what it left.
    async with worker._lock, slot_switch_session_lock(effective_session_key(worker)):
        await _raise_locked(state, worker, root, caller, applies, cleared)


async def _raise_locked(
    state: Any, worker: Any, root: Any, caller: str, applies: bool, cleared: bool
) -> None:
    from kiro_crew.dashboard.approve_for_me import approve_for_me_keys

    if not _still_raises(state, worker, root):
        # A newer change decides; what the walk already took is still a change.
        if cleared:
            _audit_lowered(caller, [worker], [root])
        return
    from kiro_crew.dashboard.approve_for_me import applies_now

    # Asked again under the locks: a policy or a profile can bind it during the awaits.
    if not (applies and applies_now(worker)):
        if cleared:  # a worker already on Normal changed nothing
            _audit_lowered(caller, [worker], [root])
        return
    keys = approve_for_me_keys(state)
    key = effective_session_key(worker)
    keys.add(key)
    restarted = False
    try:
        restarted = await _restart(state, worker)
    except Exception:  # noqa: BLE001 -- it stays on Normal
        logger.warning("Could not restart a worker for Approve for me", exc_info=True)
    if key not in keys:
        return  # a lowering took it meanwhile, and audited it
    if not restarted or not inherited_key_holds(state, worker):
        # No key without the restart that turns the engine's switch on, nor once a
        # creator above it lost the mode meanwhile (its lowering decides).
        keys.discard(key)
        if cleared:
            _audit_lowered(caller, [worker], [root])
        return
    # Under the latest walk from *root*: a later pick that ended in the same state caused it.
    _audit_raise(getattr(root, "_approve_for_me_walk_caller", "") or caller, worker, root)
    state.push_slots_update()


def _spawn(state: Any, work: Any) -> asyncio.Task[Any] | None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        work.close()
        return None
    task = loop.create_task(work)
    tasks = getattr(state, _TASKS_ATTR, None)
    if not isinstance(tasks, set):
        tasks = set()
        setattr(state, _TASKS_ATTR, tasks)
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return task


async def _restart_all(
    state: Any,
    lowered: Collection[Any],
    raised: Collection[Any],
    root: Any,
    caller: str,
    cleared: Collection[str],
) -> None:
    for slot in lowered:
        try:
            await _restart(state, slot)
        except Exception:
            logger.warning("Could not restart a worker that left Approve for me", exc_info=True)
    # Creators first (the walk's order): a worker takes the mode only while every creator
    # above it holds it (:func:`_still_raises`), so nothing below a creator that did not
    # take it moves, as in the walk.
    for worker in raised:
        await raise_idle(state, worker, root, caller, cleared=worker.key in cleared)


def restart_soon(
    state: Any,
    lowered: Collection[Any] = (),
    raised: Collection[Any] = (),
    root: Any = None,
    caller: str = _BIRTH_CALLER,
    cleared: Collection[str] = (),
) -> None:
    """Restart the idle *lowered* workers, then raise each *raised* one (:func:`raise_idle`),
    in a task. *cleared* names the raised workers whose Trust or Reads the walk took."""
    if lowered or raised:
        _spawn(
            state,
            _restart_all(state, tuple(lowered), tuple(raised), root, caller, frozenset(cleared)),
        )


def tasks_of(state: Any) -> set[asyncio.Task[Any]]:
    """The restart tasks still running on *state*."""
    tasks = getattr(state, _TASKS_ATTR, None)
    return {task for task in tasks if not task.done()} if isinstance(tasks, set) else set()


def creator_turn_passes(state: Any, slot: Any) -> bool:
    """Whether *slot*'s running turn keeps Approve for me as its verified creator's send.

    The turn runs a :class:`CreatorSend` (``_turn_creator_sent``, never set for a turn
    whose opening text is outside the owner's crew), no channel text or foreign steer
    entered it, every teammate whose words
    it or the creator's turn ran is still admitted, and a gateway-authored record says the
    creator, which still holds the mode (:func:`hands_on`), created *slot*. Never raises.
    """
    try:
        from kiro_crew.dashboard.deny_override import contributors_admitted
        from kiro_crew.shared_crew.turn_sender import rights_hold

        sent = getattr(slot, "_turn_creator_sent", None)
        if not isinstance(sent, CreatorSend):
            return False
        if any(
            getattr(slot, name, False)
            for name in ("_turn_channel_origin", "_turn_channel_narrowed", "_turn_run_from_channel")
        ):
            return False
        if getattr(slot, "_turn_foreign_steered", False) and not sent.steered:
            return False
        if not contributors_admitted(slot) or not rights_hold(sent.people):
            return False
        creator = state._slots.get(str(sent))
        # The creation edge was checked when the turn opened (:func:`note_turn_sender`).
        if creator is None or creator is slot or str(getattr(slot, "linked_session_key", "")):
            return False
        return hands_on(state, creator)
    except Exception:  # noqa: BLE001 -- unreadable keeps nothing on
        logger.warning("Could not read a worker turn's creator send", exc_info=True)
        return False
