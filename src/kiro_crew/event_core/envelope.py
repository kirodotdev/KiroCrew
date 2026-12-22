"""The versioned event envelope every source hands the core.

A source wraps what happened in an :class:`Event` and nothing else crosses into
the core: the router, registry, guards and recorders read the envelope's fields,
and a handler reads ``payload``, whose shape its own source defines. ``version``
lets a later envelope add fields without a reader guessing what it was handed.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

#: The envelope version this build writes and reads.
EVENT_VERSION = 1

#: ``kind`` of the one event a scheduler emits (:func:`due`).
KIND_DUE = "due"

_EMPTY: Mapping[str, Any] = MappingProxyType({})


@dataclass(frozen=True)
class Event:
    """What happened, from which source.

    ``id`` names the thing the event is about (a schedule id, an event id, a
    session key), so an attempt record can be read without the payload.
    """

    source: str
    kind: str
    id: str
    payload: Mapping[str, Any] = field(default=_EMPTY)
    occurred_at: float = 0.0
    version: int = EVENT_VERSION

    def __post_init__(self) -> None:
        if self.version != EVENT_VERSION:
            raise ValueError(f"unsupported event version {self.version}")
        if not self.source or not self.kind:
            raise ValueError("an event names its source and kind")


def event(
    source: str,
    kind: str,
    id: str,
    payload: Mapping[str, Any] | None = None,
    *,
    occurred_at: float | None = None,
) -> Event:
    """An :class:`Event` stamped now unless *occurred_at* is given."""
    return Event(
        source=source,
        kind=kind,
        id=id,
        payload=MappingProxyType(dict(payload)) if payload else _EMPTY,
        occurred_at=time.time() if occurred_at is None else occurred_at,
    )


def due(schedule_id: str, occurrence: float, *, source: str = "scheduler") -> Event:
    """The one event a scheduler emits: *schedule_id* fell due at *occurrence*.

    It carries no Bot, session or job: a receiver looks those up by the id.
    """
    return Event(
        source=source,
        kind=KIND_DUE,
        id=schedule_id,
        payload=MappingProxyType({"schedule_id": schedule_id, "occurrence": occurrence}),
        occurred_at=occurrence,
    )
