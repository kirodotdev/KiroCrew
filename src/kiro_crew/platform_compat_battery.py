"""How much charge the host's system battery holds.

Not one of the owners ``kiro_crew.platform_compat`` is split into: import and patch
it here. The low-battery note's module imports it, and the heartbeat loads that
module once the note is on; the ``/api/system`` collector imports it on its first
collection. So the gateway's boot never loads it. It reads
the same supplies as ``power_source`` (``platform_compat_metrics``): that answers
whether the host runs on battery, this answers how full the battery is.
"""

from __future__ import annotations

import ctypes
import logging
import os

from kiro_crew.platform_compat_metrics import (
    _LINUX_POWER_SUPPLY_ROOT,
    _linux_supply_attr,
    _SystemPowerStatus,
)
from kiro_crew.platform_compat_native import IS_LINUX, IS_WINDOWS

logger = logging.getLogger("kiro_crew.platform_compat")

#: ``SYSTEM_POWER_STATUS.BatteryFlag``: 128 no system battery, 255 status unknown.
_WIN_BATTERY_FLAG_NONE = 128
_WIN_BATTERY_FLAG_UNKNOWN = 255

#: ``SYSTEM_POWER_STATUS.BatteryLifePercent`` when the charge is unknown.
_WIN_BATTERY_PERCENT_UNKNOWN = 255


def _linux_int_attr(base: str, attr: str) -> int | None:
    raw = _linux_supply_attr(base, attr)
    try:
        return int(raw) if raw is not None else None
    except ValueError:
        return None


def _linux_summed_percent(bases: list[str], now_attr: str, full_attr: str) -> int | None:
    """``round(100 * sum(now) / sum(full))`` over *bases*, or None when any lacks one."""
    now_total = 0
    full_total = 0
    for base in bases:
        now = _linux_int_attr(base, now_attr)
        full = _linux_int_attr(base, full_attr)
        if now is None or full is None:
            return None
        now_total += now
        full_total += full
    if full_total <= 0:
        return None
    return round(100 * now_total / full_total)


def _linux_battery_percent(sysfs_root: str = _LINUX_POWER_SUPPLY_ROOT) -> int | None:
    """The charge of the system batteries under *sysfs_root*, 0-100, or None.

    A system battery is a ``type == "Battery"`` supply whose ``scope`` is not
    ``Device``, the filter ``power_source`` uses, so a mouse's or a headset's
    battery is never read; an empty bay (``present`` is 0) is skipped too. One
    battery answers its ``capacity``. Several answer their summed energy
    (``energy_now`` / ``energy_full``), else their summed charge (``charge_now`` /
    ``charge_full``): a mean of ``capacity`` overstates a dual-battery laptop that
    drains one pack first.
    """
    try:
        names = sorted(os.listdir(sysfs_root))
    except OSError:
        return None
    batteries = []
    for name in names:
        base = os.path.join(sysfs_root, name)
        if _linux_supply_attr(base, "type") != "Battery":
            continue
        if _linux_supply_attr(base, "scope") == "Device":
            continue
        if _linux_supply_attr(base, "present") == "0":
            continue
        batteries.append(base)
    if not batteries:
        return None
    if len(batteries) == 1:
        capacity = _linux_int_attr(batteries[0], "capacity")
        if capacity is None or not 0 <= capacity <= 100:
            return None
        return capacity
    percent = _linux_summed_percent(batteries, "energy_now", "energy_full")
    if percent is None:
        percent = _linux_summed_percent(batteries, "charge_now", "charge_full")
    if percent is None or not 0 <= percent <= 100:
        return None
    return percent


def _windows_battery_status() -> tuple[int, int] | None:
    """``GetSystemPowerStatus``'s ``(BatteryFlag, BatteryLifePercent)``, or None."""
    try:
        status = _SystemPowerStatus()
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        if not kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            return None
        return int(status.BatteryFlag), int(status.BatteryLifePercent)
    except Exception:  # noqa: BLE001 - a power probe never fails its caller
        logger.debug("GetSystemPowerStatus failed", exc_info=True)
        return None


def _windows_battery_percent() -> int | None:
    status = _windows_battery_status()
    if status is None:
        return None
    flag, percent = status
    if flag == _WIN_BATTERY_FLAG_UNKNOWN or flag & _WIN_BATTERY_FLAG_NONE:
        return None
    if percent == _WIN_BATTERY_PERCENT_UNKNOWN or not 0 <= percent <= 100:
        return None
    return percent


def battery_percent() -> int | None:
    """The system battery's charge, 0-100, or None when there is none to read.

    Same contract as ``power_source``: it never raises and is not cached, so a
    caller reads it once per check. A host with no system battery, a failed probe
    and macOS (no reader until one is verified on a Mac) all answer None.
    """
    try:
        if IS_LINUX:
            return _linux_battery_percent()
        if IS_WINDOWS:
            return _windows_battery_percent()
    except Exception:  # noqa: BLE001 - a power probe never fails its caller
        logger.debug("battery_percent failed", exc_info=True)
    return None
