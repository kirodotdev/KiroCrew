"""The work-ledger writer's runtime-fabric part, loaded only with the switch on.

:mod:`kiro_crew.work_ledger_writes` keeps main's admission and main's id minting; its
on-only helpers (``_new_item_id_on``, ``_admit_create_on``) import this module only with
``edition_locks.runtime_fabric_on()`` true. Here: whether the open-item caps are lifted,
the id a batch dispatch preset, the report a settle write was judged for, whether a
``done`` is the one its item holds, and which ledger write a full replay table lets go. It
imports nothing of the store's family, which reaches the product through its two named
modules only.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
from collections.abc import Mapping, MutableMapping, Sequence
from typing import Any

from kiro_crew import limits_off

#: The id a create takes instead of a fresh one: set only by the gateway's batch
#: dispatch, around its own create, to the id it minted and stored the spec under.
#: No request field reaches it, so no caller chooses an id.
PRESET_ITEM_ID: contextvars.ContextVar[str] = contextvars.ContextVar("preset_item_id", default="")


#: What a worker's report writes on its item: together, which report it is.
_REPORT_FIELDS = (
    "status",
    "reason",
    "wake_at",
    "summary",
    "artifacts",
    "pr",
    "discussion",
    "deliverables",
    "last_report_at",
    "received_at",
)


def report_identity(row: Mapping[str, Any]) -> str:
    """One id for the report *row* (an item's stored dict, or its read row) holds.

    Its whole content, since stamps have whole-second resolution: a correction filed in
    the same second is another report.
    """
    held = {name: row.get(name) or None for name in _REPORT_FIELDS}
    return hashlib.sha256(json.dumps(held, sort_keys=True).encode("utf-8")).hexdigest()


#: The event of a passed acceptance: its kind and its text.
_PASSED = ("verdict", "pass")


def held_done(item: Any, events: Sequence[Any], report: Mapping[str, Any]) -> Any | None:
    """The event of the ``done`` *item* holds, when *report*, a ``done`` as the route checked
    it, is that one sent again; else ``None``.

    It is when it would leave the item as it is and nothing was written on it since but a
    ``pass`` or an ``ask``, which answer no worker: after a decision, a steer or a ``fail``
    the same words are a new answer. Never with deliverables, each report of which wakes the
    conductor.
    """
    said = (e for e in reversed(events) if e.kind != "ask" and (e.kind, e.text) != _PASSED)
    newest = next(said, None)
    same = (
        item.status == report["status"]
        and item.summary == report["summary"]
        and item.artifacts == (report.get("artifacts") or {})
        and report.get("pr") in (None, item.pr)
        and item.discussion == report["discussion"]
        and not report["deliverables"]
        and report.get("wake_at") is None  # the store refuses one on a ``done``
    )
    return newest if same and newest is not None and newest.kind == "report" else None


#: The replay table's ops that write a work ledger.
_LEDGER_OPS = frozenset({"work_report", "work_ledger_record"})


def make_room(
    kept: MutableMapping[tuple[str, str, str], Any], caller: str, own_most: int, most: int
) -> None:
    """On a full replay table (*kept*, ``session_control_replay``) let the ledger write that
    finished first go: *caller*'s own when it holds *own_most* replies, anyone's when the
    table holds *most*.

    A ledger write's caller waits for its answer, or gives up, before its next one, so only
    a newest write can be sent again. A running write and a session control reply stay.
    """
    own = sum(key[1] == caller for key in kept) >= own_most
    if not own and len(kept) < most:
        return
    finished = [
        (reply.finished_at, key)
        for key, reply in kept.items()
        if key[0] in _LEDGER_OPS and reply.finished_at is not None and (key[1] == caller or not own)
    ]
    if finished:
        del kept[min(finished)[1]]


def newest_events(events: Sequence[Any], cap: int) -> list[Any]:
    """The newest *cap* of *events*, and a person's steer no decision has answered yet
    in place of the oldest of them, however many reports came after it. The store's log
    and the crew-log fold (events as dicts) both cut by it, so a rebuild agrees."""

    def kind(event: Any) -> str:
        return str(event["kind"] if isinstance(event, dict) else event.kind)

    kept = list(events[-cap:])
    asks = [event for event in events if kind(event) in ("steer", "decision")]
    if asks and kind(asks[-1]) == "steer" and asks[-1] not in kept:
        kept[0] = asks[-1]
    return kept


class JudgedBar(dict[str, Any]):
    """The ``acceptance`` of a settle's verdict or close, with the report it was judged for.

    The bar the evaluator measured, plus the :func:`report_identity` of the ``done`` it
    answered. The record route builds it (``pop_settle_marks``) and the store reads it
    under the item lock (:meth:`report_replaced`); to everything between it is the bar.
    """

    def __init__(self, bar: dict[str, Any], report: str) -> None:
        super().__init__(bar)
        self.report = report

    def report_replaced(self, item: Any) -> bool:
        """Whether *item*'s worker reported again after that ``done``."""
        return item.status != "done" or report_identity(item.to_dict()) != self.report


def ledger_items_lifted() -> bool:
    """Whether the open-item caps are lifted (``limits_off.LEDGER_ITEMS``)."""
    return limits_off.lifted(limits_off.LEDGER_ITEMS)
