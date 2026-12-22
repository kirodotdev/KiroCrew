"""The runtime port handlers receive (``event_core.ports.RuntimePort``).

Built at boot from collaborators: a ``LoopDrivesQuery`` the watch side
implements, an admission probe and a clock. It holds no gateway state of its
own, so a handler sees exactly these three questions.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from kiro_crew.event_core.ports import LoopDrivesQuery


class Runtime:
    def __init__(
        self,
        *,
        loop_drives: LoopDrivesQuery,
        admission_open: Callable[[], bool],
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._loop_drives = loop_drives
        self._admission_open = admission_open
        self._clock = clock

    def loop_drives(self, session_key: str) -> bool:
        """Whether a watch will bring *session_key* back by itself; ``False`` on error."""
        try:
            return bool(self._loop_drives.drives(session_key))
        except Exception:
            return False

    def admission_open(self) -> bool:
        try:
            return bool(self._admission_open())
        except Exception:
            return False

    def now(self) -> float:
        return self._clock()
