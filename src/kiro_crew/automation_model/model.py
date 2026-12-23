"""Trigger, action, principal, automation: the shapes every projection answers in."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Final

TRIGGER_TIME: Final = "time"
TRIGGER_EVENT: Final = "event"
TRIGGER_WATCH: Final = "watch"
TRIGGERS: Final = (TRIGGER_TIME, TRIGGER_EVENT, TRIGGER_WATCH)

ACTION_TURN: Final = "turn"
ACTION_SCRIPT: Final = "script"
ACTION_COMMAND: Final = "command"
ACTION_NOTIFY: Final = "notify"
ACTIONS: Final = (ACTION_TURN, ACTION_SCRIPT, ACTION_COMMAND, ACTION_NOTIFY)

#: The kinds of principal an automation's creator and owner can be. A ``session``
#: owner never becomes a ``bot`` one without an explicit grant.
PRINCIPAL_PERSON: Final = "person"
PRINCIPAL_BOT: Final = "bot"
PRINCIPAL_SESSION: Final = "session"
PRINCIPALS: Final = (PRINCIPAL_PERSON, PRINCIPAL_BOT, PRINCIPAL_SESSION)

_EMPTY: Mapping[str, Any] = MappingProxyType({})


def _frozen(values: Mapping[str, Any] | None) -> Mapping[str, Any]:
    return MappingProxyType(dict(values)) if values else _EMPTY


@dataclass(frozen=True)
class Trigger:
    """When it fires: a time rule, an event, or a watched subject's change."""

    kind: str
    spec: Mapping[str, Any] = field(default=_EMPTY)

    def __post_init__(self) -> None:
        if self.kind not in TRIGGERS:
            raise ValueError(f"unknown trigger kind {self.kind!r}")
        object.__setattr__(self, "spec", _frozen(self.spec))


@dataclass(frozen=True)
class Action:
    """What it does: an agent turn, a script, a command, or a notification."""

    kind: str
    spec: Mapping[str, Any] = field(default=_EMPTY)

    def __post_init__(self) -> None:
        if self.kind not in ACTIONS:
            raise ValueError(f"unknown action kind {self.kind!r}")
        object.__setattr__(self, "spec", _frozen(self.spec))


@dataclass(frozen=True)
class Principal:
    """A person, a Bot or a session, named by its id (a user id, a Bot name, a session key)."""

    kind: str
    id: str = ""

    def __post_init__(self) -> None:
        if self.kind not in PRINCIPALS:
            raise ValueError(f"unknown principal kind {self.kind!r}")


@dataclass(frozen=True)
class Automation:
    """One trigger paired with one action, made by *creator*, standing for *owner*.

    ``target`` is where the action goes (the session a turn lands in; ``""`` when
    the record names none). Lifecycle follows ``owner``: ``target`` can change (a
    wake re-pointed at another session) without ending the automation. Loops, and
    hooks without a Bot, project ``owner`` = their session today only because their
    store records nothing else, not because an automation belongs to a session.
    ``store`` and ``record_id`` say which existing record this is read from, so a
    caller can always go back to the record's own controls.
    """

    id: str
    store: str
    record_id: str
    creator: Principal
    owner: Principal
    target: str
    trigger: Trigger
    action: Action
    enabled: bool = True
