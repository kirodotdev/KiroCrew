"""Which memory pill the dashboard's top bar draws, per posture and kernel level."""

from __future__ import annotations

import pytest

from kiro_crew.platform_compat import (
    MACOS_SWAP_GROWTH_MARGIN_BYTES,
    MEMORY_PRESSURE_CRITICAL,
    MEMORY_PRESSURE_NORMAL,
    MEMORY_PRESSURE_WARN,
)
from kiro_crew.resource_status import ResourceStatus
from kiro_crew.resource_status_memory_pill import memory_pill

_AVAILABLE_GB = {"ample": 27.22, "tight": 3.61, "critical": 1.85, "unknown": -1.0}


def _status(posture: str, level: int | None, swap_headroom: int | None = None) -> ResourceStatus:
    return ResourceStatus(
        available_gb=_AVAILABLE_GB[posture],
        cpu_count=8,
        load_per_cpu=0.2,
        posture=posture,
        pressure_gb=4.0,
        critical_gb=2.0,
        memory_pressure_level=level,
        swap_headroom_bytes=swap_headroom,
    )


@pytest.mark.parametrize("posture", sorted(_AVAILABLE_GB))
@pytest.mark.parametrize("level", [MEMORY_PRESSURE_NORMAL, MEMORY_PRESSURE_WARN])
def test_a_mac_below_critical_pressure_draws_no_pill(posture: str, level: int) -> None:
    assert memory_pill(_status(posture, level, swap_headroom=0)) is None


@pytest.mark.parametrize("posture", sorted(_AVAILABLE_GB))
@pytest.mark.parametrize(
    ("swap_headroom", "level"),
    [
        (None, "tight"),
        (MACOS_SWAP_GROWTH_MARGIN_BYTES, "tight"),
        (MACOS_SWAP_GROWTH_MARGIN_BYTES - 1, "critical"),
        (0, "critical"),
    ],
)
def test_a_mac_at_critical_pressure_draws_red_only_once_swap_cannot_grow(
    posture: str, swap_headroom: int | None, level: str
) -> None:
    pill = memory_pill(_status(posture, MEMORY_PRESSURE_CRITICAL, swap_headroom))
    assert pill == {"level": level, "available_gb": None}


@pytest.mark.parametrize(
    ("posture", "expected"),
    [
        ("ample", None),
        ("unknown", None),
        ("tight", {"level": "tight", "available_gb": 3.61}),
        ("critical", {"level": "critical", "available_gb": 1.85}),
    ],
)
def test_with_no_kernel_level_the_pill_follows_the_posture(
    posture: str, expected: dict[str, object] | None
) -> None:
    assert memory_pill(_status(posture, None)) == expected
