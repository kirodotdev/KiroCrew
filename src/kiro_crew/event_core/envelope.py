"""The versioned event envelope every source hands the core.

A source wraps what happened in an :class:`Event` and nothing else crosses into
the core: the router, registry, guards and recorders read the envelope's fields,
and a handler reads ``payload``, whose shape its own source defines. ``version``
lets a later envelope add fields without a reader guessing what it was handed;
a field added with a default (``resource_id``) keeps the version, since no reader
of the older envelope breaks on it.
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

    ``id`` names this occurrence: a server's own event id, or for a firing
    (:func:`due`, a cron run) :func:`occurrence_id` of its resource and when it
    fell due, so a retry of the same firing keeps its id and can be de-duplicated.
    ``resource_id`` names the thing the event is about (a schedule or job id, the
    server or session an event came through, a hook session key), so a receiver
    can be looked up and an attempt record read without the payload.
    """

    source: str
    kind: str
    id: str
    payload: Mapping[str, Any] = field(default=_EMPTY)
    occurred_at: float = 0.0
    version: int = EVENT_VERSION
    resource_id: str = ""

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
    resource_id: str = "",
) -> Event:
    """An :class:`Event` stamped now unless *occurred_at* is given."""
    return Event(
        source=source,
        kind=kind,
        id=id,
        payload=MappingProxyType(dict(payload)) if payload else _EMPTY,
        occurred_at=time.time() if occurred_at is None else occurred_at,
        resource_id=resource_id,
    )


def occurrence_id(resource_id: str, occurrence: float) -> str:
    """The id of *resource_id*'s firing at *occurrence*: ``"<resource_id>@<repr>"``.

    Deterministic, so the same firing always gets the same id.
    """
    return f"{resource_id}@{occurrence!r}"


def due(schedule_id: str, occurrence: float, *, source: str = "scheduler") -> Event:
    """The one event a scheduler emits: *schedule_id* fell due at *occurrence*.

    It carries no Bot, session or job: a receiver looks those up by
    ``resource_id`` (the schedule id). ``id`` is :func:`occurrence_id` of the two.
    """
    return Event(
        source=source,
        kind=KIND_DUE,
        id=occurrence_id(schedule_id, occurrence),
        resource_id=schedule_id,
        payload=MappingProxyType({"schedule_id": schedule_id, "occurrence": occurrence}),
        occurred_at=occurrence,
    )
