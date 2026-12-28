"""The opt-in bell note that the host's battery is running low.

``power.low_battery_pct`` (default 0, off) turns it on: a level from 1 to 99. The
gateway's heartbeat builds the notifier on the first beat that finds the setting on,
so with it off the heartbeat loads neither this module nor its battery reader. Built, it checks
about once a minute whether the host runs on battery at or below that level, and
sends ONE note on the ``system.battery`` source when it does. It sends again after
the host has been back on wall power: any power source other than battery re-arms
it, with the setting at 0 too, and so does an unreadable one (``POWER_UNKNOWN``),
which every consumer of ``platform_compat.power_source`` reads as mains. A host
with no system battery (``battery_percent`` is None) never sends it.

The armed flag lives in memory, so a gateway that restarts while the battery is
still low sends the note once more. That is the safe side: a host about to die
gets told again rather than never.

Never blocks the loop and never raises: :meth:`LowBatteryNotifier.maybe_check`
costs one clock read on the heartbeats between checks, and a due check runs its
config read and power reads in a worker thread, in a task of its own. With the
setting at 0 a built note reads the power source only, never the charge.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew import platform_compat
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.service_sections import normalize_low_battery_pct
from kiro_crew.platform_compat_battery import battery_percent

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: Seconds between two checks while the gateway runs.
CHECK_INTERVAL_SECS = 60.0

#: Seconds after start before the first check.
FIRST_CHECK_DELAY_SECS = 30.0

#: The notification channel and legacy kind of the note.
NOTE_CHANNEL = "system.battery"
NOTE_KIND = "agent"

#: The dashboard copy id the bell renders in the reader's language.
NOTE_COPY_ID = "low_battery"

#: Stacks a later note on the first in the feed.
NOTE_GROUP_KEY = "low-battery"

#: The English the note stores, for the OS banner and the feed's stored text.
NOTE_TITLE = "Host on battery"
NOTE_BODY = "{n}% left. Plug in the computer running Kiro Crew to keep its agents running."


def _configured_level() -> int:
    """``power.low_battery_pct`` from the config on disk; 0 is off."""
    return normalize_low_battery_pct(KiroCrewConfig.load().power.low_battery_pct)


def _power_source() -> str:
    return platform_compat.power_source()


def deliver_notice(state: Any, percent: int) -> None:
    """Send the note through ``state.notification_bus``. Call ON the serving loop."""
    from kiro_crew.notifications.bus import payload_from_legacy

    try:
        payload = payload_from_legacy(
            NOTE_KIND,
            NOTE_TITLE,
            NOTE_BODY.format(n=percent),
            channel=NOTE_CHANNEL,
            i18n={"id": NOTE_COPY_ID, "params": {"n": percent}},
            waits_on_person=True,
        )
        payload.group_key = NOTE_GROUP_KEY
        state.notification_bus.push(payload)
    except Exception:
        logger.warning("could not deliver the low-battery note", exc_info=True)


class LowBatteryNotifier:
    """Checks the host battery about once a minute, from the heartbeat."""

    def __init__(
        self,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        level: Callable[[], int] = _configured_level,
        source: Callable[[], str] = _power_source,
        percent: Callable[[], int | None] = battery_percent,
        deliver: Callable[[Any, int], None] = deliver_notice,
    ) -> None:
        self._monotonic = monotonic
        self._level = level
        self._source = source
        self._percent = percent
        self._deliver = deliver
        self._next_check = monotonic() + FIRST_CHECK_DELAY_SECS
        self._task: asyncio.Task[None] | None = None
        self.armed = True

    def maybe_check(self, state: "DashboardState") -> None:
        """Start a check when one is due and none is running. Never raises."""
        try:
            if self._task is not None and not self._task.done():
                return
            mono = self._monotonic()
            if mono < self._next_check:
                return
            self._next_check = mono + CHECK_INTERVAL_SECS
            self._task = asyncio.get_running_loop().create_task(self._check(state))
        except Exception:
            logger.debug("low-battery check not started", exc_info=True)

    async def _check(self, state: "DashboardState") -> None:
        try:
            level, source, percent = await asyncio.to_thread(self._read)
        except Exception:
            logger.debug("low-battery check did not run", exc_info=True)
            return
        self.observe(state, level, source, percent)

    def _read(self) -> tuple[int, str, int | None]:
        """``(level, power source, battery percent)``; the percent is None when off.

        Blocking (a config read and sysfs reads): runs off the loop. With the level
        at 0 it reads the power source only, never the charge.
        """
        level = self._level()
        return level, self._source(), self._percent() if level > 0 else None

    def observe(self, state: Any, level: int, source: str, percent: int | None) -> None:
        """Apply one reading: send, re-arm or do nothing. Call ON the serving loop."""
        if source != platform_compat.POWER_BATTERY:
            self.armed = True
            return
        if level <= 0 or percent is None or percent > level or not self.armed:
            return
        self.armed = False
        self._deliver(state, percent)
