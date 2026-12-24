"""Runner pools: settings, runner facts, requirements and the scale demand.

Pure: nothing here reads the store or the clock. :mod:`.placement` picks a
runner, :mod:`.store_pools` keeps the records and :mod:`.leases` drives a lease
through its states. Design: the shared runners RFC (``rfc-shared-runners``);
contract: ``docs/system-specs/modules/kirocrew-server.md`` section 4, Runner pools.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional

from kiro_crew.kirocrew_server.pools.runner_settings import ISOLATIONS

#: Placement strategies, in the order the portal lists them.
STRATEGY_LEAST_LOADED = "least_loaded"
STRATEGY_FIRST_FREE = "first_free"
STRATEGY_ROUND_ROBIN = "round_robin"
STRATEGY_WEIGHTED = "weighted"
STRATEGIES = (STRATEGY_LEAST_LOADED, STRATEGY_FIRST_FREE, STRATEGY_ROUND_ROBIN, STRATEGY_WEIGHTED)

#: ``container``: a runner holds several leases, each in its own container.
#: ``ephemeral``: a runner holds one lease, keeps its token in memory and exits
#: when the lease ends (an autoscaled pod or task).
ISOLATION_CONTAINER = "container"
ISOLATION_EPHEMERAL = "ephemeral"
POOL_ISOLATION = (ISOLATION_CONTAINER, ISOLATION_EPHEMERAL)

DEFAULT_HOLD_MINUTES = 60
DEFAULT_HOLD_MAX_MINUTES = 480
MAX_HOLD_MINUTES = 7 * 24 * 60
#: The longest a pool, group or person may let a lease idle before it is released.
MAX_IDLE_MINUTES = 10080
DEFAULT_HOLDS_PER_PERSON = 3
DEFAULT_IDLE_MINUTES = 30
DEFAULT_SNAPSHOT_RETENTION_DAYS = 14
MAX_AUTOSCALE = 1000

#: Architecture and OS spellings a runner may report, folded to one name each.
_ARCH_ALIASES = {
    "amd64": "x86_64",
    "x64": "x86_64",
    "x86-64": "x86_64",
    "aarch64": "arm64",
    "armv8": "arm64",
}
_OS_ALIASES = {"darwin": "macos", "osx": "macos", "mac": "macos", "win32": "windows"}
_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,31}")
_LABEL_RE = re.compile(r"[a-z0-9][a-z0-9._=-]{0,62}")
#: Labels one runner or pool may carry.
MAX_LABELS = 32
#: The numeric facts a requirement may ask a minimum of.
NUMERIC_FACTS = ("cpu", "memory_gb", "gpu")
#: The facts a requirement may ask one of several values for.
CHOICE_FACTS = ("arch", "os")
#: The isolation types a lease may ask its runner for, one of several
#: (``pools.runner_settings``). Matched against the isolations an admin offers
#: the runner for (the ``isolations`` placement adds to its facts), never against
#: anything the runner reports.
LEASE_ISOLATIONS = ISOLATIONS
REQUIRE_KEYS = CHOICE_FACTS + NUMERIC_FACTS + ("labels", "isolation")


class PoolError(ValueError):
    """A pool setting or requirement this server refuses; ``field`` names it."""

    def __init__(self, field_name: str, message: str) -> None:
        super().__init__(f"{field_name}: {message}")
        self.field = field_name


def norm_arch(value: str) -> str:
    value = value.strip().lower()
    return _ARCH_ALIASES.get(value, value)


def norm_os(value: str) -> str:
    value = value.strip().lower()
    return _OS_ALIASES.get(value, value)


# -- facts -------------------------------------------------------------------------------


def runner_facts(raw: object) -> dict[str, Any]:
    """What a runner says it is, reduced to the facts placement reads.

    Unknown keys are dropped and each value is bounded, so a runner cannot grow
    its row or smuggle markup into the portal. A fact only ever narrows where a
    lease may go: which runners a person's lease may reach at all is the pool's
    membership and the token's labels, never a fact.
    """
    data = raw if isinstance(raw, Mapping) else {}
    out: dict[str, Any] = {}
    arch = data.get("arch")
    if isinstance(arch, str) and _TOKEN_RE.fullmatch(norm_arch(arch)):
        out["arch"] = norm_arch(arch)
    os_name = data.get("os")
    if isinstance(os_name, str) and _TOKEN_RE.fullmatch(norm_os(os_name)):
        out["os"] = norm_os(os_name)
    version = data.get("os_version")
    if isinstance(version, str) and re.fullmatch(r"[0-9A-Za-z._-]{1,32}", version):
        out["os_version"] = version
    for key in NUMERIC_FACTS:
        value = data.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if 0 <= value <= 1_000_000:
            out[key] = int(value) if key != "memory_gb" else round(float(value), 1)
    models = data.get("gpu_models")
    if isinstance(models, list):
        kept = [m[:64] for m in models[:8] if isinstance(m, str) and m.strip()]
        if kept:
            out["gpu_models"] = kept
    engine = data.get("engine")
    if isinstance(engine, str) and _TOKEN_RE.fullmatch(engine.lower()):
        out["engine"] = engine.lower()
    tools = data.get("tools")
    if isinstance(tools, Mapping):
        out["tools"] = {
            str(k)[:32]: str(v)[:32]
            for k, v in list(tools.items())[:16]
            if isinstance(v, (str, int, float)) and _TOKEN_RE.fullmatch(str(k).lower())
        }
    return out


#: An operating system's own spelling, by the name a runner's facts carry.
OS_NAMES = {"macos": "macOS", "linux": "Linux", "windows": "Windows"}


def facts_label(facts: Mapping[str, Any]) -> str:
    """``arm64 · macOS 15 · 2 GPU``: a runner's facts as a person reads them."""
    parts: list[str] = []
    if facts.get("arch"):
        parts.append(str(facts["arch"]))
    os_name = facts.get("os")
    if os_name:
        shown = OS_NAMES.get(str(os_name), str(os_name))
        version = facts.get("os_version")
        parts.append(f"{shown} {version}" if version else shown)
    if facts.get("gpu"):
        parts.append(f"{facts['gpu']} GPU")
    return " · ".join(parts)


# -- requirements ------------------------------------------------------------------------


@dataclass(frozen=True)
class Requires:
    """What a lease needs of its runner. Empty means any runner of the pool.

    ``arch``/``os`` are the allowed values (any when empty); ``cpu``,
    ``memory_gb`` and ``gpu`` are minimums; every one of ``labels`` must be on
    the runner; ``isolation`` names the isolation types the lease may run in,
    one of which the runner must be offered for (any when empty).
    """

    arch: tuple[str, ...] = ()
    os: tuple[str, ...] = ()
    cpu: int = 0
    memory_gb: float = 0
    gpu: int = 0
    labels: tuple[str, ...] = ()
    isolation: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        return self == Requires()

    def to_public(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key in REQUIRE_KEYS:
            value = getattr(self, key)
            if value:
                out[key] = list(value) if isinstance(value, tuple) else value
        return out

    @property
    def key(self) -> str:
        """A stable name for this requirement class: what waits and demand are grouped by."""
        parts = [
            f"{k}={','.join(v) if isinstance(v, list) else v}"
            for k, v in sorted(self.to_public().items())
        ]
        return ";".join(parts) or "any"

    def missing(self, facts: Mapping[str, Any], labels: Iterable[str]) -> str:
        """The first requirement ``facts``/``labels`` fail, as a short phrase; ``""`` when met."""
        if self.arch and facts.get("arch") not in self.arch:
            return "arch " + " or ".join(self.arch)
        if self.os and facts.get("os") not in self.os:
            return "os " + " or ".join(self.os)
        for key in NUMERIC_FACTS:
            want = getattr(self, key)
            if want and float(facts.get(key) or 0) < want:
                return f"{key} at least {want:g}"
        absent = sorted(set(self.labels) - set(labels))
        if absent:
            return "labels " + ", ".join(absent)
        offered = facts.get("isolations") or ()
        if self.isolation and not set(self.isolation) & set(offered):
            return "isolation " + " or ".join(self.isolation)
        return ""

    def isolation_on(self, offered: Iterable[str]) -> str:
        """The isolation a lease needing this runs in on a runner ``offered`` these.

        The first of :attr:`isolation` the runner is offered for, else the
        runner's own first (its primary); ``""`` when it is offered for none.
        """
        offered = tuple(offered)
        for wanted in self.isolation:
            if wanted in offered:
                return wanted
        return offered[0] if offered and not self.isolation else ""

    def tighten(self, other: "Requires") -> "Requires":
        """Both requirements at once; :class:`PoolError` when no runner could meet both."""

        def choice(name: str, a: tuple[str, ...], b: tuple[str, ...]) -> tuple[str, ...]:
            if not a or not b:
                return a or b
            both = tuple(v for v in a if v in b)
            if not both:
                raise PoolError(name, f"needs {' or '.join(a)} and {' or '.join(b)} at once")
            return both

        return Requires(
            arch=choice("requires.arch", self.arch, other.arch),
            os=choice("requires.os", self.os, other.os),
            cpu=max(self.cpu, other.cpu),
            memory_gb=max(self.memory_gb, other.memory_gb),
            gpu=max(self.gpu, other.gpu),
            labels=tuple(sorted(set(self.labels) | set(other.labels))),
            isolation=choice("requires.isolation", self.isolation, other.isolation),
        )


def system_tags(facts: Mapping[str, Any]) -> tuple[str, ...]:
    """The tags every runner carries from what it reports: ``os=``, ``arch=`` and ``gpu``.

    A lease asks for them as labels like any other (``requires.labels``), so a
    profile can say ``os=macos`` without anyone tagging each Mac by hand.
    """
    out: list[str] = []
    os_name = facts.get("os")
    if isinstance(os_name, str) and os_name.strip():
        out.append(f"os={norm_os(os_name)}")
    arch = facts.get("arch")
    if isinstance(arch, str) and arch.strip():
        out.append(f"arch={norm_arch(arch)}")
    gpu = facts.get("gpu")
    if isinstance(gpu, (int, float)) and not isinstance(gpu, bool) and gpu > 0:
        out.append("gpu")
    return tuple(t for t in out if _LABEL_RE.fullmatch(t))


#: Labels only a runner's facts give it (:func:`system_tags`): an admin's may not claim them.
_TAG_LABEL_RE = re.compile(r"(os|arch)=.*|gpu")


def parse_labels(raw: object, where: str, *, own: bool = False) -> tuple[str, ...]:
    """Labels: at most 32, each a label token, folded to lower case and sorted.

    ``own`` is for labels an admin sets on a runner or pool, which may not be a
    tag its facts decide (``os=``, ``arch=``, ``gpu``): a label saying ``os=macos``
    on a Linux runner would send macOS work to it.
    """
    labels = raw or []
    if not isinstance(labels, list) or len(labels) > MAX_LABELS:
        raise PoolError(where, f"must be a list of at most {MAX_LABELS}")
    for label in labels:
        if not isinstance(label, str) or not _LABEL_RE.fullmatch(label.strip().lower()):
            raise PoolError(where, "a label is letters, digits, '.', '_', '=' or '-'")
        if own and _TAG_LABEL_RE.fullmatch(label.strip().lower()):
            raise PoolError(where, f"{label.strip().lower()} comes from what the runner reports")
    return tuple(sorted({label.strip().lower() for label in labels}))


def parse_requires(raw: object, where: str = "requires") -> Requires:
    if raw is None:
        return Requires()
    if not isinstance(raw, Mapping):
        raise PoolError(where, "must be an object")
    unknown = sorted(set(raw) - set(REQUIRE_KEYS))
    if unknown:
        raise PoolError(where, f"unknown keys {', '.join(unknown)}")

    def choices(key: str, fold: Any) -> tuple[str, ...]:
        value = raw.get(key)
        if value is None:
            return ()
        items = [value] if isinstance(value, str) else value
        if not isinstance(items, list) or len(items) > 8:
            raise PoolError(f"{where}.{key}", "must be a name or a list of at most 8")
        out = []
        for item in items:
            name = fold(item) if isinstance(item, str) else ""
            if not _TOKEN_RE.fullmatch(name):
                raise PoolError(f"{where}.{key}", "names letters, digits, '.', '_' or '-'")
            out.append(name)
        return tuple(dict.fromkeys(out))

    def minimum(key: str) -> float:
        value = raw.get(key, 0)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1e6:
            raise PoolError(f"{where}.{key}", "must be a number from 0")
        return value

    labels = parse_labels(raw.get("labels"), f"{where}.labels")
    isolation = choices("isolation", lambda v: v.strip().lower())
    unknown_isolation = [i for i in isolation if i not in LEASE_ISOLATIONS]
    if unknown_isolation:
        raise PoolError(f"{where}.isolation", f"must be among {', '.join(LEASE_ISOLATIONS)}")
    return Requires(
        isolation=isolation,
        arch=choices("arch", norm_arch),
        os=choices("os", norm_os),
        cpu=int(minimum("cpu")),
        memory_gb=float(minimum("memory_gb")),
        gpu=int(minimum("gpu")),
        labels=labels,
    )


# -- pool settings -----------------------------------------------------------------------


@dataclass(frozen=True)
class HoldSettings:
    minutes: int = DEFAULT_HOLD_MINUTES
    max_minutes: int = DEFAULT_HOLD_MAX_MINUTES
    per_person: int = DEFAULT_HOLDS_PER_PERSON


@dataclass(frozen=True)
class AutoscaleSettings:
    min: int = 0
    max: int = 0
    spare: int = 0
    #: Leases one runner of this pool holds, for turning lease demand into runners.
    slots_per_runner: int = 1


@dataclass(frozen=True)
class CleanupSettings:
    """What happens on a runner once a lease there ends for good (after any hold).

    ``purge``: every container the lease ran (its agent's and any command's
    still running), their anonymous volumes, and its folder even where a
    nested engine left files the runner's user cannot remove. ``retire_runners``:
    in an autoscaled pool, the runner that served it takes no other lease and
    is removed once it is idle, so the next lease gets a fresh machine.
    """

    purge: bool = True
    retire_runners: bool = True


@dataclass(frozen=True)
class PoolSettings:
    isolation: str = ISOLATION_CONTAINER
    strategy: str = STRATEGY_LEAST_LOADED
    #: Above this share of slots in use (percent) a placement tries the next pool.
    spill_at: int = 100
    requires: Requires = field(default_factory=Requires)
    hold: HoldSettings = field(default_factory=HoldSettings)
    idle_minutes: int = DEFAULT_IDLE_MINUTES
    #: Leases one person may hold in the pool at once; 0 is no limit.
    per_person: int = 0
    autoscale: AutoscaleSettings = field(default_factory=AutoscaleSettings)
    snapshots: bool = False
    snapshot_retention_days: int = DEFAULT_SNAPSHOT_RETENTION_DAYS
    #: Whether an agent may borrow a runner here for a step.
    aux_enabled: bool = True
    aux_per_person: int = 2
    #: Every active member may use it; otherwise only its members.
    everyone: bool = False
    #: Labels every runner in the pool carries, beside its own.
    labels: tuple[str, ...] = ()
    cleanup: CleanupSettings = field(default_factory=CleanupSettings)

    @property
    def retires_runners(self) -> bool:
        """Whether a lease's runner is retired when the lease ends: only where an
        autoscaler starts the next one, and never a one-lease runner (it exits anyway)."""
        return (
            self.cleanup.retire_runners
            and self.autoscale.max > 0
            and self.isolation != ISOLATION_EPHEMERAL
        )

    def to_public(self) -> dict[str, Any]:
        return {
            "isolation": self.isolation,
            "strategy": self.strategy,
            "spill_at": self.spill_at,
            "requires": self.requires.to_public(),
            "hold": {
                "minutes": self.hold.minutes,
                "max_minutes": self.hold.max_minutes,
                "per_person": self.hold.per_person,
            },
            "idle_minutes": self.idle_minutes,
            "per_person": self.per_person,
            "autoscale": {
                "min": self.autoscale.min,
                "max": self.autoscale.max,
                "spare": self.autoscale.spare,
                "slots_per_runner": self.autoscale.slots_per_runner,
            },
            "snapshots": {
                "enabled": self.snapshots,
                "retention_days": self.snapshot_retention_days,
            },
            "aux": {"enabled": self.aux_enabled, "per_person": self.aux_per_person},
            "everyone": self.everyone,
            "labels": list(self.labels),
            "cleanup": {
                "purge": self.cleanup.purge,
                "retire_runners": self.cleanup.retire_runners,
            },
        }


_SETTINGS_KEYS = (
    "isolation",
    "strategy",
    "spill_at",
    "requires",
    "hold",
    "idle_minutes",
    "per_person",
    "autoscale",
    "snapshots",
    "aux",
    "everyone",
    "labels",
    "cleanup",
)


def _section(raw: Mapping[str, Any], key: str, keys: tuple[str, ...]) -> Mapping[str, Any]:
    value = raw.get(key) or {}
    if not isinstance(value, Mapping):
        raise PoolError(key, "must be an object")
    unknown = sorted(set(value) - set(keys))
    if unknown:
        raise PoolError(key, f"unknown keys {', '.join(unknown)}")
    return value


def _whole(raw: Mapping[str, Any], key: str, where: str, default: int, low: int, high: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise PoolError(where, f"must be a whole number from {low} to {high}")
    return value


def _flag(raw: Mapping[str, Any], key: str, where: str, default: bool) -> bool:
    value = raw.get(key, default)
    if not isinstance(value, bool):
        raise PoolError(where, "must be true or false")
    return value


def parse_settings(raw: object) -> PoolSettings:
    """A pool's settings document, checked whole; :class:`PoolError` names the bad field."""
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise PoolError("settings", "must be an object")
    unknown = sorted(set(raw) - set(_SETTINGS_KEYS))
    if unknown:
        raise PoolError("settings", f"unknown keys {', '.join(unknown)}")
    isolation = raw.get("isolation", ISOLATION_CONTAINER)
    if isolation not in POOL_ISOLATION:
        raise PoolError("isolation", f"must be {' or '.join(POOL_ISOLATION)}")
    strategy = raw.get("strategy", STRATEGY_LEAST_LOADED)
    if strategy not in STRATEGIES:
        raise PoolError("strategy", f"must be one of {', '.join(STRATEGIES)}")
    hold_raw = _section(raw, "hold", ("minutes", "max_minutes", "per_person"))
    max_minutes = _whole(
        hold_raw, "max_minutes", "hold.max_minutes", DEFAULT_HOLD_MAX_MINUTES, 0, MAX_HOLD_MINUTES
    )
    minutes = _whole(
        hold_raw, "minutes", "hold.minutes", min(DEFAULT_HOLD_MINUTES, max_minutes), 0, max_minutes
    )
    hold = HoldSettings(
        minutes=minutes,
        max_minutes=max_minutes,
        per_person=_whole(
            hold_raw, "per_person", "hold.per_person", DEFAULT_HOLDS_PER_PERSON, 0, 100
        ),
    )
    scale_raw = _section(raw, "autoscale", ("min", "max", "spare", "slots_per_runner"))
    low = _whole(scale_raw, "min", "autoscale.min", 0, 0, MAX_AUTOSCALE)
    high = _whole(scale_raw, "max", "autoscale.max", max(low, 0), 0, MAX_AUTOSCALE)
    if high < low:
        raise PoolError("autoscale.max", "must be at least autoscale.min")
    autoscale = AutoscaleSettings(
        min=low,
        max=high,
        spare=_whole(scale_raw, "spare", "autoscale.spare", 0, 0, MAX_AUTOSCALE),
        slots_per_runner=_whole(
            scale_raw, "slots_per_runner", "autoscale.slots_per_runner", 1, 1, 256
        ),
    )
    if isolation == ISOLATION_EPHEMERAL and autoscale.slots_per_runner != 1:
        raise PoolError("autoscale.slots_per_runner", "is 1 for an ephemeral pool")
    snaps = _section(raw, "snapshots", ("enabled", "retention_days"))
    aux = _section(raw, "aux", ("enabled", "per_person"))
    cleanup = _section(raw, "cleanup", ("purge", "retire_runners"))
    return PoolSettings(
        isolation=isolation,
        strategy=strategy,
        spill_at=_whole(raw, "spill_at", "spill_at", 100, 1, 100),
        requires=parse_requires(raw.get("requires")),
        hold=hold,
        idle_minutes=_whole(
            raw, "idle_minutes", "idle_minutes", DEFAULT_IDLE_MINUTES, 0, MAX_IDLE_MINUTES
        ),
        per_person=_whole(raw, "per_person", "per_person", 0, 0, 1000),
        autoscale=autoscale,
        snapshots=_flag(snaps, "enabled", "snapshots.enabled", False),
        snapshot_retention_days=_whole(
            snaps,
            "retention_days",
            "snapshots.retention_days",
            DEFAULT_SNAPSHOT_RETENTION_DAYS,
            1,
            365,
        ),
        aux_enabled=_flag(aux, "enabled", "aux.enabled", True),
        aux_per_person=_whole(aux, "per_person", "aux.per_person", 2, 0, 100),
        everyone=_flag(raw, "everyone", "everyone", False),
        labels=parse_labels(raw.get("labels"), "labels", own=True),
        cleanup=CleanupSettings(
            purge=_flag(cleanup, "purge", "cleanup.purge", True),
            retire_runners=_flag(cleanup, "retire_runners", "cleanup.retire_runners", True),
        ),
    )


# -- demand ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Demand:
    """What a pool needs now, for an autoscaler: in leases and in runners."""

    active: int
    held: int
    waiting: int
    online_runners: int
    desired_slots: int
    desired_runners: int
    #: Runners that hold a lease or a hold: an autoscaler must not remove these.
    protected_runners: tuple[str, ...] = ()
    #: Their names, which an EC2 runner sets to its instance id, so the scaler can
    #: protect those instances from a scale-in.
    protected_names: tuple[str, ...] = ()
    #: Runners retired after their lease (``cleanup.retire_runners``), by name:
    #: the scaler ends their EC2 instances instead of letting them serve again.
    retired_names: tuple[str, ...] = ()

    def to_public(self) -> dict[str, Any]:
        return {
            "active": self.active,
            "held": self.held,
            "waiting": self.waiting,
            "online_runners": self.online_runners,
            "desired_slots": self.desired_slots,
            "desired_runners": self.desired_runners,
            "protected_runners": list(self.protected_runners),
            "protected_names": list(self.protected_names),
            "retired_names": list(self.retired_names),
        }


def demand(
    settings: PoolSettings,
    *,
    active: int,
    held: int,
    waiting: int,
    online_runners: int,
    protected: Iterable[str] = (),
    protected_names: Iterable[str] = (),
    retired_names: Iterable[str] = (),
) -> Demand:
    """``desired = clamp(ceil((active + held + waiting + spare) / slots), min, max)``.

    A held lease keeps its runner (its disk is the point of the hold), so it
    counts like an active one; a pool whose ``max`` is 0 is not autoscaled and
    asks for what it has.
    """
    scale = settings.autoscale
    slots = active + held + waiting + scale.spare
    runners = math.ceil(slots / scale.slots_per_runner) if slots else 0
    if scale.max:
        runners = max(scale.min, min(scale.max, runners))
    else:
        runners = online_runners
    return Demand(
        active=active,
        held=held,
        waiting=waiting,
        online_runners=online_runners,
        desired_slots=slots,
        desired_runners=runners,
        protected_runners=tuple(sorted(set(protected))),
        protected_names=tuple(sorted(set(protected_names))),
        retired_names=tuple(sorted(set(retired_names))),
    )


def tightest_idle(*limits: int) -> int:
    """The shortest of ``limits`` that sets one; 0 (never released for idling) when none does."""
    return min((int(n) for n in limits if n and n > 0), default=0)


def hold_minutes(settings: PoolSettings, asked: Optional[int]) -> int:
    """The hold a lease gets: the pool's default, or what was asked within its maximum."""
    if asked is None:
        return settings.hold.minutes
    return max(0, min(int(asked), settings.hold.max_minutes))
