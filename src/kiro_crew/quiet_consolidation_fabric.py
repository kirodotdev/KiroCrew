"""Quiet workers for :class:`~kiro_crew.history_consolidation.HistoryConsolidator`.

Runtime Fabric only: loaded from the consolidator's on branches and from
``dashboard.quiet_workers``. A dispatched worker that no person has opened makes no
consolidation call; its work item's report is the record. The dashboard installs
the check that says whether a key is such a worker (:func:`install_worker_check`)
and reports a person opening one (:func:`note_person_opened`). With the fabric off
nothing here runs, so the consolidator counts every session as main does.

The state rides on the consolidator instance and is created on first use, so the
class keeps main's members.
"""

from __future__ import annotations

import logging
import time as _time
from collections.abc import Callable, Collection
from typing import Any

logger = logging.getLogger("kiro_crew.history")

_CHECK = "_fabric_worker_check"
_OPENED = "_fabric_person_opened"
#: Past this many opened sessions, those of closed chats are forgotten.
_MAX_OPENED = 4096


def install_worker_check(consolidator: Any, check: Callable[[str], bool]) -> None:
    """``check(key)``, called off the loop: whether *key* is a worker bound to a work item."""
    setattr(consolidator, _CHECK, check)


def _opened(consolidator: Any) -> set[str]:
    opened: set[str] = consolidator.__dict__.setdefault(_OPENED, set())
    return opened


def note_person_opened(
    consolidator: Any, key: str, open_keys: Callable[[], Collection[str]]
) -> None:
    """A person opened session *key*: consolidate it like any other from now on.

    *open_keys* answers the session keys of the chats open now, read only past
    :data:`_MAX_OPENED`: an open chat keeps its mark however many others are opened.

    A clean stamp recorded while it was quiet counted it as having nothing to do, so
    it goes; and the idle sweep tracks the key, which the restart seed skipped while
    it was quiet. A live activity time wins.
    """
    opened = _opened(consolidator)
    opened.add(key)
    if len(opened) > _MAX_OPENED:
        opened.intersection_update({key, *open_keys()})
    consolidator._idle_clean.pop(key, None)
    consolidator._last_activity.setdefault(key, _time.time())


def quiet_worker(consolidator: Any, key: str) -> bool:
    """Worker thread: True for a dispatched worker that is not consolidated.

    A session the installed check says is bound to a work item that no person has
    opened. Every automatic entry point counts through here (the per-turn and idle
    counts, the restart seed, the session end), so such a key costs a binding read
    per check and no model call.
    """
    check = getattr(consolidator, _CHECK, None)
    if check is None or key in _opened(consolidator):
        return False
    try:
        return bool(check(key))
    except Exception:
        logger.debug("worker check failed for %s", key, exc_info=True)
        return False
