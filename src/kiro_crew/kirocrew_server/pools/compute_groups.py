"""Compute groups: how runner pools are shared with people.

A pool is infrastructure: the runners an admin enrolled or registered, with
their holds and scaling. A **compute group** is what people are given: a name
(the first start makes *Default*, every pool shared with everyone), the pools it
holds in the order a lease tries them (or every pool, so one made later joins),
and who may use it. A member may place a lease on a pool when a group that
admits them holds it; an admin may use every pool; the desktops' pool keeps its
own rule, since a desktop runs only its own member's work
(:func:`~kiro_crew.kirocrew_server.pools.leases.admits`).

A group whose runners are of several kinds is offered **split** (unless an admin
turns ``split`` off): one choice per operating system and architecture, named
``Default · arm64 · macOS``, so a chat lands on the kind it was started on. A
choice is a *target*: ``g-<id>`` for the whole group, ``g-<id>-<variant>`` for
one kind, where the variant is a digest of the kind (:func:`variant_key`), so a
target fits the ids a client keeps (``[A-Za-z0-9_-]``) whatever the kind's
spelling. A lease names targets where it names pools
(``POST /api/v1/leases`` ``pools``); :func:`expand` turns them into the
group's pools and the kind's ``os``/``arch`` requirement.

Everything here runs under the store (``store.call``).
"""

from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass
from typing import Any, Iterable, Optional, Sequence

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.pools import model
from kiro_crew.kirocrew_server.pools.store_compute_groups import ComputeGroup
from kiro_crew.kirocrew_server.store import GRANTEE_GROUP, GRANTEE_MEMBER, Member

VARIANT_CHARS = 8
TARGET_RE = re.compile(
    r"(g-[a-z2-7]{%d})(?:-([a-z2-7]{%d}))?" % (ids.SHORT_ID_CHARS, VARIANT_CHARS)
)

# How a split group's whole-group choice reads, beside its kinds' choices.
ANY_KIND = "Any OS"


class TargetError(Exception):
    """A target this member may not use, or that names nothing this server has."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class Variant:
    """One kind of runner in a group: its operating system and architecture."""

    os: str
    arch: str

    @property
    def key(self) -> str:
        return variant_key(self.os, self.arch)

    @property
    def label(self) -> str:
        return model.facts_label({"os": self.os, "arch": self.arch}) or "unknown"

    def requires(self) -> model.Requires:
        return model.Requires(
            os=(self.os,) if self.os else (), arch=(self.arch,) if self.arch else ()
        )


@dataclass(frozen=True)
class Target:
    """What a member may pick: a group, or one kind of runner in it."""

    id: str
    name: str
    group: ComputeGroup
    variant: Optional[Variant]
    pool_ids: tuple[str, ...]


def variant_key(os_name: str, arch: str) -> str:
    """The fixed-length digest that names one kind of runner in a target id."""
    digest = hashlib.sha256(f"{os_name}\0{arch}".encode("utf-8")).digest()
    return base64.b32encode(digest).decode("ascii").lower()[:VARIANT_CHARS]


def target_id(group_id: str, variant: Optional[Variant] = None) -> str:
    return f"{group_id}-{variant.key}" if variant else group_id


def is_target(value: object) -> bool:
    return isinstance(value, str) and TARGET_RE.fullmatch(value) is not None


def group_admits(store: Any, group: ComputeGroup, member: Member) -> bool:
    """Whether ``member`` may use ``group``: an admin, everyone, or named or in a named group."""
    if not member.is_active:
        return False
    if member.is_admin or group.everyone:
        return True
    named = {(m.grantee_type, m.grantee) for m in store.compute_group_members(group.id)}
    if (GRANTEE_MEMBER, member.id) in named:
        return True
    return any((GRANTEE_GROUP, key) in named for key in member.group_keys)


def group_pool_ids(store: Any, group: ComputeGroup) -> tuple[str, ...]:
    """The pools ``group`` holds, in the order a lease tries them.

    Every pool but the desktops' when it holds them all: the static runners'
    first, then the rest by name.
    """
    if not group.all_pools:
        return group.pool_ids
    desktops = store.desktop_pool_id()
    static = store.static_pool_id()
    found = [p.id for p in store.pools() if p.id != desktops]
    return tuple(sorted(found, key=lambda p: p != static))


def shared_pool_ids(store: Any, member: Member) -> set[str]:
    """Every pool a group that admits ``member`` holds."""
    out: set[str] = set()
    for group in store.compute_groups():
        if group_admits(store, group, member):
            out.update(group_pool_ids(store, group))
    return out


def shared_runners(store: Any, pool_ids: Iterable[str]) -> list[Any]:
    """The active runners serving ``pool_ids``, desktops (each one person's) left out."""
    wanted = set(pool_ids)
    return [
        r
        for r in store.runners()
        if r.pool_id in wanted and r.status == "active" and not r.owner_id
    ]


def target_runners(store: Any, target: Target) -> list[Any]:
    """The active runners a lease on ``target`` may reach: of its kind when it names one."""
    runners = shared_runners(store, target.pool_ids)
    if target.variant is None:
        return runners
    return [r for r in runners if _kind(r) == target.variant]


def _kind(runner: Any) -> Variant:
    return Variant(str(runner.facts.get("os") or ""), str(runner.facts.get("arch") or ""))


def variants_of(runners: Iterable[Any]) -> list[Variant]:
    """The kinds of runner among ``runners``, in a stable order."""
    seen = {_kind(r) for r in runners}
    return sorted(seen, key=lambda v: (v.os, v.arch))


def targets_of(store: Any, group: ComputeGroup) -> list[Target]:
    """``group`` as a member is offered it: when split, the whole group then one per kind.

    The whole group's target takes any kind and is placed where the most
    capacity is free, for work that does not mind which OS it runs on.

    A group whose only pool is the static runners' offers nothing until a
    runner serves it; any other pool may scale up from none, so it is offered.
    """
    pools = group_pool_ids(store, group)
    runners = shared_runners(store, pools)
    static = store.static_pool_id()
    if not runners and not any(p != static for p in pools):
        return []
    kinds = variants_of(runners)
    if not group.split or len(kinds) < 2:
        return [Target(group.id, group.name, group, None, pools)]
    whole = Target(group.id, f"{group.name} · {ANY_KIND}", group, None, pools)
    return [whole] + [
        Target(target_id(group.id, v), f"{group.name} · {v.label}", group, v, pools) for v in kinds
    ]


def member_targets(store: Any, member: Member) -> list[Target]:
    """Every target ``member`` may pick, groups in their order."""
    out: list[Target] = []
    for group in store.compute_groups():
        if group_admits(store, group, member):
            out.extend(targets_of(store, group))
    return out


def resolve(store: Any, member: Member, value: str) -> Target:
    """The target ``value`` names, for ``member``; :class:`TargetError` otherwise."""
    found = TARGET_RE.fullmatch(value)
    group = store.compute_group(found.group(1)) if found else None
    if found is None or group is None or not group_admits(store, group, member):
        raise TargetError(404, "pool_not_found", f"No pool or group {value} that you may use.")
    pools = group_pool_ids(store, group)
    key = found.group(2)
    if not key:
        return Target(group.id, group.name, group, None, pools)
    kind = next((v for v in variants_of(shared_runners(store, pools)) if v.key == key), None)
    if kind is None:
        raise TargetError(
            409,
            "variant_gone",
            f"{group.name} has no runner of that kind any more. Pick another of its choices.",
        )
    return Target(value, f"{group.name} · {kind.label}", group, kind, pools)


def target_name(store: Any, value: str) -> Optional[str]:
    """A target's name as a person reads it, for anyone; ``None`` when it names nothing."""
    found = TARGET_RE.fullmatch(value)
    group = store.compute_group(found.group(1)) if found else None
    if found is None or group is None:
        return None
    key = found.group(2)
    if not key:
        return group.name
    kind = next(
        (
            v
            for v in variants_of(shared_runners(store, group_pool_ids(store, group)))
            if v.key == key
        ),
        None,
    )
    return f"{group.name} · {kind.label}" if kind else group.name


@dataclass(frozen=True)
class Expanded:
    """A lease's pools once its targets are opened up, and what its targets add to ``requires``."""

    pools: tuple[str, ...]
    requires: model.Requires
    #: Pools only a group brought: a borrowed runner skips those that lend none.
    from_groups: frozenset[str]
    #: The tightest ``max_idle_minutes`` of the groups named; 0 when none sets one.
    max_idle_minutes: int = 0


def expand(store: Any, member: Member, asked: Sequence[str]) -> Expanded:
    """Open the groups among ``asked`` into their pools, keeping the order.

    A pool named outright stays as it is. When every name is one kind of a
    group, the lease needs one of those kinds (``os`` and ``arch`` from them);
    a whole group or a pool among them asks no kind.
    """
    pools: list[str] = []
    direct: set[str] = set()
    kinds: list[Variant] = []
    any_kind = False
    idle_caps: list[int] = []
    for value in asked:
        if not is_target(value):
            if value not in pools:
                pools.append(value)
            direct.add(value)
            any_kind = True
            continue
        target = resolve(store, member, value)
        idle_caps.append(target.group.max_idle_minutes)
        if target.variant is None:
            any_kind = True
        else:
            kinds.append(target.variant)
        pools.extend(p for p in target.pool_ids if p not in pools)
    need = model.Requires()
    if kinds and not any_kind:
        need = model.Requires(
            os=tuple(dict.fromkeys(v.os for v in kinds if v.os)),
            arch=tuple(dict.fromkeys(v.arch for v in kinds if v.arch)),
        )
    return Expanded(
        tuple(pools),
        need,
        frozenset(p for p in pools if p not in direct),
        model.tightest_idle(*idle_caps),
    )


__all__ = [
    "TARGET_RE",
    "Expanded",
    "Target",
    "TargetError",
    "Variant",
    "expand",
    "group_admits",
    "group_pool_ids",
    "is_target",
    "member_targets",
    "resolve",
    "shared_pool_ids",
    "shared_runners",
    "target_id",
    "target_name",
    "target_runners",
    "targets_of",
    "variant_key",
    "variants_of",
]
