"""The writes a conductor and its workers make to the work ledger.

A worker's binding to the one open item it holds, and whether it holds one; the
conductor's entry points (``ensure_conductor``, ``apply_conductor_action`` with its goal,
create and item actions);
the worker's (``apply_worker_report``); the brief a worker reads; and the acceptance batch
and update. Each runs its field checks first and holds the locks in the order the facade's
docstring states. :mod:`kiro_crew.work_ledger` binds every name defined here, so each one
reads, imports and patches as ``kiro_crew.work_ledger.<name>``.
"""

from __future__ import annotations

import secrets
from typing import Any, Callable

from kiro_crew import resource_status, work_preview
from kiro_crew.atomic_write import atomic_write
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.session_ledger import _store_name, ledger_key
from kiro_crew.work_ledger_records import (
    BLOCKED_REASONS,
    CODE_ALREADY_BOUND,
    CODE_DEPTH_EXCEEDED,
    CODE_DUPLICATE_ITEM,
    CODE_GOAL_CONCURRENCY_CAP_REACHED,
    CODE_HOST_MEMORY_CRITICAL,
    CODE_INVALID_ACTION,
    CODE_INVALID_STATUS,
    CODE_INVALID_VALUE,
    CODE_ITEM_CAP_EXCEEDED,
    CODE_ITEM_CLOSED,
    CODE_NO_LEDGER,
    CODE_UNKNOWN_ITEM,
    CONDUCTOR_ACTIONS,
    FABRIC_DEFAULT_GOAL_CONCURRENCY_CAP,
    ITEM_STATES,
    LEGACY_GOAL_BASE,
    MAX_DECISION_CHARS,
    MAX_EVENT_TEXT_CHARS,
    MAX_GOAL_CHARS,
    MAX_GOAL_CONCURRENCY_CAP,
    MAX_ITEMS_PER_CONDUCTOR,
    MAX_SUMMARY_CHARS,
    MAX_TITLE_CHARS,
    PAST_DEFAULTS_GOAL_CONCURRENCY_CAP,
    SCHEMA_VERSION,
    TERMINAL_ITEM_STATES,
    UNSHARED_MAX_ITEMS_PER_CONDUCTOR,
    VERDICTS,
    ConductorRecord,
    WorkItem,
    WorkLedgerError,
    _as_str,
    _now_iso,
    _settle_goal_base,
    coerce_guidance,
    logger,
    max_goal_concurrency_cap,
    max_items_per_conductor,
)
from kiro_crew.work_ledger_rules import (
    _require_acceptance,
    _require_artifacts,
    _require_choice,
    _require_count,
    _require_deliverables,
    _require_discussion,
    _require_pr,
    _require_text,
    _require_wake_at,
    _require_wake_time,
    depth_cap_hint,
    is_acceptance_concrete,
    may_conduct,
)
from kiro_crew.work_ledger_store import (
    _CONDUCTOR_FILE,
    _ITEM_ID_RE,
    _KEY_FILE,
    _commit_item_locked,
    _existing_conductor_lock,
    _read_json_record,
    _read_text_or_none,
    _require_item_id,
    _require_record_fits,
    _restore_text,
    _stored_item_ids,
    _write_record,
    binding_lock,
    binding_path,
    conductor_dir,
    conductor_lock,
    item_lock,
    items_dir,
    list_work_items,
    mint_item_id,
    read_conductor,
    read_work_item,
)
from kiro_crew.work_vocab import (
    WORK_ASK_LABEL_CHARS,
    WORK_ASK_MAX_OPTIONS,
    WORK_ASK_OUTCOME_CHARS,
    WORK_ASK_WHAT_CHARS,
    WORK_ASK_WHY_CHARS,
    WORK_REASON_STATUSES,
    merge_deliverables,
    verdict_after_report,
    worker_statuses,
)

# Bindings: one file per worker, replaced whole only by ``bind`` under the worker's
# binding lock, so two conductors cannot both believe they bound it.


def read_binding(worker_slot_key: str, *, strict: bool = False) -> tuple[str, str] | None:
    """The ``(conductor_slot_key, item_id)`` *worker_slot_key* is bound to.

    ``None`` when unbound (answered as ``not_bound``), including a binding that names
    a malformed item id: a worker cannot repair its own binding. With ``strict``, a
    present but unreadable file raises instead, so the bind guard fails closed.
    """
    bound = read_bound_wake(worker_slot_key, strict=strict)
    return bound[:2] if bound is not None else None


def read_bound_wake(worker_slot_key: str, *, strict: bool = False) -> tuple[str, str, str] | None:
    """:func:`read_binding` and the item's wake ref (or ``""``), of one read of the file."""
    raw = _read_json_record(binding_path(worker_slot_key), strict=strict)
    if not isinstance(raw, dict):
        return None
    conductor = _as_str(raw.get("conductor_slot_key"))
    item_id = _as_str(raw.get("item_id"))
    if not conductor or not _ITEM_ID_RE.fullmatch(item_id):
        return None
    return conductor, item_id, _as_str(raw.get("wake_ref"))


def read_binding_wake(worker_slot_key: str, *, strict: bool = False) -> str:
    """The wake ref of the item *worker_slot_key* is bound to, or ``""``."""
    raw = _read_json_record(binding_path(worker_slot_key), strict=strict)
    return _as_str(raw.get("wake_ref")) if isinstance(raw, dict) else ""


def _refuse_if_worker_holds_open_item(worker_slot_key: str) -> None:
    """Refuse a bind that would overwrite a binding whose item is still open.

    A worker has ONE binding file, so a second bind would permanently repoint its
    only report channel away from the first item. A binding is stale, and may be
    replaced, when its item is terminal, its item file is gone, or its item does not
    name this worker back (a bind killed between its binding and item writes).

    FAILS CLOSED on a transient read error: the prior item is not under this lock,
    so an ``OSError`` propagates and the caller retries.

    CALL UNDER THE WORKER'S BINDING LOCK.
    """
    existing = read_binding(worker_slot_key, strict=True)
    if existing is None:
        return
    prior_conductor, prior_item_id = existing
    try:
        prior = read_work_item(prior_conductor, prior_item_id, strict=True)
    except WorkLedgerError:
        return
    if prior is None or prior.is_terminal:
        return
    if prior.worker_session_key != worker_slot_key:
        logger.warning(
            "work ledger: binding for a worker names item %s, which does not name the "
            "worker back; treating the binding as an interrupted bind and replacing it",
            prior_item_id,
        )
        return
    raise WorkLedgerError(
        f"worker is already bound to open item {prior_item_id!r}; close that item "
        "before binding the worker again",
        code=CODE_ALREADY_BOUND,
        field="worker_session_key",
    )


def worker_holds_open_item(slot_key: str) -> bool:
    """Whether *slot_key* is a worker bound to an OPEN item that names it back. BLOCKING.

    For the slot-retention paths (the open-tab restore budget and the idle
    sweep), which must not leave a worker without its tab: the wake gate reads a
    worker with no slot as closed. The key is the slot's own name, resolved by
    the server, never by a caller. Both spellings are asked, because a binding
    is filed under the ledger's folded key. Any read that fails answers True: an
    unknown binding must not cost a worker its tab.
    """
    try:
        for candidate in dict.fromkeys((slot_key, ledger_key(slot_key))):
            binding = read_binding(candidate, strict=True)
            if binding is None:
                continue
            item = read_work_item(*binding, strict=True)
            if item is not None and not item.is_terminal and item.worker_session_key == candidate:
                return True
    except Exception:  # noqa: BLE001 - unreadable binding means keep the tab
        logger.debug("work-ledger binding read failed for %s", slot_key, exc_info=True)
        return True
    return False


def _read_binding_text(worker_slot_key: str) -> str | None:
    """The binding file's bytes-as-text, or ``None`` if absent. For rollback: text
    rather than a parsed record, so what is restored is what was there."""
    try:
        return _read_text_or_none(binding_path(worker_slot_key))
    except OSError:
        return None


def _restore_binding_text(worker_slot_key: str, snapshot: str | None) -> None:
    """Put the binding back as *snapshot* found it. ``None`` means delete. Never
    raises: the caller already holds the error it must surface."""
    _restore_text(binding_path(worker_slot_key), snapshot)


def _write_binding(
    worker_slot_key: str, conductor_slot_key: str, item_id: str, wake_ref: str | None = None
) -> None:
    _write_record(
        binding_path(worker_slot_key),
        {
            "schema": SCHEMA_VERSION,
            "conductor_slot_key": conductor_slot_key,
            "item_id": item_id,
            "worker_slot_key": worker_slot_key,
            "created_at": _now_iso(),
            **({"wake_ref": wake_ref} if wake_ref else {}),
        },
    )


# Conductor writes


def ensure_conductor(
    slot_key: str,
    *,
    goal: str = "",
    depth: int = 0,
    parent_item: str | None = None,
) -> ConductorRecord:
    """Create *slot_key*'s ledger if absent, and return the record either way.

    Idempotent; never overwrites an existing goal, round or depth. A header that is
    present but unreadable is refused ``no_ledger``, not replaced. Use
    ``apply_conductor_action(slot_key, "goal", ...)`` to change the goal.

    *depth* and *parent_item* are server-owned (from :func:`child_depth`, never a
    model). A depth :func:`may_conduct` denies is refused here too, because this is
    also reachable with a depth that did not come through :func:`child_depth`.
    """
    checked_goal = _require_text(goal, MAX_GOAL_CHARS, "goal", required=False)
    checked_depth = _require_count(depth, "depth")
    if not may_conduct(checked_depth):
        raise WorkLedgerError(
            f"depth {checked_depth} may not conduct; {depth_cap_hint()}",
            code=CODE_DEPTH_EXCEEDED,
            field="depth",
        )
    if parent_item is not None:
        _require_item_id(parent_item)
    directory = conductor_dir(slot_key)
    with conductor_lock(slot_key):
        existing = read_conductor(slot_key, strict=True)
        if existing is not None:
            return existing
        # A strict read answers None for torn, empty or oversized content too.
        if (directory / _CONDUCTOR_FILE).exists():
            return _header_under_lock(slot_key, "it was not recreated")
        record = ConductorRecord(
            slot_key=slot_key,
            goal=checked_goal,
            round=0,
            depth=checked_depth,
            parent_item=parent_item,
            created_at=_now_iso(),
            generation=secrets.token_hex(8),
            goal_id=secrets.token_hex(8),
        )
        record.round_started_at = record.created_at
        _write_record(directory / _CONDUCTOR_FILE, record.to_stored_dict())
        try:
            atomic_write(directory / _KEY_FILE, slot_key + "\n", mode=0o600)
        except OSError:
            logger.debug("work ledger: slot_key breadcrumb write failed", exc_info=True)
        return record


def apply_conductor_action(
    slot_key: str,
    action: str,
    *,
    item_id: str | None = None,
    title: Any = None,
    acceptance: Any = None,
    worker_session_key: Any = None,
    decision: Any = None,
    verdict: Any = None,
    state: Any = None,
    goal: Any = None,
    round_number: Any = None,
    fails: Any = None,
    concurrency_cap: Any = None,
    new_goal: Any = None,
    pending_wake_at: Any = None,
    guidance: dict[str, str] | None = None,
    wake_ref: str = "",
) -> dict[str, Any]:
    """Write the fields the CONDUCTOR owns, and append the one event that explains it.

    Never writes the worker's fields (``status``, ``summary``, ``artifacts``, ``pr``,
    ``last_report_at``); only :func:`apply_worker_report` does. Each sits behind its
    own tool, so ownership is enforced by which function a caller can reach.

    Actions and their fields:

    ``create``  ``title``, ``acceptance``, optional ``round_number`` — mints an id;
                ``guidance`` is the server's own ``{name, path, hash}`` record of a
                ``work_dispatch``'s worker guidance, never a model's value, and
                ``wake_ref`` the gateway's own ref of the wake the item is for.
    ``bind``    ``item_id``, ``worker_session_key`` — writes the binding file.
    ``decide``  ``item_id``, ``decision``, optional ``round_number``.
    ``verdict`` ``item_id``, ``verdict``, optional ``fails`` and, on ``pending``,
                ``pending_wake_at`` (every verdict replaces it).
    ``close``   ``item_id``, ``state``, optional ``decision`` — stamps ``closed_at``;
                ``accepted`` only on an item whose ``verdict`` is ``pass``.
    ``goal``    ``goal``, optional ``round_number``, ``concurrency_cap`` and
                ``new_goal`` — the conductor record only.

    Returns ``{"conductor", "item", "event"}``; ``item`` and ``event`` are ``None``
    for ``goal``. Raises :class:`WorkLedgerError` with a ``code`` from the ``CODE_*``
    constants. Every bound is checked before the first write, so a refused call
    leaves every file byte-identical.
    """
    if action not in CONDUCTOR_ACTIONS:
        raise WorkLedgerError(
            f"unknown action {action!r}; expected one of {sorted(CONDUCTOR_ACTIONS)}",
            code=CODE_INVALID_ACTION,
            field="action",
        )
    record = read_conductor(slot_key)
    if record is None:
        raise WorkLedgerError(f"no work ledger for {slot_key!r}", code=CODE_NO_LEDGER)

    if action == "goal":
        return {
            "conductor": _write_goal(
                slot_key,
                record,
                goal,
                round_number,
                new_goal,
                concurrency_cap=concurrency_cap,
            ),
            "item": None,
            "event": None,
        }
    if action == "create":
        return _create_item(slot_key, record, title, acceptance, round_number, guidance, wake_ref)
    return _write_item_action(
        slot_key,
        record,
        action,
        item_id,
        worker_session_key=worker_session_key,
        decision=decision,
        verdict=verdict,
        state=state,
        round_number=round_number,
        fails=fails,
        pending_wake_at=pending_wake_at,
        acceptance=acceptance,
    )


def _header_under_lock(slot_key: str, verb: str) -> ConductorRecord:
    """The live header for a writer that holds the conductor lock, or a refusal.

    Refuses with ``CODE_NO_LEDGER`` when the header file is ABSENT: the ledger was
    purged while this writer waited, and writing the pre-lock snapshot back would
    resurrect a header (with no breadcrumb a later purge could name).

    Refuses with the same code when the header is PRESENT but unreadable: only it
    holds :attr:`ConductorRecord.created_total`, and the pre-lock snapshot may hold
    it low, which would admit creates past what the fold retains. The message says
    which case it found; the remedy is :func:`rebuild_from_projection`.
    """
    live = read_conductor(slot_key, strict=True)
    if live is not None:
        return live
    if not (conductor_dir(slot_key) / _CONDUCTOR_FILE).exists():
        raise WorkLedgerError(
            f"conductor ledger has no header file, so {verb} -- the store was purged "
            "or is incomplete; ensure_conductor recreates the header",
            code=CODE_NO_LEDGER,
        )
    raise WorkLedgerError(
        f"conductor ledger header is present but unreadable, so {verb} -- it holds "
        "the board's create count and a pre-lock snapshot of it cannot stand in; "
        "rebuild the board from the crew log (rebuild_from_projection), which writes "
        "the header from the record",
        code=CODE_NO_LEDGER,
    )


def _write_goal(
    slot_key: str,
    record: ConductorRecord,
    goal: Any,
    round_number: Any,
    new_goal: Any = None,
    *,
    concurrency_cap: Any = None,
) -> ConductorRecord:
    """Partial update of the conductor header, merged UNDER the lock.

    Bounds are checked before the lock; omitted fields come from the record re-read
    inside it, never from the pre-lock *record*, so two racing partial updates
    cannot restore each other's stale values.

    ``new_goal=True`` (with the new goal text) restarts the goal's item count:
    :attr:`ConductorRecord.goal_items_base` moves to the create total. Rewording the
    goal alone keeps the count.
    """
    checked_goal = None if goal is None else _require_text(goal, MAX_GOAL_CHARS, "goal")
    checked_round = None if round_number is None else _require_count(round_number, "round")
    checked_concurrency = (
        None if concurrency_cap is None else _require_count(concurrency_cap, "concurrency_cap")
    )
    if (
        checked_concurrency is not None
        and not 1 <= checked_concurrency <= max_goal_concurrency_cap()
    ):
        raise WorkLedgerError(
            f"concurrency_cap must be between 1 and {max_goal_concurrency_cap()}; "
            f"got {checked_concurrency}",
            code=CODE_INVALID_VALUE,
            field="concurrency_cap",
        )
    if new_goal is not None and not isinstance(new_goal, bool):
        raise WorkLedgerError(
            f"new_goal must be true or false; got {new_goal!r}",
            code=CODE_INVALID_VALUE,
            field="new_goal",
        )
    if new_goal and checked_goal is None:
        raise WorkLedgerError(
            "new_goal starts a new goal, so it needs the new goal text in `goal`",
            code=CODE_INVALID_VALUE,
            field="new_goal",
        )
    with _existing_conductor_lock(slot_key):
        # Re-read under the lock and required present and readable; see
        # ``_header_under_lock``.
        current = _header_under_lock(slot_key, "its goal cannot be updated")
        if checked_goal is not None:
            current.goal = checked_goal
        if current.created_total == 0 and (new_goal or current.goal_items_base == LEGACY_GOAL_BASE):
            # The same one-time backfill ``_create_item`` does, so a board from
            # before the counter starts the goal's count after its records.
            current.created_total = len(_stored_item_ids(slot_key))
        _settle_goal_base(current)
        if new_goal or not current.goal_id:
            # A goal of its own: its rounds share this id (see ConductorRecord.goal_id).
            current.goal_id = secrets.token_hex(8)
            current.round_started_at = _now_iso()
        if new_goal:
            current.goal_items_base = current.created_total
        if checked_round is not None:
            if checked_round != current.round:
                current.round_started_at = _now_iso()
            current.round = checked_round
        if checked_concurrency is not None:
            current.concurrency_cap = checked_concurrency
            current.kept_cap = None
            if runtime_fabric_on():
                # Kept by a later goal write that omits the cap, new_goal included.
                current.concurrency_cap_set = True
        current.goal_version += 1
        _write_record(conductor_dir(slot_key) / _CONDUCTOR_FILE, current.to_stored_dict())
        return current


def _create_item(
    slot_key: str,
    record: ConductorRecord,
    title: Any,
    acceptance: Any,
    round_number: Any,
    guidance: dict[str, str] | None = None,
    wake_ref: str = "",
) -> dict[str, Any]:
    """Mint one item under the conductor lock.

    Without a *wake_ref* the item takes the one of the item its board's own session is
    bound to: what a worker hands on is for the wake the worker works for.

    The caps are checked by :func:`_admit_create_locked`. Nothing bounds a
    board's lifetime creates, since the ``work`` fold forgets old closed items.

    The header (with ``created_total`` bumped) is written FIRST, then the item, and
    restored if the item write raises. A failure between them over-counts, the safe
    side. Every refusal, the item's size included, comes before the header write, so
    a refused create leaves every file byte-identical.

    The conductor lock, not the item's, because the caps are properties of the set:
    two creates must not both count thirty-one and both write.

    A depth :func:`may_conduct` denies is refused: an item is a dispatch, and
    :func:`rebuild_from_projection` can keep a stored depth no guard admitted.
    """
    checked_title = _require_text(title, MAX_TITLE_CHARS, "title")
    checked_acceptance = _require_acceptance(acceptance)
    checked_round = None if round_number is None else _require_count(round_number, "round")
    if not may_conduct(record.depth):
        raise WorkLedgerError(
            f"conductor is at depth {record.depth} and {depth_cap_hint()}; it may "
            "not dispatch further work",
            code=CODE_DEPTH_EXCEEDED,
            field="depth",
        )
    with _existing_conductor_lock(slot_key):
        live = _admit_create_locked(slot_key)
        _refuse_if_host_critical()
        if checked_round is None:
            checked_round = live.round
        if runtime_fabric_on():
            from kiro_crew.ledger_writes_fabric import PRESET_ITEM_ID  # noqa: PLC0415

            item_id = _new_item_id_on(slot_key, PRESET_ITEM_ID.get())
        else:
            item_id = mint_item_id()
            while (items_dir(slot_key) / f"{item_id}.json").exists():
                item_id = mint_item_id()
        item = WorkItem(
            item_id=item_id,
            title=checked_title,
            acceptance=checked_acceptance,
            state="open",
            round=checked_round,
            created_at=_now_iso(),
            guidance=coerce_guidance(guidance),
            wake_ref=wake_ref or read_binding_wake(slot_key) or None,
        )
        # The last refusal, before the first write: ``_commit_item_locked`` measures
        # the item again, but by then the header below is on disk.
        _require_record_fits(item.to_dict())
        header_path = conductor_dir(slot_key) / _CONDUCTOR_FILE
        header_before = _read_text_or_none(header_path)
        live.created_total += 1
        _write_record(header_path, live.to_stored_dict())
        try:
            with item_lock(slot_key, item_id):
                event = _commit_item_locked(slot_key, item, "create", checked_title)
        except BaseException:
            _restore_text(header_path, header_before)
            raise
        return {"conductor": live, "item": item, "event": event}


def _admit_create_locked(slot_key: str) -> ConductorRecord:
    """The live header for one more create, or the refusal. HOLD THE CONDUCTOR LOCK.

    Every bound a create is held to, shared by :func:`_create_item` and
    :func:`create_bound_item` so both count and refuse alike. Writes nothing; the
    caller bumps ``created_total`` in the same hold.
    """
    # Re-read inside the lock, so the default round sees a concurrent ``goal``
    # bump; a missing or torn header refuses (see ``_header_under_lock``).
    live = _header_under_lock(slot_key, "no item can be created in it")
    if live.created_total == 0:
        # One-time backfill for a header from before the counter: every stored
        # record is a create it admitted. Persisted by the caller's header write.
        live.created_total = len(_stored_item_ids(slot_key))
    # A header from before the per-goal count: its goal counts from here.
    _settle_goal_base(live)
    if runtime_fabric_on():
        from kiro_crew import limits_off  # noqa: PLC0415 -- on only
        from kiro_crew.ledger_writes_fabric import ledger_items_lifted  # noqa: PLC0415

        cap = limits_off.unless_unshared(
            None, max_items_per_conductor(), UNSHARED_MAX_ITEMS_PER_CONDUCTOR
        )
        return _admit_create_on(slot_key, live, ledger_items_lifted(), cap)
    # Only OPEN items count toward either fan-out cap; a torn record has no
    # state and counts toward neither.
    open_items = [
        item for item in list_work_items(slot_key) if item.state not in TERMINAL_ITEM_STATES
    ]
    # The conductor's next move on either refusal. Both caps bound parallel work
    # only, so the answer is a seat, never a smaller plan.
    wait_for_a_seat = (
        "Queue this work and wait for a seat: each item that closes frees one, then "
        "create it again. If two open lines of work have stopped being two, merge "
        "them: close one line's items and reseed the surviving worker with the rest."
    )
    if len(open_items) >= MAX_ITEMS_PER_CONDUCTOR:
        raise WorkLedgerError(
            f"conductor holds {len(open_items)} open items; the cap is "
            f"{MAX_ITEMS_PER_CONDUCTOR}, so nothing was created. {wait_for_a_seat} "
            "This cap is fixed",
            code=CODE_ITEM_CAP_EXCEEDED,
            field="items",
        )
    # The goal's own fan-out bound, only on a board that recorded a goal (a queue
    # board never does). A bound below the store's is one the user set.
    if live.goal_version > 0 and len(open_items) >= live.concurrency_cap:
        raise WorkLedgerError(
            f"this goal holds {len(open_items)} open items and its concurrency cap "
            f"is {live.concurrency_cap}, so nothing was created. {wait_for_a_seat} "
            "Do not ask to raise it. Only a bound the user sets changes "
            "it, with work_ledger_record action=goal concurrency_cap=<new cap> "
            f"(at most {MAX_GOAL_CONCURRENCY_CAP})",
            code=CODE_GOAL_CONCURRENCY_CAP_REACHED,
            field="concurrency_cap",
        )
    return live


# ── The runtime fabric's admission and id, called only from the seams above ──


def _new_item_id_on(slot_key: str, preset: str) -> str:
    """*preset* (``ledger_writes_fabric.PRESET_ITEM_ID``) when one is set, else a fresh id."""
    item_id = preset
    if item_id and (
        not _ITEM_ID_RE.fullmatch(item_id) or (items_dir(slot_key) / f"{item_id}.json").exists()
    ):
        raise WorkLedgerError(
            f"item id {item_id!r} is taken or malformed",
            code=CODE_INVALID_VALUE,
            field="item_id",
        )
    while not item_id or (items_dir(slot_key) / f"{item_id}.json").exists():
        item_id = mint_item_id()
    return item_id


def _admit_create_on(
    slot_key: str, live: ConductorRecord, lifted: bool, cap: int
) -> ConductorRecord:
    """``_admit_create_locked``'s two caps with the fabric on.

    Lifted, a goal cap equal to a shipped default (today's or an earlier one) is not
    one the user set unless a goal write marked it given (``concurrency_cap_set``);
    any other value is, larger or smaller. *lifted*: whether the open-item caps are
    lifted; *cap*: the open-item cap in force where they are not.
    """
    # shortcut: a default-equal cap set with the fabric off, or on main, carries no mark
    # and still reads as unset once the fabric is on; main's writer drops the mark.
    default_lifted = (
        lifted
        and not live.concurrency_cap_set
        and (
            live.concurrency_cap == FABRIC_DEFAULT_GOAL_CONCURRENCY_CAP
            or live.concurrency_cap in PAST_DEFAULTS_GOAL_CONCURRENCY_CAP
        )
    )
    if lifted and (live.goal_version <= 0 or default_lifted):
        # Neither cap can refuse, so the board is not listed: a listing per create
        # made a batch of 1000 creates on a 4000-item board take 100 s.
        return live
    open_items = [
        item for item in list_work_items(slot_key) if item.state not in TERMINAL_ITEM_STATES
    ]
    wait_for_a_seat = (
        "Queue this work and wait for a seat: each item that closes frees one, then "
        "create it again. If two open lines of work have stopped being two, merge "
        "them: close one line's items and reseed the surviving worker with the rest."
    )
    if len(open_items) >= cap and not lifted:
        raise WorkLedgerError(
            f"conductor holds {len(open_items)} open items; the cap is {cap}, so nothing "
            f"was created. {wait_for_a_seat} This cap is fixed",
            code=CODE_ITEM_CAP_EXCEEDED,
            field="items",
        )
    if live.goal_version > 0 and len(open_items) >= live.concurrency_cap and not default_lifted:
        raise WorkLedgerError(
            f"this goal holds {len(open_items)} open items and its concurrency cap "
            f"is {live.concurrency_cap}, so nothing was created. {wait_for_a_seat} "
            "Do not ask to raise it. Only a bound the user sets changes "
            "it, with work_ledger_record action=goal concurrency_cap=<new cap> "
            f"(at most {max_goal_concurrency_cap()})",
            code=CODE_GOAL_CONCURRENCY_CAP_REACHED,
            field="concurrency_cap",
        )
    return live


def _refuse_if_host_critical() -> None:
    """Refuse a create while host memory is critical. Writes nothing.

    rfc-work-ledger-resource-pressure §3.5 (the part not withdrawn), under the admission
    contract: critical refuses; tight, unknown and ``agent.admission_gate: false``
    admit. The conductor checks ``resource_status`` before dispatch; this refusal is
    the only code backstop. A live probe, not the cached
    verdict: that cache refreshes only when asked, so the first create after memory
    recovered would be judged on a stale refusal. This runs off the loop (the route
    calls the store through ``asyncio.to_thread``) and the probe is one memory read.
    Checked after the caps, so a board at a cap still hears about the cap.
    """
    decision = resource_status.admission_check()
    if not decision.admitted:
        raise WorkLedgerError(
            f"create refused: {decision.reason}. Dispatch nothing new until memory is "
            "no longer critical",
            code=CODE_HOST_MEMORY_CRITICAL,
            field="host_memory",
        )


def create_bound_item(
    slot_key: str,
    item_id: str,
    *,
    title: Any,
    acceptance: Any,
    decision: Any,
    worker_session_key: str,
) -> dict[str, Any]:
    """Create an item under a caller-chosen *item_id*, already bound to a worker.

    A peer's create for a hub's item (remote dispatch), keeping the hub's id. Like
    :func:`_create_item` then ``bind`` in one hold, with the same caps and lock order
    (conductor, item, binding). A held *item_id* is refused
    :data:`CODE_DUPLICATE_ITEM`. Refusals leave every record byte-identical (an
    ``already_bound`` one may leave an empty lock file, which no reader counts); a
    failure after the first write restores the header and binding.
    """
    checked_id = _require_item_id(item_id)
    checked_title = _require_text(title, MAX_TITLE_CHARS, "title")
    checked_acceptance = _require_acceptance(acceptance)
    checked_decision = _require_text(decision, MAX_DECISION_CHARS, "decision", required=False)
    checked_worker = _require_text(worker_session_key, 512, "worker_session_key")
    with _existing_conductor_lock(slot_key):
        live = _admit_create_locked(slot_key)
        if (items_dir(slot_key) / f"{checked_id}.json").exists():
            raise WorkLedgerError(
                f"item {checked_id!r} already exists on this board",
                code=CODE_DUPLICATE_ITEM,
                field="item_id",
            )
        now = _now_iso()
        item = WorkItem(
            item_id=checked_id,
            title=checked_title,
            acceptance=checked_acceptance,
            state="open",
            round=live.round,
            decision=checked_decision,
            decided_at=now if checked_decision else None,
            worker_session_key=checked_worker,
            created_at=now,
        )
        _require_record_fits(item.to_dict())
        header_path = conductor_dir(slot_key) / _CONDUCTOR_FILE
        with item_lock(slot_key, checked_id), binding_lock(checked_worker):
            prior_binding = _read_binding_text(checked_worker)
            _refuse_if_worker_holds_open_item(checked_worker)
            header_before = _read_text_or_none(header_path)
            live.created_total += 1
            _write_record(header_path, live.to_stored_dict())
            try:
                # Binding before item, as ``bind`` orders them: a failure between
                # the two leaves a stale binding, never an item naming a worker
                # with no binding behind it.
                _write_binding(checked_worker, slot_key, checked_id)
                event = _commit_item_locked(slot_key, item, "create", checked_title)
            except BaseException:
                _restore_binding_text(checked_worker, prior_binding)
                _restore_text(header_path, header_before)
                raise
    return {"conductor": live, "item": item, "event": event}


def _write_item_action(
    slot_key: str,
    record: ConductorRecord,
    action: str,
    item_id: str | None,
    *,
    worker_session_key: Any,
    decision: Any,
    verdict: Any,
    state: Any,
    round_number: Any,
    fails: Any,
    pending_wake_at: Any,
    acceptance: Any = None,
) -> dict[str, Any]:
    """``bind``, ``decide``, ``verdict`` and ``close``, each one item lock deep.

    With the runtime fabric on, a ``verdict`` or ``close`` that carries ``acceptance``
    names the bar it was judged against, and is refused when the stored bar is another
    one, or, for a settle's (``JudgedBar``), once the worker has reported again. Off,
    the field is ignored, as on main.

    Fields are validated before the lock, so a shape refusal creates no lock file;
    refusals that need the stored record (unknown, closed, already bound) happen
    under it.
    """
    checked_id = _require_item_id(item_id or "")
    checked_worker: str | None = None
    checked_decision: str | None = None
    checked_verdict: str | None = None
    checked_state: str | None = None
    checked_fails: int | None = None
    checked_round: int | None = None
    checked_pending_wake_at: str | None = None
    judged_bar: dict[str, Any] | None = None
    if runtime_fabric_on() and acceptance is not None and action in ("verdict", "close"):
        judged_bar = dict(_require_acceptance(acceptance))  # a plain dict: ``JudgedBar`` is not

    if action == "bind":
        checked_worker = _require_text(worker_session_key, 512, "worker_session_key")
        if "\0" in checked_worker:
            raise WorkLedgerError(
                "worker_session_key must not contain a null byte",
                code=CODE_INVALID_VALUE,
                field="worker_session_key",
            )
    elif action == "decide":
        checked_decision = _require_text(decision, MAX_DECISION_CHARS, "decision")
    elif action == "verdict":
        checked_verdict = _require_choice(verdict, VERDICTS, "verdict", CODE_INVALID_VALUE)
        if fails is not None:
            checked_fails = _require_count(fails, "fails")
        if pending_wake_at is not None:
            checked_pending_wake_at = _require_wake_time(pending_wake_at, "pending_wake_at")
    else:  # close
        checked_state = _require_choice(state, ITEM_STATES, "state", CODE_INVALID_VALUE)
        if checked_state == "open":
            raise WorkLedgerError(
                "close needs a terminal state, not 'open'",
                code=CODE_INVALID_VALUE,
                field="state",
            )
        if decision is not None:
            checked_decision = _require_text(decision, MAX_DECISION_CHARS, "decision")
    if round_number is not None:
        if action != "decide":
            raise WorkLedgerError(
                f"round_number is not a field of {action!r}; only decide (and create) " "take it",
                code=CODE_INVALID_VALUE,
                field="round_number",
            )
        checked_round = _require_count(round_number, "round")

    with item_lock(slot_key, checked_id, create=False):
        item = read_work_item(slot_key, checked_id)
        if item is None:
            raise WorkLedgerError(
                f"unknown item {checked_id!r}", code=CODE_UNKNOWN_ITEM, field="item_id"
            )
        if item.is_terminal:
            raise WorkLedgerError(f"item {checked_id!r} is {item.state}", code=CODE_ITEM_CLOSED)
        if judged_bar is not None:
            from kiro_crew.user_json import strict_json_equal

            if not strict_json_equal(judged_bar, item.acceptance):
                raise WorkLedgerError(
                    f"item {checked_id!r}'s acceptance is not the one this {action} was "
                    "judged against; evaluate it again",
                    code=CODE_INVALID_VALUE,
                    field="acceptance",
                )
        if runtime_fabric_on():
            from kiro_crew.ledger_writes_fabric import JudgedBar  # noqa: PLC0415

            if isinstance(acceptance, JudgedBar) and acceptance.report_replaced(item):
                raise WorkLedgerError(
                    f"item {checked_id!r}'s worker reported again after the done this "
                    f"{action} was judged for; read it before you evaluate it again",
                    code=CODE_INVALID_VALUE,
                    field="status",
                )
        if checked_round is not None:
            item.round = checked_round

        if action == "bind":
            if item.worker_session_key:
                raise WorkLedgerError(
                    f"item {checked_id!r} is already bound",
                    code=CODE_ALREADY_BOUND,
                    field="worker_session_key",
                )
            assert checked_worker is not None
            with binding_lock(checked_worker):
                prior_binding = _read_binding_text(checked_worker)
                _refuse_if_worker_holds_open_item(checked_worker)
                # Binding FIRST: an item naming a worker with no binding would
                # refuse every retry with ``already_bound``, while a stale binding
                # is replaced by the next bind. A failed item write restores it.
                _write_binding(checked_worker, slot_key, checked_id, item.wake_ref)
                try:
                    item.worker_session_key = checked_worker
                    # The new worker has not reported; a wake_at here was left by a
                    # released worker (apply_local_release keeps it).
                    item.wake_at = None
                    item.status = None
                    item.reason = None
                    event = _commit_item_locked(slot_key, item, "bind", _store_name(checked_worker))
                except BaseException:
                    _restore_binding_text(checked_worker, prior_binding)
                    raise
        elif action == "decide":
            assert checked_decision is not None
            item.decision = checked_decision
            item.decided_at = _now_iso()
            # A decision answers the question the ask record explained.
            item.ask = None
            event = _commit_item_locked(slot_key, item, "decision", checked_decision)
        elif action == "verdict":
            assert checked_verdict is not None
            item.verdict = checked_verdict
            if checked_fails is not None:
                item.fails = checked_fails
            if checked_verdict != "pending":
                item.pending_since = None
            elif not item.pending_since:
                item.pending_since = _now_iso()
            # Every verdict replaces the recheck time, and only a pending one holds it.
            item.pending_wake_at = checked_pending_wake_at if checked_verdict == "pending" else None
            event = _commit_item_locked(slot_key, item, "verdict", checked_verdict)
        else:
            assert checked_state is not None
            if checked_state == "accepted" and item.verdict != "pass":
                raise WorkLedgerError(
                    f"item {checked_id!r} cannot close accepted: its verdict is "
                    f"{item.verdict or 'not recorded'}, and only a pass verdict closes it "
                    "accepted. Record accept_eval's verdict (for a human_approval bar, the "
                    "person's answer) with action=verdict, or close it rejected or abandoned",
                    code=CODE_INVALID_VALUE,
                    field="state",
                )
            item.state = checked_state
            if checked_decision is not None:
                item.decision = checked_decision
            item.closed_at = _now_iso()
            item.ask = None
            event = _commit_item_locked(slot_key, item, "close", checked_decision or checked_state)
        return {"conductor": record, "item": item, "event": event}


#: The event text a ``release`` writes: the only reason the gateway releases a worker.
RELEASE_WORKER_DELETED = "released: the worker's chat was permanently deleted"


def apply_local_release(slot_key: str, item_id: str, *, worker_session_key: Any) -> dict[str, Any]:
    """Unbind a LOCAL open item from its worker, whose transcript is being deleted.

    Event kind ``release``. Reached only from the history delete
    (``work_ledger_conductor.release_deleted_worker``), before the transcript is
    unlinked, never from a conductor or worker tool. The item stays OPEN with no
    worker, so the conductor sees it unbound and may bind it again. The worker's
    binding file is removed with it when it still names this item.

    Refuses an unknown item (``unknown_item``), a terminal one (``item_closed``), and
    one bound to a peer crew or to any other worker (``invalid_value``), so a
    terminal item, a remote item or an item rebound since the caller read it is never
    touched. Lock order: item, then binding.
    """
    checked_id = _require_item_id(item_id)
    worker = _require_text(worker_session_key, 512, "worker_session_key")
    with item_lock(slot_key, checked_id, create=False):
        item = read_work_item(slot_key, checked_id)
        if item is None:
            raise WorkLedgerError(
                f"unknown item {checked_id!r}", code=CODE_UNKNOWN_ITEM, field="item_id"
            )
        if item.is_terminal:
            raise WorkLedgerError(f"item {checked_id!r} is {item.state}", code=CODE_ITEM_CLOSED)
        if item.worker_instance_id or item.worker_session_key != worker:
            raise WorkLedgerError(
                f"item {checked_id!r} is not bound to that worker",
                code=CODE_INVALID_VALUE,
                field="worker_session_key",
            )
        with binding_lock(worker):
            prior_binding = _read_binding_text(worker)
            # The binding FIRST, then the item; a failed item write puts it back,
            # so a refusal leaves both as they were.
            if read_binding(worker, strict=True) == (slot_key, checked_id):
                binding_path(worker).unlink(missing_ok=True)
            try:
                item.worker_session_key = None
                event = _commit_item_locked(slot_key, item, "release", RELEASE_WORKER_DELETED)
            except BaseException:
                _restore_binding_text(worker, prior_binding)
                raise
    return {"conductor": None, "item": item, "event": event}


# Worker writes


def apply_worker_report(
    slot_key: str,
    item_id: str,
    *,
    status: Any,
    summary: Any,
    artifacts: Any = None,
    pr: Any = None,
    reason: Any = None,
    wake_at: Any = None,
    discussion: Any = None,
    deliverables: Any = None,
    worker_session_key: str | None = None,
) -> dict[str, Any]:
    """Write the fields the WORKER owns: ``status``, ``reason``, ``wake_at``,
    ``summary``, ``artifacts``, ``pr``, ``discussion``, ``deliverables`` and
    ``last_report_at``. Nothing else is reachable from here.

    ``deliverables`` ADDS rows to the item's list (:func:`merge_deliverables`), stamped
    with this report's ``last_report_at``; a report without it keeps the list.

    ``reason`` rides only on ``blocked`` / ``question``, and ``wake_at`` (when the
    worker will resume) only on ``progress``. Every report replaces those two and
    ``discussion``, so a later report without one clears it. A ``done`` also clears a
    ``fail`` verdict (:func:`~kiro_crew.work_vocab.verdict_after_report`).

    No ``verdict``, ``state``, ``acceptance``, ``decision`` or ``round`` parameter,
    so a worker cannot accept itself or widen its bar; ``status: done`` only
    triggers the conductor's ``accept_eval.py``.

    *slot_key* and *item_id* are the conductor's key and the bound item, resolved
    by the caller from the worker's own binding (:func:`read_binding`), never taken
    from the worker. With *worker_session_key* (the caller's key), an item that names
    another worker, a peer crew's session or nobody is refused, nothing written.

    ``status: progress`` twice in a row collapses in the event log — see
    :func:`_coalesce_progress` — but the item's own fields always hold the newest
    report.
    """
    # ``reply`` is admitted only under the remote-dispatch preview. Checked before
    # the item is read, so with the preview off a ``reply`` on a closed item is
    # refused ``invalid_status``, not ``item_closed``.
    admitted = frozenset(worker_statuses(work_preview.remote_dispatch()))
    checked_status = _require_choice(status, admitted, "status", CODE_INVALID_STATUS)
    checked_summary = _require_text(summary, MAX_SUMMARY_CHARS, "summary")
    checked_artifacts = _require_artifacts(artifacts)
    checked_pr = _require_pr(pr)
    checked_reason: str | None = None
    if reason is not None:
        checked_reason = _require_choice(reason, BLOCKED_REASONS, "reason", CODE_INVALID_VALUE)
        if checked_status not in WORK_REASON_STATUSES:
            raise WorkLedgerError(
                "reason is allowed only with status blocked or question",
                code=CODE_INVALID_VALUE,
                field="reason",
            )
    checked_wake_at = _require_wake_at(wake_at, checked_status)
    checked_discussion = _require_discussion(discussion)
    checked_deliverables = _require_deliverables(deliverables)
    checked_id = _require_item_id(item_id)

    with item_lock(slot_key, checked_id, create=False):
        item = read_work_item(slot_key, checked_id)
        if item is None:
            raise WorkLedgerError(
                f"unknown item {checked_id!r}", code=CODE_UNKNOWN_ITEM, field="item_id"
            )
        if worker_session_key is not None and (
            item.worker_instance_id or item.worker_session_key != worker_session_key
        ):
            raise WorkLedgerError(
                f"item {checked_id!r} is not bound to that worker",
                code=CODE_INVALID_VALUE,
                field="worker_session_key",
            )
        if item.is_terminal:
            raise WorkLedgerError(f"item {checked_id!r} is {item.state}", code=CODE_ITEM_CLOSED)
        item.status = checked_status
        item.reason = checked_reason
        item.verdict = verdict_after_report(checked_status, item.verdict)
        item.wake_at = checked_wake_at
        item.discussion = checked_discussion
        item.summary = checked_summary
        item.artifacts = checked_artifacts
        if checked_pr is not None:
            item.pr = checked_pr
        item.last_report_at = _now_iso()
        item.last_report_status = checked_status
        item.deliverables = merge_deliverables(
            item.deliverables, checked_deliverables, item.last_report_at
        )
        # Set only by a remote filing; a local report replaces it, as the fold does.
        item.received_at = None
        event = _commit_item_locked(
            slot_key, item, "report", checked_summary, status=checked_status
        )
        return {"item": item, "event": event}


def _gateway_may_report(
    slot_key: str, item: WorkItem, worker_key: str, asks: Callable[[str, WorkItem], bool] | None
) -> bool:
    """Whether a gateway report about *worker_key* may replace what *item* holds now.

    The one check of a report decided on an earlier read, called under the item lock: a
    release (the worker's chat deleted), a new bind or the item's own next report can land
    while the gateway waits for the board. Another worker's item is refused
    (``invalid_value``; an empty *worker_key* asks for no such check). ``False`` for a
    ``done`` waiting on its acceptance, a report with a reason, and a question *asks*
    (``worker_recovery.asks``) says nobody has answered.
    """
    if worker_key and ledger_key(item.worker_session_key or "") != ledger_key(worker_key):
        raise WorkLedgerError(
            f"item {item.item_id!r} is not bound to that worker",
            code=CODE_INVALID_VALUE,
            field="worker_session_key",
        )
    if (item.status == "done" and item.verdict != "fail") or item.reason is not None:
        return False
    return asks is None or not asks(slot_key, item)


def apply_setup_failure_report(
    slot_key: str,
    item_id: str,
    *,
    summary: Any,
    reason: Any = None,
    worker_key: str = "",
    asks: Callable[[str, WorkItem], bool] | None = None,
) -> dict[str, Any] | None:
    """The gateway's ``blocked`` report on a worker's item whose session failed to start.

    The worker never ran, so it can report nothing, and its item would otherwise stay
    open with no reason until the stale backstop. ``blocked`` with no ``reason``: a
    start that failed is the setup's, which the conductor can retry or re-plan, and
    no person must act; a person's Stop passes ``needs_human``, since that person
    decides. Written as :func:`apply_guard_report` is: ``artifacts``,
    ``pr`` and ``discussion`` are kept, and a ``done``, a reasoned report or an unanswered
    question is left alone (``None``: nothing written). The worker's own next report
    replaces it. An item file that cannot be read now raises ``OSError``: it is not gone.
    *worker_key* and *asks*: :func:`_gateway_may_report`.
    """
    checked_summary = _require_text(summary, MAX_SUMMARY_CHARS, "summary")
    checked_id = _require_item_id(item_id)
    if reason is not None:
        reason = _require_choice(reason, BLOCKED_REASONS, "reason", CODE_INVALID_VALUE)
    with item_lock(slot_key, checked_id, create=False):
        item = read_work_item(slot_key, checked_id, strict=True)
        if item is None:
            raise WorkLedgerError(
                f"unknown item {checked_id!r}", code=CODE_UNKNOWN_ITEM, field="item_id"
            )
        if item.is_terminal:
            raise WorkLedgerError(f"item {checked_id!r} is {item.state}", code=CODE_ITEM_CLOSED)
        if not _gateway_may_report(slot_key, item, worker_key, asks):
            return None
        item.status = "blocked"
        item.reason = reason
        item.wake_at = None
        item.summary = checked_summary
        item.last_report_at = _now_iso()
        item.last_report_status = "blocked"
        item.received_at = None
        event = _commit_item_locked(slot_key, item, "report", checked_summary, status="blocked")
        return {"item": item, "event": event}


def apply_recovery_report(
    slot_key: str,
    item_id: str,
    *,
    summary: Any,
    wake_at: Any,
    worker_key: str = "",
    asks: Callable[[str, WorkItem], bool] | None = None,
) -> dict[str, Any] | None:
    """The gateway's ``progress`` trace on a worker's item when it resumes the worker.

    The worker's turn was cut short and ``dashboard/worker_recovery.py`` carries it
    on with no person pressing Resume; this is the trace that resume leaves. A
    ``progress`` report wakes nobody, and ``wake_at`` keeps the stale backstop quiet
    while the resumed turn waits for its turn. Written as :func:`apply_guard_report`
    is: ``artifacts``, ``pr`` and ``discussion`` are kept, and a ``done``, a reasoned
    report or an unanswered question is left alone (``None``). The worker's own next
    report replaces it. *worker_key* and *asks*: :func:`_gateway_may_report`.
    """
    checked_summary = _require_text(summary, MAX_SUMMARY_CHARS, "summary")
    checked_wake_at = _require_wake_at(wake_at, "progress")
    checked_id = _require_item_id(item_id)
    with item_lock(slot_key, checked_id, create=False):
        item = read_work_item(slot_key, checked_id)
        if item is None:
            raise WorkLedgerError(
                f"unknown item {checked_id!r}", code=CODE_UNKNOWN_ITEM, field="item_id"
            )
        if item.is_terminal:
            raise WorkLedgerError(f"item {checked_id!r} is {item.state}", code=CODE_ITEM_CLOSED)
        if not _gateway_may_report(slot_key, item, worker_key, asks):
            return None
        item.status = "progress"
        item.reason = None
        item.wake_at = checked_wake_at
        item.summary = checked_summary
        item.last_report_at = _now_iso()
        item.last_report_status = "progress"
        item.received_at = None
        event = _commit_item_locked(slot_key, item, "report", checked_summary, status="progress")
        return {"item": item, "event": event}


def apply_guard_report(slot_key: str, item_id: str, *, summary: Any) -> dict[str, Any] | None:
    """The gateway's ``question`` report on a worker's item after the memory guard
    stopped one of that worker's process trees (rfc-host-memory-guard.md §4.4).

    ``status: question`` with no ``reason``: re-planning is the conductor's call, a
    ``question`` always wakes it, and no person must act. The item's ``artifacts``,
    ``pr`` and ``discussion`` are carried forward, so the worker's pointers survive;
    ``wake_at`` is cleared as every non-progress report clears it. The worker's next
    own report replaces this one. *slot_key* and *item_id* come from the worker's own
    binding (:func:`read_binding`), resolved by the caller.
    """
    checked_summary = _require_text(summary, MAX_SUMMARY_CHARS, "summary")
    checked_id = _require_item_id(item_id)
    with item_lock(slot_key, checked_id, create=False):
        item = read_work_item(slot_key, checked_id)
        if item is None:
            raise WorkLedgerError(
                f"unknown item {checked_id!r}", code=CODE_UNKNOWN_ITEM, field="item_id"
            )
        if item.is_terminal:
            raise WorkLedgerError(f"item {checked_id!r} is {item.state}", code=CODE_ITEM_CLOSED)
        if (item.status == "done" and item.verdict != "fail") or item.reason is not None:
            # A ``done`` waits on the conductor's acceptance (one it ruled ``fail`` is
            # back with the worker), and a reason names who must act; a question here
            # would replace either. None: nothing written.
            return None
        item.status = "question"
        item.reason = None
        item.wake_at = None
        item.summary = checked_summary
        item.last_report_at = _now_iso()
        item.last_report_status = "question"
        item.received_at = None
        event = _commit_item_locked(slot_key, item, "report", checked_summary, status="question")
        return {"item": item, "event": event}


# Person writes


def apply_person_steer(
    slot_key: str, item_id: str, text: Any, *, id_salt: str = ""
) -> dict[str, Any] | None:
    """Record a person's steer into a worker as one ``steer`` event on its item.

    *id_salt* tells apart two steers with the same text in the same second: an
    approval answer passes the id of the report it answers.

    The event is the whole write; no item field moves. *text* is already redacted
    by the caller and is cut at the event length cap. ``None`` for a closed item.
    """
    checked_text = text[:MAX_EVENT_TEXT_CHARS] if isinstance(text, str) else ""
    checked_id = _require_item_id(item_id)
    with item_lock(slot_key, checked_id, create=False):
        item = read_work_item(slot_key, checked_id)
        if item is None:
            raise WorkLedgerError(
                f"unknown item {checked_id!r}", code=CODE_UNKNOWN_ITEM, field="item_id"
            )
        if item.is_terminal:
            return None
        event = _commit_item_locked(slot_key, item, "steer", checked_text, id_salt=id_salt)
        return {"item": item, "event": event}


def read_work_brief(
    slot_key: str, item_id: str, *, worker_session_key: str | None = None
) -> dict[str, Any] | None:
    """What ONE worker may see about its own item, and nothing more.

    Not the conductor's goal, its other items or a sibling's state. The
    ``work_brief`` tool is this function behind the binding resolver. An item that
    does not name *worker_session_key* is refused as :func:`apply_worker_report` does.
    """
    item = read_work_item(slot_key, item_id)
    if item is None:
        return None
    if worker_session_key is not None and (
        item.worker_instance_id or item.worker_session_key != worker_session_key
    ):
        raise WorkLedgerError(
            f"item {item_id!r} is not bound to that worker",
            code=CODE_INVALID_VALUE,
            field="worker_session_key",
        )
    return {
        "item_id": item.item_id,
        "title": item.title,
        "acceptance": item.acceptance,
        "round": item.round,
        "decision": item.decision,
        "status": item.status,
        "summary": item.summary,
    }


def accept_batch(items: list[WorkItem]) -> dict[str, Any]:
    """The ``{"items": [...]}`` document ``accept_eval.py`` reads on stdin.

    Composed from ``acceptance`` ALONE: filling ``acceptance.pr`` from a worker's
    claimed ``pr`` would let a worker name any green pull request and pass. A
    conductor promotes the claim explicitly (:func:`apply_acceptance_update`).

    An item whose bar is not concrete (a ``"TBD"`` pull request, a blank field) is
    left out; :func:`is_acceptance_concrete` is the test, surfaced per item on read.

    ``status`` rides along but the batch is NOT filtered by it: the "only ``done``"
    filter is the conductor's own judgement. ``accept_eval.py`` reads ``id`` and
    ``accept`` and ignores the rest.
    """
    return {
        "items": [
            # Renamed to accept_eval.py's keys here, at the one seam between them.
            {"id": item.item_id, "accept": item.acceptance, "status": item.status}
            for item in items
            if not item.is_terminal and is_acceptance_concrete(item.acceptance)
        ]
    }


def apply_acceptance_update(
    slot_key: str,
    item_id: str,
    *,
    acceptance: Any,
) -> dict[str, Any]:
    """Replace ONE item's ``acceptance``, appending a ``decision`` event.

    The write behind the ``accept`` tool action: a conductor that has checked a
    worker's claimed ``pr`` puts the real number into the bar, the promotion
    :func:`accept_batch` refuses to do. Only the conductor's key reaches it.

    The event is kind ``decision`` because promoting a bar is a conductor decision
    and :data:`EVENT_KINDS` is a closed vocabulary readers dispatch on.
    """
    checked_id = _require_item_id(item_id)
    if not acceptance:
        # Refused, not coerced: :func:`_require_acceptance` maps ``None`` to ``{}``
        # for ``create``, but a promotion that cleared the bar would silently drop
        # the item from :func:`accept_batch` and lose conductor-owned state.
        raise WorkLedgerError(
            "accept needs the acceptance object to promote; it cannot clear the bar",
            code=CODE_INVALID_VALUE,
            field="acceptance",
        )
    checked_acceptance = _require_acceptance(acceptance)

    with item_lock(slot_key, checked_id, create=False):
        item = read_work_item(slot_key, checked_id)
        if item is None:
            raise WorkLedgerError(
                f"unknown item {checked_id!r}", code=CODE_UNKNOWN_ITEM, field="item_id"
            )
        if item.is_terminal:
            raise WorkLedgerError(f"item {checked_id!r} is {item.state}", code=CODE_ITEM_CLOSED)
        item.acceptance = checked_acceptance
        # A pending run and a verdict belong to the bar they measured; the new bar
        # starts with neither, so ``close accepted`` waits for its own pass.
        item.pending_since = None
        item.pending_wake_at = None
        item.verdict = None
        event = _commit_item_locked(
            slot_key, item, "decision", "acceptance promoted by the conductor"
        )
        return {"item": item, "event": event}


def _require_ask_options(options: Any) -> list[dict[str, str]]:
    """The ``ask`` options: at most six ``{label, outcome}``, each label unique."""
    if options is None:
        return []
    if not isinstance(options, list) or len(options) > WORK_ASK_MAX_OPTIONS:
        raise WorkLedgerError(
            f"options must be a list of at most {WORK_ASK_MAX_OPTIONS} {{label, outcome}}",
            code=CODE_INVALID_VALUE,
            field="options",
        )
    checked: list[dict[str, str]] = []
    for option in options:
        if not isinstance(option, dict):
            raise WorkLedgerError(
                "each option is an object {label, outcome}",
                code=CODE_INVALID_VALUE,
                field="options",
            )
        label = _require_text(option.get("label"), WORK_ASK_LABEL_CHARS, "options.label")
        if not label.strip():
            raise WorkLedgerError(
                "each option needs a label", code=CODE_INVALID_VALUE, field="options"
            )
        outcome = _require_text(
            option.get("outcome"), WORK_ASK_OUTCOME_CHARS, "options.outcome", required=False
        )
        if any(seen["label"] == label for seen in checked):
            raise WorkLedgerError(
                f"option label {label!r} appears twice", code=CODE_INVALID_VALUE, field="options"
            )
        checked.append({"label": label, "outcome": outcome})
    return checked


def apply_ask_record(
    slot_key: str,
    item_id: str,
    *,
    what: Any,
    why: Any = None,
    options: Any = None,
    pick: Any = None,
    pick_why: Any = None,
) -> dict[str, Any]:
    """Replace ONE open item's ``ask`` record, appending an ``ask`` event.

    The write behind the ``ask`` tool action: when the conductor relays a question
    to the person, it records what the item needs, why, each option with what it
    leads to, and its pick with the reason. ``written_at`` is the store's stamp,
    never the caller's. ``decide`` and ``close`` clear the record.

    The event kind is ``ask``, not ``decision``: a decision event answers the
    item's last report (``answered_since_report``), and recording why a question
    waits must not read as its answer.
    """
    checked_id = _require_item_id(item_id)
    checked_what = _require_text(what, WORK_ASK_WHAT_CHARS, "what")
    if not checked_what.strip():
        raise WorkLedgerError("what is required", code=CODE_INVALID_VALUE, field="what")
    checked_why = _require_text(why, WORK_ASK_WHY_CHARS, "why", required=False)
    checked_options = _require_ask_options(options)
    checked_pick = _require_text(pick, WORK_ASK_LABEL_CHARS, "pick", required=False)
    if checked_pick and checked_pick not in {o["label"] for o in checked_options}:
        raise WorkLedgerError(
            "pick must be one of the option labels", code=CODE_INVALID_VALUE, field="pick"
        )
    checked_pick_why = _require_text(pick_why, WORK_ASK_OUTCOME_CHARS, "pick_why", required=False)
    if checked_pick_why and not checked_pick:
        raise WorkLedgerError("pick_why needs a pick", code=CODE_INVALID_VALUE, field="pick_why")

    with item_lock(slot_key, checked_id, create=False):
        item = read_work_item(slot_key, checked_id)
        if item is None:
            raise WorkLedgerError(
                f"unknown item {checked_id!r}", code=CODE_UNKNOWN_ITEM, field="item_id"
            )
        if item.is_terminal:
            raise WorkLedgerError(f"item {checked_id!r} is {item.state}", code=CODE_ITEM_CLOSED)
        item.ask = {
            "what": checked_what,
            "why": checked_why,
            "options": checked_options,
            "pick": checked_pick,
            "pick_why": checked_pick_why,
            "written_at": _now_iso(),
        }
        _require_record_fits(item.to_dict())
        # A nonce salt: two same-`what` asks in one second must stay two events, or
        # the dedupe drops the newer one and a report between them reads as newest.
        event = _commit_item_locked(
            slot_key, item, "ask", checked_what, id_salt="\0" + secrets.token_hex(8)
        )
        return {"item": item, "event": event}
