"""What the dashboard's top-bar memory pill shows, decided once on the gateway.

Off macOS the pill follows the posture, which holds available memory against the
tight and critical lines. On macOS that figure misreads the machine both ways: it
is low on a small Mac whose kernel reports no critical pressure, and high on a
large one that is out of room. So the pill follows the kernel's own level there,
and the posture only when that level cannot be read. Critical pressure is amber while
swap can grow, because macOS still makes room by swapping, and red once it cannot.

Display and advice only: ``resource_status_advice`` words the model's ``[RESOURCES]`` line
and the bell notes at the same level, and every gate reads
:class:`~kiro_crew.resource_status.ResourceStatus` itself.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, TypedDict

from kiro_crew.platform_compat import MEMORY_PRESSURE_CRITICAL
from kiro_crew.platform_compat_swap import MACOS_SWAP_GROWTH_MARGIN_BYTES

if TYPE_CHECKING:
    from kiro_crew.resource_status import ResourceStatus


class MemoryPill(TypedDict):
    """The pill the dashboard draws."""

    level: str  # "tight" or "critical"
    #: The figure the level was judged on. None when the kernel's level decided:
    #: a Mac can be out of room with gigabytes reported available.
    available_gb: float | None


def memory_pill(status: ResourceStatus) -> MemoryPill | None:
    """The pill for *status*, or ``None`` when the dashboard draws none.

    WARN draws none: the pill marks critical pressure only.
    """
    if status.memory_pressure_level is None:
        if not status.under_pressure:
            return None
        return {"level": status.posture, "available_gb": round(status.available_gb, 2)}
    if status.memory_pressure_level < MEMORY_PRESSURE_CRITICAL:
        return None
    headroom = status.swap_headroom_bytes
    swap_is_full = headroom is not None and headroom < MACOS_SWAP_GROWTH_MARGIN_BYTES
    return {"level": "critical" if swap_is_full else "tight", "available_gb": None}
