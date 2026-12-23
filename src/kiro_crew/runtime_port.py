"""The runtime port handlers receive (``event_core.ports.RuntimePort``).

Built at boot from a ``LoopDrivesQuery`` the watch side implements. It holds no
gateway state of its own, so a handler sees exactly that one question.
"""

from __future__ import annotations

from kiro_crew.event_core.ports import LoopDrivesQuery


class Runtime:
    def __init__(self, *, loop_drives: LoopDrivesQuery) -> None:
        self._loop_drives = loop_drives

    def loop_drives(self, session_key: str) -> bool:
        """Whether a watch will bring *session_key* back by itself; ``False`` on error."""
        try:
            return bool(self._loop_drives.drives(session_key))
        except Exception:
            return False
