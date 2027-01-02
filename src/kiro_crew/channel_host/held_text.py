"""Text an inbox event names but does not carry: turned back into its text at hand-over.

The chat inbox file (``channel-host/``) is readable inside the sandbox, so an event whose
text a third party wrote under one chat's sign-in (a remote MCP server's event, a
webhook's body) must not sit there: any agent on the install could read it. Such a sender
keeps the text in a hidden store of its own and sends an event that carries a reference
(``data[HELD_KEY]``) and a fixed line (``data["text"]``) with no outside text in it. An
older build, which does not know the key, shows the fixed line, untrusted.

At hand-over the Receiver, which runs outside the sandbox, reads the text once, in a
thread (:func:`read_all`, :func:`resolve`), and tells :func:`let_go` once the inbox let go
of the row (its turn started, or it left with none). A reference is honoured only for the
inbox address its sender held it for.

:func:`resolve` answers, for one event:

- ``None``: it names no held text, or its kind hands its rows over itself
  (``register(..., hands_over=True)``): the Receiver treats it as before;
- the text;
- :data:`GONE`: a readable store says it has no such text for this address: the row
  leaves with no turn and :func:`lost` is told once;
- :data:`WAIT`: it cannot be told yet (no store of its kind registered, or its read
  failed): the row is set aside and read again later; never lost, never let go.

A kind's store is registered by its sender, or opened on the first read of that kind from
:data:`_OPENERS` when its file exists, so its rows are read also while its sender is off.
Every call is blocking unless it says otherwise, and none raises for an unknown reference.
"""

from __future__ import annotations

import contextvars
import importlib
import logging
import threading
from typing import Any, Optional, Protocol, Union

logger = logging.getLogger(__name__)

#: The key under an inbox event's ``data`` that names held text: ``{"kind", "ref"}``.
HELD_KEY = "held"
#: The longest kind and reference read from an event.
_KIND_MAX = 64
_REF_MAX = 512
#: A kind's store opened on its first read when no sender registered one: ``module:func``,
#: the function taking nothing and answering the store, or None when it keeps no file.
_OPENERS = {"mcp-event": "kiro_crew.mcp_gateway.remote_held_texts:existing_store"}


class Gone:
    """What :func:`resolve` answers when a readable store has no such text."""

    def __repr__(self) -> str:
        return "GONE"


class Wait:
    """What :func:`resolve` answers when it cannot tell yet."""

    def __repr__(self) -> str:
        return "WAIT"


#: A reference whose text is gone, or is not this inbox's (compared by identity).
GONE = Gone()
#: A reference that cannot be read now (compared by identity).
WAIT = Wait()
#: One read's answer.
Resolved = Union[str, None, Gone, Wait]


class HeldTexts(Protocol):
    """One sender's hidden store. Blocking; never raises for an unknown *ref*."""

    def text(self, ref: str, address: str) -> Optional[str]:
        """The text held under *ref* for the inbox *address*; None when it has none."""
        ...

    def let_go(self, ref: str, address: str) -> None:
        """The inbox *address* let go of the row: the text held under *ref* for that
        address may go now (one held for another address stays)."""
        ...

    def lost(self, ref: str, address: str) -> None:
        """A reference was handed over and its text was gone: told once."""
        ...


_STORES: dict[str, HeldTexts] = {}
#: The kinds whose sender hands its rows over itself.
_SELF: set[str] = set()
_LOCK = threading.Lock()
#: The references already told :func:`lost`, oldest first, so each is told once.
_TOLD: dict[tuple[str, str], None] = {}
_TOLD_MAX = 4096
#: The texts one look read, by event id, handed to the Receiver with no second read.
given: contextvars.ContextVar[dict[str, str]] = contextvars.ContextVar("held_text_given")


def register(kind: str, store: HeldTexts, *, hands_over: bool = False) -> None:
    """Read references of *kind* through *store* from now on. *hands_over*: its sender
    hands its rows over itself, so only :func:`let_go` reaches *store* from here."""
    with _LOCK:
        _STORES[kind] = store
        if hands_over:
            _SELF.add(kind)
        else:
            _SELF.discard(kind)


def unregister(kind: str, store: HeldTexts) -> None:
    """Stop reading *kind*, if it is still *store*'s."""
    with _LOCK:
        if _STORES.get(kind) is store:
            del _STORES[kind]
            _SELF.discard(kind)


def reference(kind: str, ref: str) -> dict[str, str]:
    """The value an event carries under ``data[HELD_KEY]``."""
    return {"kind": kind, "ref": ref}


def held_of(event: Any) -> Optional[tuple[str, str]]:
    """``(kind, ref)`` an inbox event names, None when it names none it may use. No I/O.

    A reference is bound to its event: its ref is the event's own id (which the
    gateway's signature covers), and a schedule's wake or any event whose text is its
    setter's own (``own``) names none, so outside text never enters a trusted wake. The
    caller still checks the event is signed for the inbox it came from."""
    from kiro_crew.channel_host.wake_rights import WAKE_TYPE

    if not isinstance(event, dict):
        return None
    data = event.get("data")
    held = data.get(HELD_KEY) if isinstance(data, dict) else None
    if not isinstance(held, dict) or not isinstance(data, dict):
        return None
    kind, ref = held.get("kind"), held.get("ref")
    if not (isinstance(kind, str) and isinstance(ref, str)):
        return None
    if not (0 < len(kind) <= _KIND_MAX and 0 < len(ref) <= _REF_MAX):
        return None
    if ref != event.get("id") or event.get("type") == WAKE_TYPE or data.get("own") is True:
        return None
    return kind, ref


def hands_over(event: Any) -> bool:
    """Whether *event*'s kind was registered as handing its rows over itself. No I/O."""
    held = held_of(event)
    with _LOCK:
        return held is not None and held[0] in _SELF


def _store(kind: str) -> Optional[HeldTexts]:
    with _LOCK:
        store = _STORES.get(kind)
    if store is not None:
        return store
    opener = _OPENERS.get(kind)
    if opener is None:
        return None
    module, _, name = opener.partition(":")
    try:
        opened = getattr(importlib.import_module(module), name)()
    except Exception:  # noqa: BLE001 - not now: its rows wait, nothing is lost
        logger.warning("held text: the %s store could not be opened", kind)
        return None
    if opened is None:
        return None
    with _LOCK:
        # A sender that registered meanwhile keeps its own.
        return _STORES.setdefault(kind, opened)


def resolve(event: Any, address: str) -> Resolved:
    """The text *event* names for the inbox *address*, or what to do instead (see the
    module docstring)."""
    held = held_of(event)
    if held is None or hands_over(event):
        return None
    store = _store(held[0])
    if store is None:
        return WAIT
    try:
        text = store.text(held[1], address)
    except Exception:  # noqa: BLE001 - unreadable now is no answer, never a loss
        logger.warning("held text: the %s store could not be read for %s", held[0], held[1])
        return WAIT
    return text if isinstance(text, str) else GONE


def read_all(events: list[tuple[str, Any]], address: str) -> dict[str, Resolved]:
    """:func:`resolve` of each ``(id, event)`` that names held text, by id: one look's
    reads, in one thread call."""
    return {
        row_id: resolve(event, address)
        for row_id, event in events
        if held_of(event) is not None and not hands_over(event)
    }


def let_go(event: Any, address: str) -> None:
    """The inbox *address* let go of *event*'s row (signed for it: the caller checks):
    its kind's store may remove the text. A kind with no store yet keeps it."""
    held = held_of(event)
    if held is None:
        return
    store = _store(held[0])
    if store is None:
        return
    try:
        store.let_go(held[1], address)
    except Exception:  # noqa: BLE001 - kept: a text is never removed on a guess
        logger.warning("held text: the %s store kept %s", held[0], held[1])


def lost(event: Any, address: str) -> None:
    """*event* was handed over and its text was gone: logged once, and its store told."""
    held = held_of(event)
    if held is None or hands_over(event):
        return
    with _LOCK:
        if held in _TOLD:
            return  # a drop the inbox did not take yet is looked at again: told once
        _TOLD[held] = None
        while len(_TOLD) > _TOLD_MAX:
            del _TOLD[next(iter(_TOLD))]
    logger.warning("held text: %s %s was gone at hand-over; no turn starts", *held)
    store = _store(held[0])
    if store is None:
        return
    try:
        store.lost(held[1], address)
    except Exception:  # noqa: BLE001 - the log line above stands
        logger.warning("held text: the %s store was not told of %s", held[0], held[1])


__all__ = [
    "GONE",
    "HELD_KEY",
    "WAIT",
    "Gone",
    "HeldTexts",
    "Resolved",
    "Wait",
    "given",
    "hands_over",
    "held_of",
    "let_go",
    "lost",
    "read_all",
    "reference",
    "register",
    "resolve",
    "unregister",
]
