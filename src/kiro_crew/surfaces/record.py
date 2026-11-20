"""The surface record: the fold of one surface unit's entries.

:func:`fold_surface` is pure: it takes a unit's entries, oldest first, and returns the
record. It can continue an earlier record, so a reader that keeps one folds only the
entries appended since. A reader that walks the unit declares the surface types it
knows (``known=SURFACE_ENTRY_TYPES``), so an entry a newer build wrote without marking
it ignorable stops the fold instead of being dropped.

Status and access rules are keyed by their anchor's canonical JSON. Two anchors are
the same spot exactly when their members are equal, whatever order the writer put
them in.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from kiro_crew.crew_log.entry_types import (
    ACCESS_SET_TYPE,
    STATUS_CLEARED_TYPE,
    STATUS_SET_TYPE,
    SURFACE_CONDUCTOR_SET_TYPE,
    SURFACE_OPENED_TYPE,
    SURFACE_TARGET_CHANGED_TYPE,
    THREAD_ANCHOR_CHANGED_TYPE,
    THREAD_CLOSED_TYPE,
    THREAD_OPENED_TYPE,
)
from kiro_crew.crew_log.schema import Entry

#: What an access state with no ``access/set`` entry means: agents may change
#: everything until the person protects something.
DEFAULT_ACCESS = "allow"


def anchor_key(anchor: Mapping[str, Any]) -> str:
    """The canonical identity of *anchor*, for keying state by spot."""
    return json.dumps(anchor, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass
class SurfaceThread:
    """One thread anchored on the surface."""

    id: str
    conversation: str
    agent: str | None
    anchor: dict[str, Any] | None
    lost: bool = False
    last_text: str | None = None
    closed: bool = False


@dataclass
class SurfaceStatus:
    """The progress shown on one spot."""

    anchor: dict[str, Any]
    state: str
    label: str | None = None
    conversation: str | None = None
    seq: int = 0


@dataclass
class SurfaceRecord:
    """Everything a surface unit says, as of its last folded entry."""

    id: str
    target: dict[str, Any] | None = None
    name: str | None = None
    conductor: dict[str, Any] | None = None
    threads: dict[str, SurfaceThread] = field(default_factory=dict)
    access_default: str = DEFAULT_ACCESS
    access_rules: dict[str, dict[str, Any]] = field(default_factory=dict)
    status: dict[str, SurfaceStatus] = field(default_factory=dict)
    last_seq: int = 0

    def to_dict(self) -> dict[str, Any]:
        """The record as JSON-ready data, threads and status in a stable order."""
        return {
            "id": self.id,
            "target": self.target,
            "name": self.name,
            "conductor": self.conductor,
            "threads": [
                {
                    "id": t.id,
                    "conversation": t.conversation,
                    "agent": t.agent,
                    "anchor": t.anchor,
                    "lost": t.lost,
                    "last_text": t.last_text,
                    "closed": t.closed,
                }
                for t in self.threads.values()
            ],
            "access": {
                "default": self.access_default,
                "rules": list(self.access_rules.values()),
            },
            "status": [
                {
                    "anchor": s.anchor,
                    "state": s.state,
                    "label": s.label,
                    "conversation": s.conversation,
                }
                for s in self.status.values()
            ],
            "last_seq": self.last_seq,
        }


def record_from_dict(raw: Mapping[str, Any]) -> SurfaceRecord:
    """The record :meth:`SurfaceRecord.to_dict` wrote, or raise ``ValueError``.

    For a savepoint the gateway wrote itself; a payload of the wrong shape is
    refused so the caller rebuilds from the unit instead of serving a guess.
    """
    try:
        record = SurfaceRecord(
            id=str(raw["id"]),
            target=dict(raw["target"]) if raw.get("target") is not None else None,
            name=raw.get("name"),
            conductor=dict(raw["conductor"]) if raw.get("conductor") is not None else None,
            access_default=str(raw["access"]["default"]),
            last_seq=int(raw["last_seq"]),
        )
        for t in raw["threads"]:
            record.threads[str(t["id"])] = SurfaceThread(
                id=str(t["id"]),
                conversation=str(t["conversation"]),
                agent=t.get("agent"),
                anchor=dict(t["anchor"]) if t.get("anchor") is not None else None,
                lost=bool(t.get("lost")),
                last_text=t.get("last_text"),
                closed=bool(t.get("closed")),
            )
        for rule in raw["access"]["rules"]:
            record.access_rules[anchor_key(rule["anchor"])] = {
                "anchor": dict(rule["anchor"]),
                "rule": str(rule["rule"]),
            }
        # ``to_dict`` lists status oldest first; the position keeps that order.
        for position, s in enumerate(raw["status"]):
            record.status[anchor_key(s["anchor"])] = SurfaceStatus(
                anchor=dict(s["anchor"]),
                state=str(s["state"]),
                label=s.get("label"),
                conversation=s.get("conversation"),
                seq=position,
            )
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"not a surface record: {exc}") from exc
    return record


def _step(record: SurfaceRecord, entry: Entry) -> None:
    data = entry.data
    kind = entry.type
    if kind in (SURFACE_OPENED_TYPE, SURFACE_TARGET_CHANGED_TYPE):
        record.target = dict(data["target"])
        if kind == SURFACE_OPENED_TYPE and "name" in data:
            record.name = data["name"]
    elif kind == SURFACE_CONDUCTOR_SET_TYPE:
        record.conductor = {"conversation": data["conversation"], "agent": data["agent"]}
    elif kind == THREAD_OPENED_TYPE:
        record.threads[data["thread"]] = SurfaceThread(
            id=data["thread"],
            conversation=data["conversation"],
            agent=data.get("agent"),
            anchor=dict(data["anchor"]),
        )
    elif kind == THREAD_ANCHOR_CHANGED_TYPE:
        thread = record.threads.get(data["thread"])
        # A change for a thread the unit never opened names nothing to change.
        if thread is None:
            return
        if data.get("lost") is True:
            thread.lost = True
            thread.anchor = None
        elif "anchor" in data:
            thread.lost = False
            thread.anchor = dict(data["anchor"])
        if "last_text" in data:
            thread.last_text = data["last_text"]
    elif kind == THREAD_CLOSED_TYPE:
        thread = record.threads.get(data["thread"])
        if thread is not None:
            thread.closed = True
    elif kind == ACCESS_SET_TYPE:
        record.access_default = data["default"]
        record.access_rules = {
            anchor_key(rule["anchor"]): {"anchor": dict(rule["anchor"]), "rule": rule["rule"]}
            for rule in data.get("rules", ())
        }
    elif kind == STATUS_SET_TYPE:
        # Popped first so a re-set status moves to the end, as a fresh one does.
        record.status.pop(anchor_key(data["anchor"]), None)
        record.status[anchor_key(data["anchor"])] = SurfaceStatus(
            anchor=dict(data["anchor"]),
            state=data["state"],
            label=data.get("label"),
            conversation=data.get("conversation"),
            seq=entry.seq,
        )
    elif kind == STATUS_CLEARED_TYPE:
        record.status.pop(anchor_key(data["anchor"]), None)


def fold_surface(
    surface_id: str, entries: Iterable[Entry], *, into: SurfaceRecord | None = None
) -> SurfaceRecord:
    """Fold *entries*, oldest first, into the record of surface *surface_id*.

    *into* continues an earlier fold: pass the record a previous call returned and
    only the entries after its ``last_seq``, and the result is the same as folding the
    whole unit again. That is what lets a reader keep a record and read only the
    unit's new tail.
    """
    record = into if into is not None else SurfaceRecord(id=surface_id)
    for entry in entries:
        _step(record, entry)
        record.last_seq = entry.seq
    return record
