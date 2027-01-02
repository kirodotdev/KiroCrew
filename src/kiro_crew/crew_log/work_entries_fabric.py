"""Several work-board entries appended as one group and acknowledged once.

The list form of :func:`~kiro_crew.crew_log.emit_surfaces.on_work_recorded`, for a route
that owes more than one entry for an item (a settle's verdict and close): one writer job,
one write and one flush for them, where an entry at a time waits for the writer once per
entry.

Fabric-only: imported only from the runtime fabric's own write routes.
"""

from __future__ import annotations

import functools
import threading
from collections.abc import Sequence
from typing import Any

# Modules, not names: the emitter's facade hands a patch to its owner modules, and a name
# bound here would keep what it held when this module was imported.
from kiro_crew.crew_log import emit_runtime, emit_state


def on_work_recorded_together(
    session_id: str, payloads: Sequence[dict[str, Any]], *, timeout: float = 5.0
) -> bool:
    """Append *payloads*, entries of ONE board, as one group; whether they landed.

    ``on_work_recorded``'s contract for the whole group: this waits, ``False`` is final,
    and an append the writer had started is waited to its end. The group is checked
    before a byte of it is written, so a refusal leaves none of it. A power cut inside the
    write can leave its first entries: each stands alone, as if the rest was never sent.
    """
    if not session_id or not emit_state.enabled():
        return False
    from kiro_crew import session_ledger
    from kiro_crew.crew_log import late_writes, writer_groups
    from kiro_crew.crew_log.waited_units_fabric import note_waited

    landed = threading.Event()
    gate = threading.Lock()
    outcome = {"ok": False, "abandoned": False, "handed_on": False}
    by = str(payloads[0].get("by") or "")
    if not writer_groups.known(session_id):
        late_writes.note_writer_slot(session_id)
    slot = writer_groups.slot_of(session_id)
    folds = late_writes.folds_fed_by("work/recorded")
    members: list[dict[str, Any]] = [{"type": "work/recorded", "data": data} for data in payloads]

    def _land(unit: str, requeued: bool = False) -> None:
        with gate:
            if outcome["abandoned"]:
                return
            moved = "appending work/recorded under the unit its slot moved to"
            if late_writes.hand_to_carrier(
                slot, unit, folds, _land, moved, landed.set, requeued=requeued
            ):
                outcome["handed_on"] = True
                return
            log = emit_runtime._handle(unit)
            if log is not None:
                entries = log.append_many(members, src=emit_state._SRC_GATEWAY)
                # Published only once the group has landed, and the folds woken after it:
                # ``on_work_recorded`` gives the reasons.
                session_ledger.note_work_unit_recorded(by, unit)
                for entry, data in zip(entries, payloads):
                    emit_state._note_eager(entry, "work/recorded", unit, data)
                outcome["ok"] = True
        landed.set()

    def _finished() -> None:
        if not outcome["handed_on"]:
            landed.set()

    note_waited(session_id, timeout)
    # A job the writer drops ends too, so its end alone releases this waiter.
    emit_runtime._submit(
        functools.partial(_land, session_id),
        "appending work/recorded",
        session_id,
        after=_finished,
    )
    if landed.wait(timeout):
        return outcome["ok"]
    with gate:
        if outcome["ok"]:
            return True
        outcome["abandoned"] = True
    return False
