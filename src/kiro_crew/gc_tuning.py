"""Cyclic-GC tuning for the gateway, on unless ``KIROCREW_GC_WARM_FREEZE`` turns it off.

The gateway's full (generation 2) collections stop every thread, the event loop
included, for as long as it takes to walk every long-lived tracked object. Two
things make them frequent and long on a busy gateway:

* Most of the long-lived heap is built during warm-up and then never dies, yet
  each full pass walks it again. The boot freeze (``saved_chats_barrier.py``) happens
  once the saved chats are back, so what the gateway builds after it (channel
  conversations, warm caches) is not frozen.
* CPython runs a full pass whenever the objects promoted since the last one reach
  a quarter of the long-lived total, so objects that live for seconds or minutes
  keep triggering passes over the whole heap.

With the tuning on, the gateway does two things:

* :func:`apply_threshold` raises the generation-2 threshold to
  :data:`GEN2_THRESHOLD` once, at boot, so a full pass needs 100 generation-1
  collections instead of 10.
* :func:`freeze_when_warm` calls ``gc.freeze()`` once, after warm-up finishes (the
  dashboard's ``startup_tabs_rebuilt`` event), so later full passes skip the heap
  that warm-up built.

Cost: a frozen object is never collected by the cyclic collector. An object that
was alive at the freeze and later becomes part of an unreachable cycle stays in
memory for the life of the process, and finalizers on such a cycle never run.
Freezing once bounds that to whatever was alive at that moment, which is why
:func:`freeze_after_warm_up` freezes at most once per process.

On by default. ``KIROCREW_GC_WARM_FREEZE`` set to ``0``, ``false``, ``no`` or ``off``
turns it off, and then nothing here touches the collector.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import os
from typing import Final

logger = logging.getLogger(__name__)

#: Turns the tuning off when set to ``0``, ``false``, ``no`` or ``off``; any other value,
#: or none, leaves it on.
SWITCH_ENV: Final[str] = "KIROCREW_GC_WARM_FREEZE"
#: Generation-1 collections between two full collections while the tuning is on
#: (CPython's default is 10).
GEN2_THRESHOLD: Final[int] = 100

_FALSY_OFF: Final[frozenset[str]] = frozenset({"0", "false", "no", "off"})
_state: dict[str, bool] = {"frozen": False}


def enabled() -> bool:
    """Whether the tuning is on: unless ``KIROCREW_GC_WARM_FREEZE`` turns it off."""
    return os.environ.get(SWITCH_ENV, "").strip().lower() not in _FALSY_OFF


def apply_threshold() -> bool:
    """Set the generation-2 threshold to :data:`GEN2_THRESHOLD` when the tuning is on."""
    if not enabled():
        return False
    gen0, gen1, _gen2 = gc.get_threshold()
    gc.set_threshold(gen0, gen1, GEN2_THRESHOLD)
    return True


def freeze_after_warm_up() -> bool:
    """``gc.freeze()`` once per process, when the tuning is on. ``True`` if it froze."""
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
