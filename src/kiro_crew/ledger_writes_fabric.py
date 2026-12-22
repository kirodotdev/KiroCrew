"""The work-ledger writer's runtime-fabric part, loaded only with the switch on.

:mod:`kiro_crew.work_ledger_writes` keeps main's admission and main's id minting; its
on-only helpers (``_new_item_id_on``, ``_admit_create_on``) import this module only with
``edition_locks.runtime_fabric_on()`` true. Here: whether the open-item caps are lifted,
the id a batch dispatch preset, and the report a settle write was judged for. It imports nothing of the store's family, which
reaches the product through its two named modules only.
"""

from __future__ import annotations

import contextvars
from typing import Any

from kiro_crew import limits_off

#: The id a create takes instead of a fresh one: set only by the gateway's batch
#: dispatch, around its own create, to the id it minted and stored the spec under.
#: No request field reaches it, so no caller chooses an id.
PRESET_ITEM_ID: contextvars.ContextVar[str] = contextvars.ContextVar("preset_item_id", default="")


class JudgedBar(dict[str, Any]):
    """The ``acceptance`` of a settle's verdict or close, with the report it was judged for.

    The bar the evaluator measured, plus the ``last_report_at`` of the ``done`` it
    answered. The record route builds it (``pop_settle_marks``) and the store reads it
    under the item lock (:meth:`report_replaced`); to everything between it is the bar.
    """

    def __init__(self, bar: dict[str, Any], report_at: str) -> None:
        super().__init__(bar)
        self.report_at = report_at

    def report_replaced(self, item: Any) -> bool:
        """Whether *item*'s worker reported again after that ``done``. The status is
        compared too: a stamp has whole-second resolution."""
        return item.status != "done" or item.last_report_at != self.report_at


def ledger_items_lifted() -> bool:
    """Whether the open-item caps are lifted (``limits_off.LEDGER_ITEMS``)."""
    return limits_off.lifted(limits_off.LEDGER_ITEMS) or limits_off.lifted(limits_off.WORK_LEDGER)
