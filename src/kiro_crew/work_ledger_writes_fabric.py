"""The work-ledger writer's runtime-fabric part, loaded only with the switch on.

:mod:`kiro_crew.work_ledger_writes` keeps main's admission and main's id minting; its
seams import this module only with ``edition_locks.runtime_fabric_on()`` true. Here:
the open-item caps lifted where chats share processes, a goal cap that is still a
shipped default not refusing there, and the id a batch dispatch preset.
"""

from __future__ import annotations

import contextvars

from kiro_crew import limits_off
from kiro_crew.work_ledger_records import (
    CODE_GOAL_CONCURRENCY_CAP_REACHED,
    CODE_INVALID_VALUE,
    CODE_ITEM_CAP_EXCEEDED,
    FABRIC_DEFAULT_GOAL_CONCURRENCY_CAP,
    PAST_DEFAULTS_GOAL_CONCURRENCY_CAP,
    TERMINAL_ITEM_STATES,
    UNSHARED_MAX_ITEMS_PER_CONDUCTOR,
    ConductorRecord,
    WorkLedgerError,
    max_goal_concurrency_cap,
    max_items_per_conductor,
)
from kiro_crew.work_ledger_store import _ITEM_ID_RE, items_dir, list_work_items, mint_item_id

#: The id a create takes instead of a fresh one: set only by the gateway's batch
#: dispatch, around its own create, to the id it minted and stored the spec under.
#: No request field reaches it, so no caller chooses an id.
PRESET_ITEM_ID: contextvars.ContextVar[str] = contextvars.ContextVar("preset_item_id", default="")


def ledger_items_lifted() -> bool:
    """Whether the open-item caps are lifted (``limits_off.LEDGER_ITEMS``)."""
    return limits_off.lifted(limits_off.LEDGER_ITEMS) or limits_off.lifted(limits_off.WORK_LEDGER)


def new_item_id(slot_key: str) -> str:
    """The preset id (:data:`PRESET_ITEM_ID`) when one is set, else a fresh one."""
    item_id = PRESET_ITEM_ID.get()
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


def admit_create_on(slot_key: str, live: ConductorRecord) -> ConductorRecord:
    """``_admit_create_locked``'s two caps with the fabric on.

    Lifted, a goal cap equal to a shipped default (today's or an earlier one) is not
    one the user set unless a goal write marked it given (``concurrency_cap_set``);
    any other value is, larger or smaller.
    """
    lifted = ledger_items_lifted()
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
    cap = limits_off.unless_unshared(
        None, max_items_per_conductor(), UNSHARED_MAX_ITEMS_PER_CONDUCTOR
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
