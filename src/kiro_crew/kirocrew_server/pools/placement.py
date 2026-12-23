"""Which runner a lease goes to, and why: the placement decision, with its trace.

Pure: it reads :class:`PoolView` snapshots and returns a :class:`Plan` with one
:class:`Step` per pool tried. The lease service runs it under the store lock to
place a lease, and the API runs it to say where a lease would go now, so both
say the same thing for the same state.

Pools are tried in the order asked. A pool is skipped when it does not admit the
person, already holds their per-person cap, or is at or above its ``spill_at``
share of slots in use; a pool none of whose runners could ever meet the
requirement is ``unsatisfiable`` (naming the first fact missing), and one whose
matching runners are all busy or offline is ``full``. Otherwise the pool's
strategy picks among its matching runners with a free slot, and the first pool
that picks one wins.

A lease asked through a compute group is placed balanced instead
(:func:`plan_balanced`): it goes to the kind of runner (OS and architecture)
with the most free slots, in the pool with the most of them, so the kinds
that are scarce stay free for the work that needs them.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence

from kiro_crew.kirocrew_server.pools.model import (
    STRATEGY_FIRST_FREE,
    STRATEGY_LEAST_LOADED,
    STRATEGY_ROUND_ROBIN,
    STRATEGY_WEIGHTED,
    PoolError,
    PoolSettings,
    Requires,
)

#: Stable step codes: the portal and the gateway translate them.
STEP_PLACED = "placed"
STEP_NOT_MEMBER = "not_member"
STEP_PERSON_CAP = "person_cap"
STEP_SPILL = "spill"
STEP_FULL = "full"
STEP_UNSATISFIABLE = "unsatisfiable"
STEP_CONFLICT = "conflict"


@dataclass(frozen=True)
class Candidate:
    """A runner of a pool as placement sees it."""

    id: str
    name: str
    capacity: int
    used: int
    online: bool
    labels: tuple[str, ...] = ()
    facts: Mapping[str, Any] = field(default_factory=dict)
    weight: int = 1
    #: Whether autoscaling could add more runners like it (counts for "ever").
    draining: bool = False

    @property
    def free(self) -> int:
        return max(0, self.capacity - self.used)


@dataclass(frozen=True)
class PoolView:
    id: str
    name: str
    settings: PoolSettings
    admits: bool
    runners: tuple[Candidate, ...]
    #: Leases the person already holds here, and the round-robin cursor.
    person_load: int = 0
    cursor: int = -1


@dataclass(frozen=True)
class Step:
    pool: str
    outcome: str
    runner: str = ""
    used: int = 0
    capacity: int = 0
    #: For ``unsatisfiable`` and ``conflict``: what no runner has.
    missing: str = ""

    def to_public(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "pool": self.pool,
            "outcome": self.outcome,
            "used": self.used,
            "capacity": self.capacity,
        }
        if self.runner:
            out["runner"] = self.runner
        if self.missing:
            out["missing"] = self.missing
        return out


@dataclass
class Plan:
    pool: str = ""
    runner: str = ""
    steps: list[Step] = field(default_factory=list)
    #: The round-robin cursor to store for ``pool`` when this plan is taken.
    cursor: Optional[int] = None

    @property
    def placed(self) -> bool:
        return bool(self.runner)

    @property
    def unsatisfiable(self) -> bool:
        """No pool tried could ever take the lease, so waiting is pointless."""
        return bool(self.steps) and all(
            s.outcome in (STEP_UNSATISFIABLE, STEP_CONFLICT, STEP_NOT_MEMBER) for s in self.steps
        )

    def to_public(self) -> dict[str, Any]:
        return {
            "placed": self.placed,
            "pool": self.pool or None,
            "runner": self.runner or None,
            "steps": [s.to_public() for s in self.steps],
        }


def plan(
    pools: Sequence[PoolView],
    requires: Requires,
    *,
    rng: Callable[[], float] = random.random,
) -> Plan:
    """Where a lease needing ``requires`` would start now, trying ``pools`` in order."""
    result = Plan()
    for pool in pools:
        used = sum(r.used for r in pool.runners if r.online)
        capacity = sum(r.capacity for r in pool.runners if r.online)
        if not pool.admits:
            result.steps.append(Step(pool.id, STEP_NOT_MEMBER, used=used, capacity=capacity))
            continue
        try:
            need = pool.settings.requires.tighten(requires)
        except PoolError as exc:
            result.steps.append(Step(pool.id, STEP_CONFLICT, missing=str(exc).split(": ", 1)[-1]))
            continue
        cap = pool.settings.per_person
        if cap and pool.person_load >= cap:
            result.steps.append(Step(pool.id, STEP_PERSON_CAP, used=used, capacity=capacity))
            continue
        if capacity and used < capacity and used * 100 >= pool.settings.spill_at * capacity:
            result.steps.append(Step(pool.id, STEP_SPILL, used=used, capacity=capacity))
            continue
        matching = [r for r in pool.runners if not need.missing(r.facts, r.labels)]
        if not matching and not _scalable(pool, need):
            missing = (
                need.missing(pool.runners[0].facts, pool.runners[0].labels)
                if pool.runners
                else "a runner"
            )
            result.steps.append(
                Step(pool.id, STEP_UNSATISFIABLE, used=used, capacity=capacity, missing=missing)
            )
            continue
        free = [r for r in matching if r.online and not r.draining and r.free > 0]
        if not free:
            result.steps.append(Step(pool.id, STEP_FULL, used=used, capacity=capacity))
            continue
        runner, cursor = _pick(pool, free, rng)
        result.steps.append(
            Step(pool.id, STEP_PLACED, runner=runner.id, used=used, capacity=capacity)
        )
        result.pool, result.runner, result.cursor = pool.id, runner.id, cursor
        return result
    return result


def _scalable(pool: PoolView, need: Requires) -> bool:
    """Whether autoscaling could bring a runner that meets ``need``.

    Only a requirement the pool's own requirement already implies is one its
    autoscaler's runners meet: the pool promises those facts of every runner it
    adds, and nothing else.
    """
    if not pool.settings.autoscale.max:
        return False
    try:
        return pool.settings.requires.tighten(need) == pool.settings.requires
    except PoolError:
        return False


def _pick(
    pool: PoolView, free: list[Candidate], rng: Callable[[], float]
) -> tuple[Candidate, Optional[int]]:
    strategy = pool.settings.strategy
    ordered = sorted(free, key=lambda r: (r.name, r.id))
    if strategy == STRATEGY_FIRST_FREE:
        return ordered[0], None
    if strategy == STRATEGY_ROUND_ROBIN:
        order = sorted(pool.runners, key=lambda r: (r.name, r.id))
        ids = {r.id for r in free}
        for step in range(1, len(order) + 1):
            index = (pool.cursor + step) % len(order)
            if order[index].id in ids:
                return order[index], index
        return ordered[0], None
    if strategy == STRATEGY_WEIGHTED:
        # Weight times free slots, so a runner's share shrinks as it fills.
        weights = [r.weight * r.free for r in ordered]
        mark = rng() * sum(weights)
        for runner, weight in zip(ordered, weights):
            if mark < weight:
                return runner, None
            mark -= weight
        return ordered[-1], None
    if strategy == STRATEGY_LEAST_LOADED:
        return min(ordered, key=lambda r: (r.used / r.capacity, r.name, r.id)), None
    raise ValueError(f"unknown strategy {strategy!r}")


def _free_matching(pool: PoolView, requires: Requires) -> list[Candidate]:
    """The runners of ``pool`` that could take a lease needing ``requires`` now."""
    if not pool.admits:
        return []
    try:
        need = pool.settings.requires.tighten(requires)
    except PoolError:
        return []
    cap = pool.settings.per_person
    if cap and pool.person_load >= cap:
        return []
    used = sum(r.used for r in pool.runners if r.online)
    capacity = sum(r.capacity for r in pool.runners if r.online)
    if capacity and used < capacity and used * 100 >= pool.settings.spill_at * capacity:
        return []
    return [
        r
        for r in pool.runners
        if r.online and not r.draining and r.free > 0 and not need.missing(r.facts, r.labels)
    ]


def _kind(runner: Candidate) -> tuple[str, str]:
    return (str(runner.facts.get("os") or ""), str(runner.facts.get("arch") or ""))


def plan_balanced(
    pools: Sequence[PoolView],
    requires: Requires,
    *,
    rng: Callable[[], float] = random.random,
) -> Plan:
    """:func:`plan`, sent where the most capacity is free.

    Of the kinds of runner (OS and architecture) free to take the lease now,
    the one with the most free slots is chosen (the first in pool order on a
    tie), and the pools are tried most free slots of that kind first. With
    nothing free, it is :func:`plan` as asked, so a wait or a refusal reads the
    same.
    """
    free: dict[tuple[str, str], int] = {}
    by_pool: dict[str, dict[tuple[str, str], int]] = {}
    for pool in pools:
        for runner in _free_matching(pool, requires):
            kind = _kind(runner)
            free[kind] = free.get(kind, 0) + runner.free
            here = by_pool.setdefault(pool.id, {})
            here[kind] = here.get(kind, 0) + runner.free
    if not free:
        return plan(pools, requires, rng=rng)
    best = max(free, key=lambda k: free[k])
    os_name, arch = best
    try:
        need = requires.tighten(
            Requires(os=(os_name,) if os_name else (), arch=(arch,) if arch else ())
        )
    except PoolError:
        return plan(pools, requires, rng=rng)
    ordered = sorted(pools, key=lambda p: -by_pool.get(p.id, {}).get(best, 0))
    return plan(ordered, need, rng=rng)
