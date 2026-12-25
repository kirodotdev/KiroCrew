"""The Runtime Fabric's half of ``session_create`` and ``session_fork``. Loads only on.

Main's create and fork keep their own lines; each reads the switch once and calls in
here only when it is on:

- the creating edge is written BEFORE the birth record, both in one unit a cancel
  waits for (:func:`birth_and_edge`), so no transcript names a creator the crew log
  cannot confirm after a crash;
- a minted child whose creator has no session id reports its edge as not recorded
  (:func:`record_spawn`), and between the creator's turns the id the session map
  holds names its log (:func:`creator_sid_at_mint`);
- the create-rate window is waited out instead of refused, and a create that opens
  the worker of an open, unbound item on the caller's own work ledger is not counted
  (:func:`spend_create_rate`, :func:`release_ledger_exempt`);
- the live and per-creator caps judge the backend the child runs on (:func:`caps`).
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any

from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.dashboard import session_control as _control
from kiro_crew.dashboard.chat_utils import effective_session_key, run_to_completion
from kiro_crew.dashboard.session_control import SessionControlError, caller_slot_key
from kiro_crew.validation import MAX_ACP_SESSION_ID_LEN

# The original module's logger name, which log filters and caplog assertions key on.
logger = logging.getLogger("kiro_crew.dashboard.session_control")

# The children a creating edge was written for, landed or still queued, for :func:`withdrawn`.
_EDGE_WRITTEN: "weakref.WeakSet[Any]" = weakref.WeakSet()


async def birth_and_edge(
    birth: Callable[[], Awaitable[Any]], edge: Callable[[], Awaitable[Any]]
) -> Any:
    """Await *edge*, then *birth*, as one unit: a cancel waits for both. Returns *edge*'s
    answer."""

    async def _both() -> Any:
        landed = await edge()
        await birth()
        return landed

    return await run_to_completion(_both())


def creator_sid_at_mint(state: Any, creator: Any) -> str:
    """The ACP session id whose crew log holds the edge for a child *creator* mints.

    The live handle's id while *creator*'s turn runs. Between its turns the handle is
    dropped (``_turn_release_handles``) while its session and log stay, so a create the
    gateway runs for it then (a batch dispatch's starts) takes the id the session map
    holds for the key its turns run on: the same log, read off the same authorized slot,
    not off anything a caller passes. ``""`` when neither names one. An id past
    ``MAX_ACP_SESSION_ID_LEN`` is dropped, not truncated, as every store of one is.
    """
    sid = crew_log_emit.session_id_of(getattr(creator, "_acp_client", None))
    if not sid:
        try:
            mapped = state.sessions.mapped_sid(effective_session_key(creator))
        except Exception:  # noqa: BLE001 - an unreadable map names no log
            logger.debug("spawn edge: no mapped sid for %s", getattr(creator, "key", ""))
            mapped = ""
        sid = mapped if isinstance(mapped, str) else ""
    return sid if len(sid) <= MAX_ACP_SESSION_ID_LEN else ""


async def record_spawn(caller_key: str, child: Any) -> bool:
    """``spawn_edge._record_spawn``, except that a minted child whose creator has no
    session id answers ``False``: nothing durable vouches for it after a restart."""
    if (
        bool(getattr(child, "_lineage_minted", False))
        and not str(getattr(child, "_created_by_sid", "") or "")
        and str(getattr(child, "key", "") or "")
        and str(getattr(child, "_created_by", "") or "") == caller_key
        and caller_key
    ):
        return False
    # Read on the facade per call, as ``ready_worker`` reads it with the switch off: this
    # module is imported lazily, so a name bound at import could be a replacement for good.
    return await _control._record_spawn(caller_key, child)


def cap_refusal(
    state: Any, caller_key: str, arrive: Any, ceiling: int, *, built: bool = False
) -> "tuple[str, str] | None":
    """``(reason, code)`` of the live or per-creator cap that refuses, or ``None``. Both
    are judged inside *arrive* (the backend the session runs on), against the ceiling in
    force for *ceiling*; *built*: the session is already counted (strictly over)."""
    from kiro_crew.dashboard.state import creator_slot_cap_refusal, live_slot_cap

    with arrive:
        live, cap = state.live_slot_count(), live_slot_cap(ceiling)
        if live > cap or (live == cap and not built):
            return f"slot cap reached ({cap})", "slot_cap_reached"
        if (cap_reason := creator_slot_cap_refusal(state, caller_key)) is not None:
            return cap_reason, "creator_slot_cap_reached"
    return None


def caps(state: Any, caller_key: str, arrive: Any, ceiling: int) -> None:
    """Raise :func:`cap_refusal`'s 409, for a session not yet counted."""
    if (refusal := cap_refusal(state, caller_key, arrive, ceiling)) is not None:
        raise SessionControlError(refusal[0], code=refusal[1], status=409)


#: ``(caller, item)`` pairs whose create was already exempted from the rate window,
#: so one unbound item exempts one create. Bounded: oldest dropped past the cap.
_LEDGER_EXEMPT_USED: "dict[tuple[str, str], None]" = {}
_LEDGER_EXEMPT_CAP = 4096
#: The pair the create running in this context took the exemption for, if it did.
#: shortcut: a create refused before it spends the window (a bad title) after an
#: exempt create of the same item in the same context gives that one back.
_EXEMPT_TAKEN: "ContextVar[tuple[str, str] | None]" = ContextVar("_EXEMPT_TAKEN", default=None)
#: ``(caller, time)`` of the window place the create running in this context spent,
#: until it passes the rate guard where main spends it (:func:`keep_spent_place`).
_SPENT_AT: "ContextVar[tuple[str, float] | None]" = ContextVar("_SPENT_AT", default=None)


async def _ledger_dispatch_exempt(caller_key: str, item_id: str) -> bool:
    """Whether this create opens the worker of an open, unbound item the caller owns.

    Read from the caller's OWN ledger, never from the request: an id naming no
    such item, a closed one, one already bound, or one that exempted a create
    before, is counted against the window like any other create.
    """
    if not item_id or not isinstance(item_id, str):
        return False
    from kiro_crew import session_ledger, work_ledger

    pair = (caller_key, item_id)
    if pair in _LEDGER_EXEMPT_USED:
        return False
    conductor = session_ledger.ledger_key(caller_key)
    try:
        item = await asyncio.to_thread(work_ledger.read_work_item, conductor, item_id)
    except Exception:  # noqa: BLE001 -- an unreadable ledger only loses the exemption
        return False
    if item is None or item.is_terminal or item.worker_session_key:
        return False
    if pair in _LEDGER_EXEMPT_USED:
        return False  # a concurrent create took it while this read ran
    _LEDGER_EXEMPT_USED[pair] = None
    while len(_LEDGER_EXEMPT_USED) > _LEDGER_EXEMPT_CAP:
        _LEDGER_EXEMPT_USED.pop(next(iter(_LEDGER_EXEMPT_USED)))
    return True


def release_ledger_exempt(state: Any, caller_session_key: str, item_id: str) -> None:
    """Give back the exemption a create that was refused or failed took itself.

    The exemption is taken when the rate window is spent, before the cap checks,
    so a create a cap refused would otherwise use it up and its retry would wait
    in the window like any other create. Called by each caller of
    ``create_session`` that passes a ``ledger_item_id``, on its refusal.

    With an empty ``item_id`` it gives back the pair this context's create took.
    That rests on one create per task, which the route gives (one task per
    request); a caller that runs two creates in one task passes the id.

    It also gives back the window place a create refused before the rate guard
    spent: main spends one only there. shortcut: only the route and a batch start
    call this; a workflow's ``open_session`` refused that early still spends one.
    """
    rate_key = caller_slot_key(state, caller_session_key)
    taken = _EXEMPT_TAKEN.get()  # an empty ``item_id`` names whatever this create took
    if rate_key and taken and taken[0] == rate_key and item_id in ("", taken[1]):
        _EXEMPT_TAKEN.set(None)
        _LEDGER_EXEMPT_USED.pop(taken, None)
    spent = _SPENT_AT.get()  # under the key it was taken under: a closed tab resolves none
    if spent:
        from kiro_crew.dashboard.create_rate_limit import SESSION_CREATE, _buckets, _lock

        _SPENT_AT.set(None)
        with _lock:
            bucket = _buckets.get((SESSION_CREATE, spent[0]))
            if bucket and spent[1] in bucket:
                bucket.remove(spent[1])


def keep_spent_place() -> None:
    """The create reached the rate guard, where main spends its place: from here a
    refusal keeps it spent, as on main."""
    _SPENT_AT.set(None)


def wait_as_a_tool_call() -> None:
    """Bound this request's wait for the create window to what its tool call lives."""
    from kiro_crew.dashboard import create_rate_limit_fabric as rlf

    rlf.WAIT_AT_MOST.set(rlf.TOOL_CALL_WAIT_SECS)


async def spend_create_rate(
    state: Any, caller_session_key: str, ledger_item_id: str, dry_run: bool
) -> bool:
    """Spend one session create of the caller's window, waiting for room.

    Called before the create's warm-up, so the wait cannot sit between it and the
    synchronous gates. A create for an open, unbound item on the caller's own work
    ledger (``work_dispatch``) is not counted, once per item. The ledger's open-item
    cap is lifted by default where chats share, so it does not bound a dispatch loop;
    what does is the ``work_dispatch`` approval (one per call), the agent budget on
    the turns those sessions run, and the host. Under Trust or auto-approve that
    approval asks no one, so the agent budget and the host are what bound it there.
    A dry run spends nothing and answers for the create it previews. False when the
    caller cannot be identified, or when the room would come later than a
    ``session_create`` call can wait (:func:`wait_as_a_tool_call`): the create is then
    refused ``create_rate_limited``.
    """
    from kiro_crew.dashboard import create_rate_limit_fabric as rlf
    from kiro_crew.dashboard.create_rate_limit import SESSION_CREATE, wait_for_create

    _EXEMPT_TAKEN.set(None)
    _SPENT_AT.set(None)
    rate_key = caller_slot_key(state, caller_session_key)
    if not rate_key:
        return False
    if dry_run:  # an item's exemption is judged when its create takes it
        return bool(ledger_item_id) or rlf.place_in_time(SESSION_CREATE, rate_key)
    if await _ledger_dispatch_exempt(rate_key, ledger_item_id):
        _EXEMPT_TAKEN.set((rate_key, ledger_item_id))
        return True
    rlf.TOOK.set(None)
    if not await wait_for_create(SESSION_CREATE, rate_key):
        return False
    if (took := rlf.TOOK.get()) is not None:  # only a place this call appended
        _SPENT_AT.set((rate_key, took))
    return True


def birth_refusals(
    caller_history_key: str,
    caller_execution: Any,
    child_execution: Any,
    session_key: str,
    native_context: bool,
    log: Any,
) -> None:
    """The refusals main's ``create_session._persist_birth`` raises before it writes,
    asked once more before the creating edge so they rarely leave an edge behind.

    shortcut: a copy of main's first lines of ``_persist_birth``, which
    still asks them itself; keep the two equal until the fabric's edge-first order
    becomes main's.
    """
    from kiro_crew.dashboard import session_control as sc

    if sc.read_session_execution(caller_history_key) != caller_execution:
        raise SessionControlError(
            "caller execution context changed during creation",
            code="caller_memory_changed",
        )
    if child_execution.member_id is not None and sc.read_session_execution(session_key) is None:
        if native_context or log.has_messages(session_key):
            from kiro_crew.memory_stores import UnknownMemoryStore

            raise UnknownMemoryStore("Existing session context requires a new conversation")


async def checked_edge(check: Callable[[], None], caller_key: str, child: Any) -> bool:
    """The creating edge of a create, after the birth's own refusals (*check*, off the
    loop), so they rarely leave an edge behind. A ready worker's edge is written when a
    create takes it (``ready_worker.take``)."""
    from kiro_crew.dashboard.chat_utils import drained_to_thread
    from kiro_crew.dashboard.ready_worker import edge_waits_for_take

    await drained_to_thread(check)
    if edge_waits_for_take():
        return False
    _EDGE_WRITTEN.add(child)
    return await record_spawn(caller_key, child)


def withdrawn(child: Any) -> None:
    """A create retracted *child*: :func:`take_back_edge`, and log it."""
    if child in _EDGE_WRITTEN:
        logger.warning("create_session: %s withdrawn after its edge", child.key)
        take_back_edge(child)


def take_back_edge(child: Any) -> None:
    """Take back the creating edge of a *child* that never became a session, if written.

    A second ``session/spawned`` marked ``withdrawn`` goes to the creator's log behind the
    first, so the session tree and the creator's workers panel drop the child, after a
    restart too. Queued, not waited for: the caller is already answering a failure. A
    follow-on job, which the writer never refuses for memory: a lost one leaves the child.
    """
    if child not in _EDGE_WRITTEN:
        return
    _EDGE_WRITTEN.discard(child)
    creator_sid = str(getattr(child, "_created_by_sid", "") or "")
    child_slot = child.key

    def write() -> None:
        from kiro_crew.crew_log.spawn_eviction_fabric import withdraw_spawned

        if (log := crew_log_emit._handle(creator_sid)) is None:
            return
        entry = log.append("session/spawned", data, src="gateway")
        crew_log_emit._note_eager(entry, "session/spawned", creator_sid, data)
        withdraw_spawned(creator_sid, child_slot)

    if creator_sid and crew_log_emit.enabled():
        from kiro_crew.crew_log.writer import WriteJob

        data = {"child": {"slot": child_slot}, "withdrawn": True}
        crew_log_emit._hand_over(creator_sid, WriteJob.follow_on(write, "withdrawing a spawn"))


async def fork_edge(landed: list[bool], caller_key: str, child: Any) -> bool:
    """A fork's creating edge, awaited right before its birth save (``fork_slot``'s
    ``before_birth``); its answer is appended to *landed* and returned."""
    _EDGE_WRITTEN.add(child)
    landed.append(await record_spawn(caller_key, child))
    return landed[-1]


async def no_edge() -> bool:
    """The edge of a fork that records none (a person's own fork)."""
    return False


def fork_over_live_cap(state: Any, parent_key: str, backend: Any, ceiling: int) -> bool:
    """Whether a person's fork of *parent_key* is over the live ceiling in force, judged
    for the parent's backend pick, else a Bot's pin."""
    from kiro_crew.dashboard.state import live_slot_cap
    from kiro_crew.worker_mcp_selection import arriving_as_child_of

    with arriving_as_child_of(parent_key, backend):
        return bool(state.live_slot_count() >= live_slot_cap(ceiling))


def refuse_mcp_servers_elsewhere(body: dict[str, Any], has_crew: Callable[[Any], bool]) -> None:
    """Refuse ``mcp_servers`` on a create the hub places on a crew (``crew`` or a
    ``work_item``): it is taken only for a session on this gateway."""
    elsewhere = has_crew(body) or "work_item" in body
    if body.get("mcp_servers") is not None and elsewhere:
        raise SessionControlError(
            "mcp_servers is taken only for a session on this gateway, not with crew",
            code="mcp_servers_with_crew",
        )


def create_asks(body: dict[str, Any]) -> dict[str, Any]:
    """The create route's fields that only the fabric reads: the work item this create
    opens the worker for (``work_dispatch``; the verb checks it on the caller's own
    ledger) and ``mcp_servers`` (typed and checked against the child's spec)."""
    return {
        "ledger_item_id": str(body.get("ledger_item_id") or ""),
        "mcp_servers": body.get("mcp_servers"),
    }


def slot_tree_parent(slot_key: str, *walked: str) -> "tuple[bool, str, dict[str, Any]]":
    """``session_tree._slot_tree_parent`` with the fabric's reading rule: a fold cut only
    of evicted spawns still answers for a chain it holds whole (:func:`tree_reading_known`,
    over *slot_key* and the other slots its caller walks from).

    shortcut: main's body with its ``reading.incomplete`` test swapped;
    keep the two equal until the rule becomes main's.
    """
    try:
        from kiro_crew.crew_log import emit as crew_log_emit

        if not crew_log_emit.enabled():
            return False, "", {}
        from kiro_crew.crew_log.session_tree_projection import projection

        proj = projection()
        if not proj.seeded_for_current_store:
            return False, "", {}
        reading = proj.reading()
        if not tree_reading_known(reading, (slot_key, *walked)):
            return False, "", {}
        nodes = reading.nodes
    except Exception:
        logger.debug("session tree parent could not be resolved", exc_info=True)
        return False, "", {}
    node = nodes.get(slot_key)
    parent = getattr(node, "parent_slot", None) if node is not None else None
    return True, (parent or ""), nodes


def tree_reading_known(reading: Any, walked: "tuple[str, ...]") -> bool:
    """Whether the tree reading answers for every slot in *walked* (the slot itself, and
    the other slots its caller walks from: an adoption's caller, a handoff's receiver).

    Spawns evicted past a cap, or hidden by a record that left while spares were
    evicted, hide only children the fold then holds no node for
    (``TreeReading.spawns_only``, ``spawns_hidden``). A chain that never names such a
    child reads as a whole read would; one that does may continue past it out of sight,
    so it is refused as an incomplete reading is.
    """
    if reading.incomplete and not reading.spawns_only:
        return False
    if reading.incomplete or reading.spawns_hidden:
        return all(_chain_held(key, reading.nodes) for key in walked)
    return True


def _chain_held(slot_key: str, nodes: "dict[str, Any]") -> bool:
    """Whether *slot_key* and every parent up its chain are nodes of the fold. No I/O.

    Stops at a root or a cycle member, and after ``len(nodes)`` steps, the most a chain
    of distinct nodes can take.
    """
    key: str | None = slot_key
    for _ in range(len(nodes) + 1):
        node = nodes.get(key) if key else None
        if node is None:
            return False
        if node.cycle or not node.parent_slot:
            return True
        key = node.parent_slot
    return True
