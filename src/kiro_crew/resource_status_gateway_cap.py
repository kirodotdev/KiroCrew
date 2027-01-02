"""The memory cap on the gateway process alone, reported apart from agent memory.

A gateway can run in a cgroup that holds a limit of its own while its agents run
in ``kirocrew-agents.slice`` on another branch of the tree: a dev-fleet pod unit
sets ``MemoryMax=4G`` on ``kirocrew-pod@<name>.service``. That limit is real,
because the kernel OOM-kills the gateway at it, but stopping agents frees nothing
under it. So it is not part of the posture's figure (the walk's ``agents`` scope,
``subagent.CGROUP_SCOPE_AGENTS``), which the memory guard, the spawn gate and the
work-ledger gate read. This module reads it (the ``gateway`` scope) for
``resource_status``, the ``[RESOURCES]`` line and its own notification. It gates
nothing.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from kiro_crew import platform_compat
from kiro_crew.resource_status_agent_ceiling import gb_text

logger = logging.getLogger(__name__)

_GIB = 1024**3

#: Share of the cap below which its headroom reads low, when that is under the
#: tight threshold: the same rule the advisory judges a remote workspace by, so a
#: small cap is not called low while it is three quarters free.
_LOW_SHARE = 0.25


@dataclass(frozen=True)
class GatewayCap:
    """A memory limit that bounds this gateway process but not its agents."""

    limit_gb: float
    headroom_gb: float  # working-set headroom, as every other cgroup level is read

    def low(self, pressure_gb: float) -> bool:
        """Whether the headroom is at or under ``min(pressure_gb, limit / 4)``; off at 0."""
        if pressure_gb <= 0:
            return False
        return self.headroom_gb <= min(pressure_gb, self.limit_gb * _LOW_SHARE)

    def reading(self) -> str:
        """``~1.9 GB left under its 4.0 GB limit``."""
        return f"~{self.headroom_gb:.1f} GB left under its {gb_text(self.limit_gb)} GB limit"

    def summary_line(self, pressure_gb: float) -> str:
        """The pull tool's line for the cap."""
        band = " \u2014 LOW" if self.low(pressure_gb) else ""
        return (
            f"  Gateway process memory: {self.reading()}{band} (its own cgroup; agent work "
            "runs outside it, so it holds no agent back)"
        )

    def clause(self) -> str:
        """The sentence the ``[RESOURCES]`` line carries while the cap is low."""
        return (
            f" The gateway process itself is near its own memory limit ({self.reading()}); "
            "past it the kernel kills the gateway. Agent work runs outside that limit, so "
            "stopping agents frees nothing there: restart the gateway or raise its limit."
        )


def read_gateway_cap(pressure_gb: float) -> GatewayCap | None:
    """The cap on this process alone, or None when there is none or it cannot be measured.

    With more than one capped level, the one reported is the low level with the
    least headroom, else the level with the least headroom; each keeps its own
    limit, so a large parent nearly full is not judged against a small child's
    size. Never raises.
    """
    if not platform_compat.IS_LINUX:
        return None
    try:
        # Through ``subagent_standalone``, like the other probes, so a tool server
        # answering ``resource_status`` does not load the sub-agent manager.
        from kiro_crew.subagent_standalone import gateway_cgroup_levels

        levels = gateway_cgroup_levels()
    except Exception:  # pragma: no cover - defensive; the probe must never raise
        logger.debug("gateway memory cap probe failed", exc_info=True)
        return None
    caps = [GatewayCap(limit_gb=limit / _GIB, headroom_gb=headroom) for limit, headroom in levels]
    if not caps:
        return None
    low = [cap for cap in caps if cap.low(pressure_gb)]
    return min(low or caps, key=lambda cap: cap.headroom_gb)
