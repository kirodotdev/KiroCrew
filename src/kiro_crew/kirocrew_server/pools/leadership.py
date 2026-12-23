"""Leading a loop that one server process runs, and noticing the time nobody did.

A pool's clocks (a runner's last poll, a hold's end, an idle limit) are wall-clock
times, and they run on while the server is stopped, crashed or on a computer that
sleeps. Nobody could poll, resume or work then, so that time counts against nobody.

:class:`Leadership` holds one row of ``leader_leases`` for a loop. The row says
until when the loop was led; taking it later than that is a **lapse**, the time no
server ran the loop. The lapse is handed to ``on_lapse`` in the same transaction
that takes the row, so it is given back exactly once. A runner is measured from its
last poll or from :attr:`Leadership.since`, whichever is later, so after every start
(and every lapse) each gets the whole wait again to reconnect.

Contract: ``docs/system-specs/modules/kirocrew-server.md`` section 4, "Time the
server was off".
"""

from __future__ import annotations

import sqlite3
from typing import Callable, Optional

from kiro_crew.kirocrew_server.context import ServerContext

#: ``on_lapse(db, seconds)``: give ``seconds`` back, inside the taking transaction.
OnLapse = Callable[[sqlite3.Connection, float], None]


class Leadership:
    """One loop's leader row for one server process."""

    def __init__(
        self,
        ctx: ServerContext,
        name: str,
        holder: str,
        ttl: float,
        on_lapse: Optional[OnLapse] = None,
    ) -> None:
        self.ctx = ctx
        self.name = name
        self.holder = holder
        self.ttl = ttl
        self._on_lapse = on_lapse
        #: When this process began to lead without a lapse; ``None`` while it does not.
        self.since: Optional[float] = None

    def hold(self) -> bool:
        """Take or keep the lead; ``False`` while another process has it (under the store)."""

        def lapsed(db: sqlite3.Connection, seconds: float) -> None:
            self.since = None
            if self._on_lapse is not None:
                self._on_lapse(db, seconds)

        if not self.ctx.store.hold_leader(self.name, self.holder, self.ttl, on_lapse=lapsed):
            self.since = None
            return False
        if self.since is None:
            self.since = self.ctx.clock()
        return True

    def release(self) -> None:
        self.since = None
        self.ctx.store.release_leader(self.name, self.holder)

    def unseen(self, last_seen_at: float) -> float:
        """How long a runner last seen then has been away while this process led."""
        return self.ctx.clock() - max(last_seen_at, self.since or 0.0)

    def awaits(self, last_seen_at: float, wait: float) -> bool:
        """Whether a runner not seen since this process began to lead still has time to return."""
        since = self.since
        return since is not None and last_seen_at < since and self.ctx.clock() - since <= wait


__all__ = ["Leadership"]
