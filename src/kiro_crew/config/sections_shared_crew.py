"""The dashboard's Shared Crew admission sub-section: ``SharedCrewConfig`` and its parser.

``dashboard.shared_crew`` holds the Shared Crew switches and limits: fair
admission, per-principal containment slices, the direct tailnet link and the
typing lock. Fair admission, the direct tailnet link and the SSM link are off by default,
and the slices apply only while fair admission is on. Every value is
bounded at parse time, and ``effective_limits`` is the one place an ``auto``
value is resolved, so the capacity API reports exactly what the gate enforces.

An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the facade.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from kiro_crew.config.fields import _meta, _safe_bool, _safe_dict, _safe_int
from kiro_crew.config.sections_defaults import SectionReader

#: Bounds for every integer knob, ``(lo, hi)``. A value outside is clamped.
SHARED_CREW_BOUNDS: dict[str, tuple[int, int]] = {
    "principal_concurrency": (1, 256),
    "crew_concurrency": (0, 1024),
    "typing_idle_seconds": (3, 60),
    "ssm_port": (1024, 65535),
    "tailnet_direct_https_port": (1024, 65535),
}


#: Appended to every field's help: the whole section reads as its defaults until
#: the owner turns Shared Crew on in Feature Previews (``shared_crew.preview``).
SHARED_CREW_NEEDS_PREVIEW_HELP = (
    " Needs Shared Crew turned on in Feature Previews; without it this reads as its default."
)


@dataclass
class SharedCrewConfig:
    """Fair admission and per-principal containment for a Crew several people use."""

    admission_enabled: bool = field(
        default=False,
        metadata=_meta(
            "Fair Admission",
            "Charge every turn, subagent, task, workflow and cron run to the person "
            "who started it, and admit work through per-person and Crew-wide limits "
            "with a fair queue. Off by default: a single-operator Crew keeps its "
            "current behaviour and reports queueing as unavailable."
            + SHARED_CREW_NEEDS_PREVIEW_HELP,
        ),
    )
    principal_concurrency: int = field(
        default=4,
        metadata=_meta(
            "Active Work Per Person",
            "Root executions (turns, tasks, workflows, cron runs) one person may run "
            "at once, across all tabs, devices and sessions." + SHARED_CREW_NEEDS_PREVIEW_HELP,
        ),
    )
    crew_concurrency: int = field(
        default=0,
        metadata=_meta(
            "Active Work Crew-Wide",
            "Tasks the whole Crew runs at once. 0 means no Crew-wide limit."
            + SHARED_CREW_NEEDS_PREVIEW_HELP,
        ),
    )
    containment_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Per-Person Slices",
            "While fair admission is on, start each person's agent runtimes in that "
            "person's own systemd slice so their CPU, memory and process counts are "
            "bounded together. Linux with cgroup v2 delegation only."
            + SHARED_CREW_NEEDS_PREVIEW_HELP,
        ),
    )
    hard_limits: bool = field(
        default=False,
        metadata=_meta(
            "Require Enforced Limits",
            "Refuse to admit work when cgroup v2, a trusted systemd-run, a reachable "
            "user bus, or memory and pids delegation is missing, instead of running "
            "without per-person limits. Needs fair admission on: with fair admission "
            "off, no agent runtime starts. Off by default." + SHARED_CREW_NEEDS_PREVIEW_HELP,
        ),
    )
    tailnet_direct: bool = field(
        default=False,
        metadata=_meta(
            "Direct Tailnet Link",
            "Off by default. On: while Tailscale runs, also listen on this "
            "machine's own Tailscale addresses (100.x and fd7a:) on the dashboard "
            "port, and let in every person Tailscale names, without a "
            "dashboard token. Tailscale (the tailnet ACL and device sharing) "
            "decides who can reach it. Never binds any other address. Off keeps the "
            "loopback-only listener. A value that is not true or false reads as "
            "off." + SHARED_CREW_NEEDS_PREVIEW_HELP,
            restart=True,
        ),
    )
    tailnet_direct_https_port: int = field(
        default=0,
        metadata=_meta(
            "Direct Tailnet HTTPS Port",
            "Off at 0. From 1024 to 65535 (any other value reads as off), with the Direct "
            "Tailnet Link on: also "
            "listen at this port over HTTPS on this machine's own Tailscale "
            "addresses, with the certificate Tailscale issues for this machine's "
            "MagicDNS name (`tailscale cert`; HTTPS must be enabled for the "
            "tailnet). Everyone is admitted exactly as on the plain listener, by "
            "Tailscale naming the connection's own peer, so it works the same on "
            "macOS, Linux and Windows. Open https://<machine>.<tailnet>.ts.net:<port>/. "
            "A port equal to the dashboard's own port, or one that cannot be bound, "
            "leaves it off, as does a port `tailscale serve` already uses. On Linux "
            "`tailscale cert` needs root or `tailscale set --operator=$USER`."
            + SHARED_CREW_NEEDS_PREVIEW_HELP,
            restart=True,
        ),
    )
    ssm: bool = field(
        default=False,
        metadata=_meta(
            "AWS SSM Link",
            "Off by default. On: also listen on 127.0.0.1 at the SSM port, for "
            "teammates who reach this machine with an AWS Systems Manager port "
            "forward. Only people holding a Crew invite get in, and this port "
            "never treats a connection as the owner. A value that is not true "
            "or false reads as off." + SHARED_CREW_NEEDS_PREVIEW_HELP,
            restart=True,
        ),
    )
    ssm_port: int = field(
        default=5477,
        metadata=_meta(
            "AWS SSM Port",
            "Loopback port the SSM link listens on, 1024 to 65535. It is separate "
            "from the dashboard port so a forwarded connection is never mistaken "
            "for a local one." + SHARED_CREW_NEEDS_PREVIEW_HELP,
            restart=True,
        ),
    )
    typing_idle_seconds: int = field(
        default=10,
        metadata=_meta(
            "Typing Lock Idle Window",
            "Seconds a collaborator may pause typing before the other collaborators' "
            "composers unlock. While someone types in a shared session, everyone "
            "else's composer is read-only until that person sends, clears the "
            "draft, or stays idle this long. 3 to 60." + SHARED_CREW_NEEDS_PREVIEW_HELP,
            # The lease registry reads the window on first use
            # (``shared_crew.typing_lease.typing_lease_for``), and the dashboard's
            # applier hands it a saved change (``apply_configured_idle_seconds``).
        ),
    )


#: Fixed admission and slice limits. Tests change one with ``monkeypatch.setattr``.
PRINCIPAL_CHILD_LIMIT = 8
PRINCIPAL_QUEUE_DEPTH = 16
CREW_QUEUE_DEPTH = 64
QUEUE_EXPIRY_SECONDS = 300
ROOT_DEADLINE_SECONDS = 1800
CHILD_DEADLINE_SECONDS = 600
MAX_REQUEST_BYTES = 4 * 1024 * 1024
SESSION_CREATES_PER_MINUTE = 30
PRINCIPAL_STORAGE_MB = 2048
PRINCIPAL_CPU_QUOTA_PERCENT = 800
PRINCIPAL_MEMORY_MAX_MB = 24576
PRINCIPAL_TASKS_MAX = 8192
CREW_CPU_QUOTA_PERCENT = 2400

#: The boolean knobs read with ``_safe_bool``. The exposure switches in
#: SHARED_CREW_EXPOSURE_FLAGS are booleans read fail-narrow on their own; every
#: other field is an integer bounded by SHARED_CREW_BOUNDS.
SHARED_CREW_FLAGS = ("admission_enabled", "containment_enabled", "hard_limits")
#: Flags that widen what can reach this machine. A value that is not a boolean
#: reads as False, so a typo can only narrow exposure.
SHARED_CREW_EXPOSURE_FLAGS = ("tailnet_direct", "ssm")


def shared_crew_config_from(raw: object) -> SharedCrewConfig:
    """Build a bounded :class:`SharedCrewConfig` from a raw ``dashboard.shared_crew`` value.

    A non-object reads as every default. A wrong-typed key reads as its default,
    except the exposure switches ``tailnet_direct`` and ``ssm``, which read as off. An out-of-range
    integer is clamped into :data:`SHARED_CREW_BOUNDS`, so a hand edit can narrow
    or widen a limit but never disable one.
    """
    # Once per disk read of the config files, since ``load()`` runs this on every call.
    # Imported here, so this owner's module-scope imports stay downward.
    from kiro_crew.config.sections_agent_fields import _warn_agent_field_once

    data = _safe_dict(raw)
    section = SectionReader(SharedCrewConfig, data)
    values: dict[str, Any] = {}
    for name in SHARED_CREW_FLAGS:
        values[name] = section.read(name, _safe_bool)
    for name in SHARED_CREW_EXPOSURE_FLAGS:
        if name not in data:
            values[name] = section.default(name)
            continue
        raw = data.get(name)
        if not isinstance(raw, bool):
            _warn_agent_field_once(
                "config: 'dashboard.shared_crew.%s' is not true or false (got %s); "
                "reading it as false",
                name,
                type(raw).__name__,
            )
        values[name] = raw is True
    for name in SHARED_CREW_BOUNDS:
        if name == "tailnet_direct_https_port":
            continue
        lo, hi = SHARED_CREW_BOUNDS[name]
        values[name] = section.read(name, _safe_int, lo, hi)
    values["tailnet_direct_https_port"] = _listener_port(data.get("tailnet_direct_https_port"))
    return SharedCrewConfig(**values)


def _listener_port(raw: object) -> int:
    """The HTTPS port as written: ``0`` (off) or within its bounds, else off.

    A listener port that is out of range is not the nearest valid one, so it is not
    clamped the way a limit is. A missing or non-integer value is off too.
    """
    from kiro_crew.config.sections_agent_fields import _warn_agent_field_once

    lo, hi = SHARED_CREW_BOUNDS["tailnet_direct_https_port"]
    if raw is None:
        return 0
    if isinstance(raw, bool) or not isinstance(raw, int):
        _warn_agent_field_once(
            "config: 'dashboard.shared_crew.tailnet_direct_https_port' must be an integer; "
            "leaving it off"
        )
        return 0
    if raw == 0 or lo <= raw <= hi:
        return raw
    _warn_agent_field_once(
        "config: 'dashboard.shared_crew.tailnet_direct_https_port' is %d, outside 0 or "
        "%d to %d; leaving it off",
        raw,
        lo,
        hi,
    )
    return 0


@dataclass(frozen=True)
class EffectiveLimits:
    """The limits the admission gate enforces, with every ``auto`` resolved."""

    enabled: bool
    principal_active: int
    principal_children: int
    principal_queue: int
    crew_active: int
    crew_children: int
    crew_queue: int
    queue_expiry_seconds: int
    root_deadline_seconds: int
    child_deadline_seconds: int
    max_request_bytes: int
    session_creates_per_minute: int
    principal_storage_bytes: int
    containment_enabled: bool
    hard_limits: bool
    principal_cpu_quota_percent: int
    principal_memory_max_mb: int
    principal_tasks_max: int
    crew_cpu_quota_percent: int

    def to_dict(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}


#: What ``crew_concurrency == 0`` resolves to: the knob's own ceiling, so no
#: Crew-wide limit binds before each person's own. A running turn mostly waits on
#: the model; what a host cannot afford is many runtimes starting at once, and the
#: session start gate and the subagent memory guard already bound that. Sizing
#: this from the start gate's width (2 on a laptop) would let the whole Crew run
#: only two turns, so a third message would wait out the queue expiry behind them.
NO_CREW_LIMIT = SHARED_CREW_BOUNDS["crew_concurrency"][1]


def effective_limits(
    cfg: SharedCrewConfig, *, auto_crew_concurrency: int = NO_CREW_LIMIT
) -> EffectiveLimits:
    """Resolve *cfg*'s ``auto`` values.

    ``crew_concurrency == 0`` takes *auto_crew_concurrency* (:data:`NO_CREW_LIMIT`
    unless a caller sizes it), subagents get twice the resolved Crew width,
    and a per-person limit is never wider than the Crew's. The limits that are
    not knobs come from this module's constants.
    """
    crew_active = cfg.crew_concurrency or max(1, int(auto_crew_concurrency))
    crew_children = 2 * crew_active
    return EffectiveLimits(
        enabled=cfg.admission_enabled,
        principal_active=min(cfg.principal_concurrency, crew_active),
        principal_children=min(PRINCIPAL_CHILD_LIMIT, crew_children),
        principal_queue=min(PRINCIPAL_QUEUE_DEPTH, CREW_QUEUE_DEPTH),
        crew_active=crew_active,
        crew_children=crew_children,
        crew_queue=CREW_QUEUE_DEPTH,
        queue_expiry_seconds=QUEUE_EXPIRY_SECONDS,
        root_deadline_seconds=ROOT_DEADLINE_SECONDS,
        child_deadline_seconds=CHILD_DEADLINE_SECONDS,
        max_request_bytes=MAX_REQUEST_BYTES,
        session_creates_per_minute=SESSION_CREATES_PER_MINUTE,
        principal_storage_bytes=PRINCIPAL_STORAGE_MB * 1024 * 1024,
        containment_enabled=cfg.containment_enabled,
        hard_limits=cfg.hard_limits,
        principal_cpu_quota_percent=PRINCIPAL_CPU_QUOTA_PERCENT,
        principal_memory_max_mb=PRINCIPAL_MEMORY_MAX_MB,
        principal_tasks_max=PRINCIPAL_TASKS_MAX,
        crew_cpu_quota_percent=CREW_CPU_QUOTA_PERCENT,
    )


def load_shared_crew_config() -> SharedCrewConfig:
    """Read the effective ``dashboard.shared_crew`` section. Synchronous file I/O.

    Without ``KIROCREW_SHARED_CREW_PREVIEW=1`` every value is its default, so
    no switch in config.json turns Shared Crew on (``shared_crew.preview``).
    Gated here, the one runtime reader, not at parse time, so the stored
    config.json values survive a save while the gate is off.
    """
    from kiro_crew.shared_crew.preview import preview_enabled

    if not preview_enabled():
        return SharedCrewConfig()
    import json

    from kiro_crew.config.loader import config_local_path, config_path, read_endorsed_config_text
    from kiro_crew.config.resolution import _deep_merge

    raw: dict[str, Any] = {}
    for path in (config_path(), config_local_path()):
        try:
            document = json.loads(read_endorsed_config_text(path))
        except FileNotFoundError:
            continue
        if not isinstance(document, dict):
            raise ValueError("config must be an object")
        raw = _deep_merge(raw, document)
    dashboard = raw.get("dashboard", {})
    if not isinstance(dashboard, dict):
        raise ValueError("dashboard must be an object")
    section = dashboard.get("shared_crew", {})
    if not isinstance(section, dict):
        raise ValueError("dashboard.shared_crew must be an object")
    return shared_crew_config_from(section)


__all__ = [
    "EffectiveLimits",
    "NO_CREW_LIMIT",
    "SHARED_CREW_BOUNDS",
    "SHARED_CREW_EXPOSURE_FLAGS",
    "SHARED_CREW_FLAGS",
    "SHARED_CREW_NEEDS_PREVIEW_HELP",
    "SharedCrewConfig",
    "effective_limits",
    "load_shared_crew_config",
    "shared_crew_config_from",
]
