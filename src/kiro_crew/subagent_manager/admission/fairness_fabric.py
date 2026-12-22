"""The runtime fabric's half of admission fairness: main's sub-agent cap for a start off
the sharing backend, and the memory floor and pressure hold judged for the backend a
start runs on.

Loaded only with the runtime fabric on: each ``_FairnessMixin`` seam in
``admission/fairness.py`` reads the switch first and imports this module only on that
branch. Every function takes the mixin as *fair*.
"""

from __future__ import annotations

import functools
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Mapping

from kiro_crew.limits_off import MEMORY_GATE, arriving, gateway_lifted, lifted, unless_unshared

from .start_backend import main_cap, spawn_backend

if TYPE_CHECKING:
    from .fairness import _FairnessMixin


def _row_backend(row: Any) -> str | None:
    """The backend a queued *row* (or a spawn's own) starts on, read once and kept on it
    under ``_start_backend``. Process-local, like ``_lane``: popped before ``spawn`` and
    left out of the store row (``taskq_build_record``). The unset marker is the key's
    absence, since ``None`` is an answer."""
    if "_start_backend" not in row:
        row["_start_backend"] = spawn_backend(row.get("_execution_context"), row.get("backend"))
    return row["_start_backend"]


def _judged_backend(
    fair: _FairnessMixin,
    row: Any,
    execution: Any,
    backend: str | None,
    shared_parent: str | None,
) -> str | None:
    """The backend a start is judged for: the one its queued *row* keeps
    (``_start_backend``), else, for a start that shares its parent's process
    (*shared_parent*, the parent's session key), that process's backend whatever the
    gateway's default is, else the one it starts on (:func:`_row_backend` for a *row*).
    So a shared start on a Kiro CLI parent keeps the floor and the pressure hold on a KAS
    gateway, at the gate, the pick and the release alike."""
    if row is not None and "_start_backend" in row:
        return row["_start_backend"]
    if shared_parent is not None:
        found = getattr(fair._manager._get_parent_runtime(shared_parent), "acp_backend", None)
        return found if isinstance(found, str) else None
    return _row_backend(row) if row is not None else spawn_backend(execution, backend)


def keep_start_backend(
    fair: _FairnessMixin,
    row: dict,
    execution: Any,
    backend: str | None,
    shared_parent: str | None,
) -> None:
    """Keep on the queue *row* of a start that shares its parent's process
    (*shared_parent*) that process's backend (:func:`_judged_backend`), so the pick judges
    it as the gate does. Any other row's backend is the pick's own read of the row
    (:func:`_row_backend`), the gate's answer too, so its row keeps main's shape."""
    if shared_parent is not None:
        row["_start_backend"] = _judged_backend(fair, None, execution, backend, shared_parent)


def resume_ready(fair: _FairnessMixin, row: Mapping[str, Any]) -> bool:
    """A resident run's resume (``entry_is_resident_resume``) that may take its slot back
    now: its run does not wait for main's sub-agent cap, asked as a nested start on the
    backend the run started on (its kept ``start_backend``). Where the gateway keeps
    main's auto cap nothing more is read. A held one stays queued in its place, and
    neither the pump's resume phase nor the pick hands it out."""
    if not fair.entry_is_resident_resume(row):
        return False
    run = fair._manager._agents.get(str(row.get("_resume_id") or ""))
    if run is None or not unless_unshared(None, 1, 0):
        return True
    return not waits_for_main_cap(fair, {"_start_backend": run.start_backend(spawn_backend)}, True)


def waits_for_main_cap(
    fair: _FairnessMixin, row: Any, child: bool, memo: dict | None = None
) -> bool:
    """Whether a start waits for main's sub-agent cap (``main_cap``): the capacity view
    read at that cap, so a root keeps main's child reserve (``root_slot``) and a nested
    start takes any slot (``any_slot``), as on main. Only main-capped runs count against
    it: a running sub-agent that is not (KAS, ``main_cap`` None) is bounded by the
    gateway's own cap alone, so it never holds a main-capped start.

    Never where the gateway keeps main's auto cap (``unless_unshared``: a claude or codex
    gateway), which its own cap already holds. *memo*, one per pick, reads that test,
    each start backend's cap, the running walk and the view once for every row the pick
    asks about. *row* (a queued row, or the spawn's own) keeps its start backend
    (:func:`_row_backend`)."""
    memo = {} if memo is None else memo
    if "capped" not in memo:
        memo["capped"] = unless_unshared(None, 1, 0) and functools.cache(main_cap)
    if not memo["capped"]:
        return False
    cap = memo["capped"](_row_backend(row))
    if not cap:
        return False
    if "free" not in memo:
        memo["view"] = fair.capacity_view()
        memo["free"] = sum(
            not (run.done or run.queued or run._slot_released)
            and memo["capped"](run.start_backend(spawn_backend)) is None
            for run in fair._manager._agents.values()
        )
    view = replace(memo["view"], cap_total=cap, lifted_from=None)
    view = replace(view, running=view.running - memo["free"])
    return not (view.any_slot if child else view.root_slot)


def held_in_place(fair: _FairnessMixin, params: Mapping[str, Any], memo: dict) -> bool:
    """Whether the pick passes over *params*: a resident resume (one the resume phase
    did not hand out waits in its place) or a start that waits for main's sub-agent cap.
    *memo* is one per pick (:func:`waits_for_main_cap`)."""
    if fair.entry_is_resident_resume(params):
        return True
    return waits_for_main_cap(fair, params, fair.entry_is_child(params), memo)


def floor_lifted_for(
    fair: _FairnessMixin,
    execution: Any,
    backend: str | None,
    shared_parent: str | None,
    floor_gb: float | None,
) -> bool:
    """``floor_lifted`` of *floor_gb* (the floor the gate prices from) judged for the
    backend the spawn starts on (:func:`_judged_backend`). Never while the host is below
    main's danger line (``fabric_engine_capacity``): the spawn waits on main's floor there."""
    from kiro_crew.agent_budget import AGENT_BUDGET

    with arriving(_judged_backend(fair, None, execution, backend, shared_parent)):
        lifted_here = bool(fair.floor_lifted(floor_gb))  # type: ignore[attr-defined]
    return lifted_here and not AGENT_BUDGET.capacity.below_line()


def pressure_for(
    fair: _FairnessMixin,
    memo: dict,
    execution: Any,
    backend: str | None,
    floor_gb: float | None,
    row: Any,
    shared_parent: str | None = None,
) -> int | None:
    """The pressure hold's level for a root start on its own backend, read once per
    backend in *memo* (a pump pass keeps one). Not read where that backend's floor is
    lifted, so a KAS start leaves the gateway-wide episode and held rows alone. Where the
    gateway lifts no floor (a claude or codex gateway) no arrival can (``arriving`` only
    takes lifts away): every start reads the hold, once. The backend is the one the start
    is judged for (:func:`_judged_backend`): a queued *row*'s kept one, so the pick asks
    what the gate asked."""
    if "lifts" not in memo:
        memo["lifts"] = gateway_lifted(MEMORY_GATE)
    start_backend = None
    if memo["lifts"]:
        start_backend = _judged_backend(fair, row, execution, backend, shared_parent)
    if start_backend not in memo:
        with arriving(start_backend):
            read = not lifted(MEMORY_GATE)
            memo[start_backend] = (
                fair._manager._memory_pressure_hold(floor_gb=floor_gb) if read else None
            )
    return memo[start_backend]
