"""A pod's last ``status`` answer, kept on the gateway for lanes that bill per call.

On a lane whose every Run Command is charged (a hybrid-activated node), an app page that
polls a pod's status every few seconds would cost more than the host. Such a lane's
transport says how long an answer may be reused: the optional transport method
``status_cache_secs(answer) -> float``. A lane without it (EC2, an attached host) caches
nothing, so its status is read on every call exactly as before.

What keeps a reused answer honest:

* the table lives on the gateway's state, keyed ``(host, pod)``, never in a module global;
* ``up``, ``restart`` and ``down`` drop the pod's entry before and after they run, so the
  next ``status`` after a change reads the host, even if an older read finishes later;
* the time an answer may be kept is bounded by :data:`MAX_KEEP_SECS` whatever the lane
  says, and the table holds at most :data:`MAX_ENTRIES` answers (oldest dropped);
* on such a lane, a read that finds another read of the same pod still running waits for
  that one's answer (:func:`in_flight`, :func:`share`) instead of paying for its own, and
  an invalidation drops the running read too, so a read after it reads the host again.

The answer is the host's raw one: everything core derives from it (the view, the redaction,
an attached host's key state) still runs on every call.
"""

from __future__ import annotations

import copy
import math
import time
from typing import Any, Optional
from weakref import WeakValueDictionary

#: The gateway state attribute that holds the table.
STATE_ATTR = "app_host_pod_status_cache"
#: The longest any lane may keep an answer, in seconds.
MAX_KEEP_SECS = 900.0
#: The most answers kept at once, across every app and host.
MAX_ENTRIES = 256


def now() -> float:
    """The clock entries are kept by; read at call time, so a test may replace it."""
    return time.monotonic()


def _table(state: Any) -> dict[tuple[str, str], tuple[float, dict[str, Any]]]:
    table = getattr(state, STATE_ATTR, None)
    if not isinstance(table, dict):
        table = {}
        setattr(state, STATE_ATTR, table)
    return table


class _Generation:
    """Reads of one pod share this identity until invalidation or the last reader exits."""


def _generations(state: Any) -> WeakValueDictionary[tuple[str, str], _Generation]:
    generations = getattr(state, "app_host_pod_status_generations", None)
    if generations is None:
        generations = state.app_host_pod_status_generations = WeakValueDictionary()
    return generations


def generation(state: Any, job_id: str, name: str) -> _Generation:
    """Capture the pod's generation before awaiting the transport."""
    return _generations(state).setdefault((job_id, name), _Generation())


def billed(transport: Any) -> bool:
    """Whether *transport*'s lane keeps status answers (it says how long: it bills each call)."""
    return callable(getattr(transport, "status_cache_secs", None))


def _flights(state: Any) -> dict[tuple[str, str], tuple[Any, Any]]:
    flights = getattr(state, "app_host_pod_status_flights", None)
    if not isinstance(flights, dict):
        flights = state.app_host_pod_status_flights = {}
    return flights


def in_flight(state: Any, job_id: str, name: str) -> Optional[tuple[Any, Any]]:
    """``(task, row)`` of the status read of pod *name* still running, or ``None``."""
    entry = _flights(state).get((job_id, name))
    return entry if entry is not None and not entry[0].done() else None


def share(state: Any, job_id: str, name: str, task: Any, row: Any) -> tuple[Any, Any]:
    """Record *task* as pod *name*'s running status read, with the *row* it fills in; it
    leaves the table when it ends."""
    flights = _flights(state)
    entry = (task, row)
    flights[(job_id, name)] = entry

    def ended(done: Any) -> None:
        if flights.get((job_id, name)) is entry:
            flights.pop((job_id, name), None)
        if not done.cancelled():
            done.exception()  # retrieved: every waiter got it already

    task.add_done_callback(ended)
    return entry


def keep_secs(transport: Any, answer: dict[str, Any]) -> float:
    """How long *answer* may be reused on *transport*'s lane; ``0.0`` when not at all."""
    method = getattr(transport, "status_cache_secs", None)
    if not callable(method):
        return 0.0
    try:
        secs = float(method(answer))
    except Exception:  # noqa: BLE001 - a lane that cannot say caches nothing
        return 0.0
    if not math.isfinite(secs) or secs <= 0:
        return 0.0
    return min(secs, MAX_KEEP_SECS)


def read(state: Any, job_id: str, name: str) -> Optional[dict]:
    """The kept answer for pod *name* on host *job_id*, or ``None`` when there is none."""
    entry = _table(state).get((job_id, name))
    if entry is None:
        return None
    until, answer = entry
    if now() >= until:
        _table(state).pop((job_id, name), None)
        return None
    return copy.deepcopy(answer)


def remember(
    state: Any,
    job_id: str,
    name: str,
    answer: dict[str, Any],
    secs: float,
    *,
    observed: Optional[_Generation] = None,
) -> None:
    """Keep a cacheable answer only if its read did not span an invalidation."""
    if secs <= 0 or (
        observed is not None and _generations(state).get((job_id, name)) is not observed
    ):
        return
    table = _table(state)
    table[(job_id, name)] = (now() + secs, copy.deepcopy(answer))
    while len(table) > MAX_ENTRIES:
        oldest = min(table, key=lambda key: table[key][0])
        table.pop(oldest, None)


def forget(state: Any, job_id: str, name: str = "") -> None:
    """Drop pod *name*'s kept answer on host *job_id*, or every pod's when *name* is ``""``."""
    for table in (_table(state), _generations(state), _flights(state)):
        if name:
            table.pop((job_id, name), None)
        else:
            for key in [k for k in table if k[0] == job_id]:
                table.pop(key, None)


__all__ = [
    "MAX_ENTRIES",
    "MAX_KEEP_SECS",
    "STATE_ATTR",
    "billed",
    "forget",
    "generation",
    "in_flight",
    "keep_secs",
    "read",
    "remember",
    "share",
]
