"""The automatic cards' open-session seed, owed until the session tree can be read.

:meth:`~kiro_crew.dashboard.card_lifecycle.CardLifecycle.seed_open_sessions` is the only
event a restored idle session gets, and the card's root test refuses a tree that is not
seeded yet. A live event that meets such a tree is dropped, because its next event comes;
this one has no next event. So it is OWED: it asks the dashboard's one seeder for the tree
and runs once the tree announces itself (``TREE_ADVANCED``) seeded and trustworthy. It
holds no task and no thread, only a bus subscription, dropped when it runs or is disabled.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)


def tree_trusted() -> bool:
    """Whether the root test reads the real tree now. No I/O.

    Seeded, and not a failed seed's empty stand-in (``seed_given_up``), which answers "no
    creator" for every session. True when there is no tree to read at all: the root test
    then falls back to ``created_by`` alone, and waiting would never end.
    """
    try:
        from kiro_crew.crew_log.session_tree_projection import projection

        tree = projection()
        return bool(tree.seeded_for_current_store and not tree.seed_given_up)
    except Exception:
        return True


def live_roster(state: Any) -> Callable[[], tuple[str, ...]] | None:
    """The live slots' session ids, read when the seed runs: the roster the slots frame passes.

    The seed admits those first past the tree's unit cap and keeps pinning them. None for a
    state with no session registry behind it.
    """
    from kiro_crew.dashboard.state import _live_roster_of

    return _live_roster_of(getattr(state, "spend_slot_by_session", None))


class OwedSeed:
    """One open-session seed waiting for the session tree. Loop-owned."""

    def __init__(self, run: Callable[[], None], ask: Callable[[], None]) -> None:
        self._run = run
        self._ask = ask
        self._dispose: Callable[[], None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def owed(self) -> bool:
        return self._dispose is not None

    def owe(self) -> bool:
        """Wait for the tree and ask for its seed. False when there is no loop to run on."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        if self._dispose is None:
            from kiro_crew.crew_log import bus

            self._loop = loop
            self._dispose = bus.subscribe(bus.TREE_ADVANCED, self._advanced)
        self._ask()
        # A seed that landed before the subscription announced to nobody.
        loop.call_soon(self._settle)
        return True

    def drop(self) -> None:
        dispose, self._dispose = self._dispose, None
        if dispose is not None:
            dispose()

    def _advanced(self, event: Any) -> None:
        """The tree moved, on whichever thread moved it: one hop to the loop, nothing else."""
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._settle)
        except RuntimeError:
            logger.debug("session tree change arrived after the loop closed")

    def _settle(self) -> None:
        if self._dispose is None or not tree_trusted():
            return
        self.drop()
        self._run()
