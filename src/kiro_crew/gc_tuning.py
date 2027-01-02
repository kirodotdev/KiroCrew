"""Cyclic-GC tuning for the gateway: a higher gen-2 threshold always, a warm freeze opt-in.

The gateway's full (generation 2) collections stop every thread, the event loop
included, for as long as it takes to walk every long-lived tracked object. Two
things make them frequent and long on a busy gateway:

* Most of the long-lived heap is built during warm-up and then never dies, yet
  each full pass would walk it again. The boot freeze (``saved_chats_barrier.py``)
  happens once the saved chats are back. What the gateway builds after it (chat rows,
  session lists, warm caches) is not frozen, and is what a full pass walks.
* CPython runs a full pass whenever the objects promoted since the last one reach
  a quarter of the long-lived total, so objects that live for seconds or minutes
  keep triggering passes over the whole heap.

The gateway does two things:

* :func:`apply_threshold` raises the generation-2 threshold to
  :data:`GEN2_THRESHOLD` once, at boot, so a full pass needs 100 generation-1
  collections instead of 10. Always on: it collects the same garbage, only less
  often. On a busy gateway (about 750k long-lived objects, two generation-1
  collections a second) CPython's default ran a 0.5-1 s full pass every ~24 s,
  3-10% of wall time with every thread stopped; at 100 a full pass needs about
  a minute of generation-1 collections first. That holds only for a collector
  that keeps the third threshold: CPython 3.14's incremental collector reads it
  back as 0 and ignores it, so there the call changes nothing.
* With ``KIROCREW_GC_WARM_FREEZE`` on, :func:`freeze_when_warm` calls
  ``gc.freeze()`` once, after warm-up finishes (the dashboard's
  ``startup_tabs_rebuilt`` event), so later full passes skip the heap that
  warm-up built.

Cost: a frozen object is never collected by the cyclic collector. An object that
was alive at the freeze and later becomes part of an unreachable cycle stays in
memory for the life of the process, and finalizers on such a cycle never run.
Freezing once bounds that to whatever was alive at that moment, which is why
:func:`freeze_after_warm_up` freezes at most once per process.

The warm freeze is off by default, because it gains little: the boot freeze already
holds 97 to 99% of what is alive when warm-up ends. Measured on a gateway with 1,000
saved chats, 882,000 objects are frozen at boot and the warm freeze adds 13,000; after
a minute of work a full pass takes 50 ms with it and 52 ms without it. With many
skills, agents and Bots as well it adds 27,000 to 988,000, and the pass takes 68 and
75 ms. With the switch off, the threshold is the only change.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import os
from typing import Final

logger = logging.getLogger(__name__)

#: Turns the warm freeze on when set to ``1``, ``true``, ``yes`` or ``on``.
SWITCH_ENV: Final[str] = "KIROCREW_GC_WARM_FREEZE"
#: Generation-1 collections between two full collections (CPython's default is 10).
GEN2_THRESHOLD: Final[int] = 100

_TRUTHY_ON: Final[frozenset[str]] = frozenset({"1", "true", "yes", "on"})
_state: dict[str, bool] = {"frozen": False}


def enabled() -> bool:
    """Whether ``KIROCREW_GC_WARM_FREEZE`` turns the warm freeze on."""
    return os.environ.get(SWITCH_ENV, "").strip().lower() in _TRUTHY_ON


def apply_threshold() -> bool:
    """Ask for a generation-2 threshold of :data:`GEN2_THRESHOLD`, keeping the younger two.

    ``True`` when the collector reads it back, ``False`` on one that ignores the
    third threshold (CPython 3.14's incremental collector).
    """
    gen0, gen1, _gen2 = gc.get_threshold()
    gc.set_threshold(gen0, gen1, GEN2_THRESHOLD)
    return gc.get_threshold()[2] == GEN2_THRESHOLD


def freeze_after_warm_up() -> bool:
    """``gc.freeze()`` once per process, when the switch is on. ``True`` if it froze."""
    if not enabled() or _state["frozen"]:
        return False
    _state["frozen"] = True
    # O(1): it splices the generation lists. No gc.get_freeze_count() here, which
    # walks the whole permanent generation on the loop.
    gc.freeze()
    logger.info("GC: froze the warm-up heap (%s)", SWITCH_ENV)
    return True


async def freeze_when_warm(warm: asyncio.Event) -> None:
    """Wait for *warm* (the dashboard's ``startup_tabs_rebuilt``), then freeze once."""
    await warm.wait()
    freeze_after_warm_up()


def reset_for_tests() -> None:
    _state["frozen"] = False
