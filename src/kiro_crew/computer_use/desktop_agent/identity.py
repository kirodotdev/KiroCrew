"""Whether a computer-use caller is the desktop agent's chat, or a sub-agent of it.

A session is a desktop session when it is:

* the session the hold's current run was started for;
* a dashboard chat whose slot has origin ``desktop_agent``
  (:data:`DESKTOP_AGENT_ORIGIN`);
* the live voice's own key (:data:`VOICE_PREFIX`), which has no chat: the voice acts for the
  person who speaks, under the same hold;
* a sub-agent whose parent lineage reaches either of those;
* while a desktop turn is live, any caller this module cannot place: an empty key,
  an ``unresolved:`` placeholder the Computer Use shim sends when it could not name
  its caller, a lookup that raised or answered "unknown", a lineage that loops or runs
  deeper than :data:`MAX_LINEAGE_DEPTH`, or lookups that were never installed.

A desktop session's **root** (:func:`desktop_root`) is the first of those its lineage
reaches, starting at the caller itself: the desktop chat it is, or the one whose
sub-agent it is. The hold lets a mutating verb through only for the running run's own
root, so a desktop chat's work never acts under another chat's run. A caller this
module cannot place has no root.

Those answers take the caller's session key on its word. :func:`desktop_caller` is the
one reading every desktop decision makes, and it is given whether the transport attested
the key (the Unix-socket peer check). An attested key gets the answers above. A key no
transport attested never gets a root, so the hold never lets its mutating verb through.
While a desktop turn is live it is a desktop caller; outside one it gets
:func:`is_desktop_session`. Outside a live turn the hold refuses every desktop caller's
mutating verb anyway (it lets one through only while the run is running, and a running
run always has its turn open), so only the root needs withholding. Withholding it in
every state also refuses the caller when a run starts between this reading and the
hold's own.

The slot origin and a sub-agent's parent are dashboard state, which this package must
not import. The dashboard installs the two lookups at gateway start
(:func:`install_lookups`); until then every question is "cannot tell". The installed
lookups are one immutable value swapped in a single assignment, so a reader needs no
lock. :func:`is_desktop_session`, :func:`desktop_root` and :func:`desktop_caller` never
raise.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable

from kiro_crew.computer_use.desktop_agent import hold

logger = logging.getLogger(__name__)

#: The slot origin the desktop agent's ask route creates its chat with. Equal to
#: ``SlotOrigin.DESKTOP_AGENT`` (pinned by a test, since this package cannot import it).
DESKTOP_AGENT_ORIGIN = "desktop_agent"
#: How the key of what a live voice does by itself begins (``dashboard.live_voice_hands``). It names
#: no chat. Under it every mutating verb is held to a run, as a desktop chat's is.
VOICE_PREFIX = "dashboard:live-voice-"
#: What the Computer Use shim sends in place of a session key it could not resolve.
#: Equal to ``mcp_computer.UNRESOLVED_SESSION_PREFIX`` (pinned by a test).
UNRESOLVED_PREFIX = "unresolved:"
#: How many parent hops a lineage walk follows before it gives up as "cannot tell".
MAX_LINEAGE_DEPTH = 16

#: Session key -> the origin of the dashboard slot it names: ``""`` when the key names
#: no slot (or a slot with no origin), ``None`` when the answer cannot be read.
SlotOriginLookup = Callable[[str], "str | None"]
#: Session key -> the session that spawned it: ``""`` when the key is not a sub-agent's
#: or has no parent, ``None`` when the answer cannot be read.
ParentLookup = Callable[[str], "str | None"]


@dataclass(frozen=True)
class Lookups:
    """The two dashboard lookups the identity readings use."""

    slot_origin: SlotOriginLookup
    parent_of: ParentLookup


@dataclass(frozen=True)
class DesktopCaller:
    """How the desktop agent treats one computer-use caller.

    ``desktop`` is whether the caller gets the desktop agent's treatment, and ``root``
    the desktop chat it is or is a sub-agent of (:func:`desktop_root`): ``None`` or
    ``""`` when it has none that can be named.
    """

    desktop: bool
    root: "str | None"


_lookups: "Lookups | None" = None


def install_lookups(*, slot_origin: SlotOriginLookup, parent_of: ParentLookup) -> None:
    """Install the dashboard's lookups. Called once at gateway start."""
    global _lookups
    _lookups = Lookups(slot_origin=slot_origin, parent_of=parent_of)


def clear_lookups() -> None:
    """Drop the installed lookups (gateway teardown and tests)."""
    global _lookups
    _lookups = None


def is_desktop_session(session_key: str) -> bool:
    """Whether *session_key* gets the desktop agent's treatment. Never raises.

    Answers ``True`` whenever it cannot tell while a desktop turn is live, and
    ``False`` when it cannot tell and none is.
    """
    try:
        root = _root(session_key)
    except Exception:
        logger.debug("desktop agent identity check failed", exc_info=True)
        return _live()
    if root is None:
        return _live()
    return bool(root)


def is_desktop_chat_key(session_key: str) -> bool:
    """Whether *session_key* names a slot of origin ``desktop_agent`` itself, not a
    sub-agent of one. Never raises; ``False`` when no lookup is installed (another
    process, or a gateway off macOS) or the slot's origin cannot be read."""
    lookups = _lookups
    return lookups is not None and lookups.slot_origin(session_key) == DESKTOP_AGENT_ORIGIN


def desktop_root(session_key: str) -> "str | None":
    """The desktop chat *session_key* is, or is a sub-agent of. Never raises.

    The caller itself when it is the run's session or a slot of origin
    ``desktop_agent``, else the nearest such ancestor in its sub-agent lineage. ``""``
    when the lineage reaches none, and ``None`` when it cannot tell (the same answers
    :func:`is_desktop_session` reads as "cannot tell").
    """
    try:
        return _root(session_key)
    except Exception:
        logger.debug("desktop agent root lookup failed", exc_info=True)
        return None


def desktop_caller(session_key: str, *, attested: bool) -> DesktopCaller:
    """How the desktop agent treats the caller naming *session_key*. Never raises.

    *attested* is whether the transport attested the key. An attested key gets
    :func:`is_desktop_session` and :func:`desktop_root`. A key no transport attested
    has no root: the hold refuses its mutating verbs as a request that has ended. It
    is a desktop caller while a desktop turn is live, and its screenshots follow the
    switch; outside a live turn it is one when :func:`is_desktop_session` says so.
    """
    if attested is True:
        return DesktopCaller(
            desktop=is_desktop_session(session_key), root=desktop_root(session_key)
        )
    if _live():
        return DesktopCaller(desktop=True, root=None)
    return DesktopCaller(desktop=is_desktop_session(session_key), root=None)


def _live() -> bool:
    """Whether a desktop turn is live, read from the hold; ``True`` when unreadable."""
    try:
        return hold.get_hold().snapshot().turn_open
    except Exception:
        return True


def _root(session_key: str) -> "str | None":
    """The lineage walk: the first desktop session reached, ``""`` for none, ``None``
    when it cannot tell. May raise; the public readers catch it."""
    key = session_key if isinstance(session_key, str) else ""
    run_key = hold.get_hold().snapshot().session_key
    if run_key and key == run_key or key.startswith(VOICE_PREFIX):
        return key
    if not key or key.startswith(UNRESOLVED_PREFIX):
        return None
    lookups = _lookups
    if lookups is None:
        return None
    seen: set[str] = set()
    current = key
    for _ in range(MAX_LINEAGE_DEPTH):
        if current in seen:
            return None
        seen.add(current)
        if run_key and current == run_key:
            return current
        origin = lookups.slot_origin(current)
        if origin is None:
            return None
        if origin == DESKTOP_AGENT_ORIGIN:
            return current
        parent = lookups.parent_of(current)
        if parent is None:
            return None
        if not parent:
            return ""
        current = parent
    return None


__all__ = [
    "DESKTOP_AGENT_ORIGIN",
    "MAX_LINEAGE_DEPTH",
    "UNRESOLVED_PREFIX",
    "VOICE_PREFIX",
    "DesktopCaller",
    "Lookups",
    "clear_lookups",
    "desktop_caller",
    "desktop_root",
    "install_lookups",
    "is_desktop_session",
]
