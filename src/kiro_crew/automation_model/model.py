"""Trigger, action, automation: the shapes every projection answers in."""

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

#: Who the automation stands for. A ``session`` one lives and dies with its
#: session; it never becomes a ``bot`` one without an explicit grant.
SCOPE_OWNER: Final = "owner"
SCOPE_BOT: Final = "bot"
SCOPE_SESSION: Final = "session"
SCOPES: Final = (SCOPE_OWNER, SCOPE_BOT, SCOPE_SESSION)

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
class Automation:
    """One trigger paired with one action, owned by *owner* in *scope*.

    ``store`` and ``record_id`` say which existing record this is read from, so a
    caller can always go back to the record's own controls.
    """

    id: str
    store: str
    record_id: str
    owner: str
    scope: str
    trigger: Trigger
    action: Action
    enabled: bool = True

    def __post_init__(self) -> None:
        if self.scope not in SCOPES:
            raise ValueError(f"unknown scope {self.scope!r}")
