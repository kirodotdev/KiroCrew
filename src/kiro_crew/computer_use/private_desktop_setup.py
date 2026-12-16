"""The private desktop in the setup document: its block, its state and the owner's two actions.

:mod:`kiro_crew.computer_use.setup` asks four things of this module, each blocking,
bounded and never raising:

* :func:`view` reads the ``private_desktop`` block on a Linux gateway, without starting
  anything. There is no block off Linux, in a process that is not the gateway (the CLI),
  or while the key is off on a computer that has a desktop session: a real desktop always
  wins.
  While the key is off it reads the offer again (:meth:`Owner.offer` with ``fresh``), so
  Check again sees programs installed a moment ago; while the key is on it never looks
  for a desktop, only at the owner's state and the host check.
* :func:`outcome` is the document's state when the private desktop decides it, or
  ``None`` when the native driver's own desktop check does (the desktop runs and its
  session is supported).
* :func:`start` turns the key on with one keystone save of ``{driver: native,
  virtual_desktop: true}``, keeping every other key, and asks the owner for a start.
  Before the key is on it reads the offer again and refuses unless the offer is open
  and the host allows a start, so the key is never on where it cannot run.
* :func:`stop` turns the key off and leaves ``driver`` alone. The owner's save listener
  then stops the desktop, and every app on it closes.

Neither action waits for the desktop: both only save the keystone and post to the
owner, so both run under the config lock with no deadline of their own.
"""

from __future__ import annotations

import dataclasses
import logging
import math
from collections.abc import Callable
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use import private_desktop as pd
from kiro_crew.computer_use import private_desktop_host as host
from kiro_crew.computer_use import private_desktop_spawn as spawn
from kiro_crew.computer_use.types import (
    DRIVER_NATIVE,
    DRIVER_UPSTREAM,
    PLATFORM_LINUX,
    STATE_KEY_DRIVER,
    STATE_KEY_VIRTUAL_DESKTOP,
)

logger = logging.getLogger(__name__)

ACTION_START = "start_private_desktop"
ACTION_STOP = "stop_private_desktop"
ACTIONS: tuple[str, ...] = (ACTION_START, ACTION_STOP)

PROBLEM_MISSING = "private_desktop_missing"
PROBLEM_UNAVAILABLE = "private_desktop_unavailable"
PROBLEM_FAILED = "private_desktop_failed"
PROBLEM_CRASH_LOOP = "private_desktop_crash_loop"
PROBLEM_STUCK = "private_desktop_stuck"
PROBLEM_NO_APPS = "private_desktop_no_apps"
PROBLEM_CODES: tuple[str, ...] = (
    PROBLEM_MISSING,
    PROBLEM_UNAVAILABLE,
    PROBLEM_FAILED,
    PROBLEM_CRASH_LOOP,
    PROBLEM_STUCK,
    PROBLEM_NO_APPS,
)
#: The one problem nothing in the dialog clears: the host is refused for good.
UNRECOVERABLE: frozenset[str] = frozenset({PROBLEM_UNAVAILABLE})
#: The problems :func:`outcome` gives. Each has the private desktop's own view in the
#: dialog, so a refused Start or Stop over one keeps its code.
OUTCOME_PROBLEMS: frozenset[str] = frozenset(
    {PROBLEM_MISSING, PROBLEM_UNAVAILABLE, PROBLEM_FAILED, PROBLEM_CRASH_LOOP, PROBLEM_STUCK}
)

#: The display's size as the block shows it.
SIZE = f"{spawn.SCREEN_WIDTH}x{spawn.SCREEN_HEIGHT}"
#: Programs the block names at most.
MAX_MISSING = 6

#: The restart the block names for a refusal that clears only once the gateway restarts:
#: an agent process that started while the sandbox was off and still runs, or a folder
#: removed while the gateway ran. Settings offers that restart beside the reason. A
#: restart of the chat sessions does not clear the first: the gateway's shared background
#: runtime (chat suggestions, titles) is one of the processes it counts, and only the
#: gateway's own restart ends it.
RESTART_GATEWAY = "gateway"
_CLEARED_BY_GATEWAY_RESTART = frozenset(
    {host.REFUSED_UNCONFINED_SESSION, host.REFUSED_FOLDER_CHANGED}
)

TEXT_START = "Start the private desktop."
TEXT_START_AGAIN = "Start the private desktop again once the cause is fixed."
TEXT_INSTALL = "Install the programs it needs, then check again."
#: Latched, as Settings shows it: the state and that only a Start moves it, since the
#: Start beside it is the step.
TEXT_LATCHED_STOPS = (
    "The private desktop stopped three times in ten minutes and no longer starts by itself."
)
#: A host whose Linux is too old, as Settings shows it. The reason, which names the
#: program or the kernel feature, stays the document's next step and the block's.
TEXT_TOO_OLD = "This Linux version is too old for a private desktop."
#: The refusals only a newer Linux clears.
_TOO_OLD = frozenset({host.REFUSED_A11Y_BUS_OUTSIDE, host.REFUSED_NO_PIDFD})
ERR_DESKTOP_FOUND = (
    "This computer has a desktop session, so Computer Use works on it and the private "
    "desktop does not start."
)
ERR_NO_OWNER = "The private desktop starts only in the Kiro Crew gateway on a Linux computer."
#: A running desktop whose session the check cannot use. The session's own reason stays
#: in the document's limitations; its advice is for a desktop session, not this one.
ERR_SESSION_FAILED = (
    "The private desktop runs, but its display or its accessibility bus does not answer."
)
#: The desktop check's answer on the private desktop when no window may be read.
ERR_NO_APPS = (
    "Nothing is open on the private desktop yet. Ask the agent to open an app, then run "
    "the check."
)

# The setup document's states, as ``setup`` names them.
_NOT_CONFIGURED = "not_configured"
_READY = "ready"
_ERROR = "error"
_UNSUPPORTED = "unsupported"


@dataclasses.dataclass(frozen=True)
class View:
    """The block, whether the key is on, and the host check's refusal code."""

    on: bool
    refusal: str
    block: dict[str, Any]


@dataclasses.dataclass(frozen=True)
class Outcome:
    """The document's state and its step when the private desktop decides them."""

    state: str
    user_action: str
    current: str = ""
    failed: str = ""
    problem: str = ""
    detail: str = ""


def _linux() -> bool:
    return backend_mod.platform_id_for_current_os() == PLATFORM_LINUX


def offer_withheld(keystone: dict) -> bool:
    """Whether the key is off under the open-source driver, where nothing is offered.

    That driver finds and drives sessions itself, so its setup and its calls stay its
    own; the private desktop is offered only under the native driver.
    """
    from kiro_crew.computer_use import enable_state

    if enable_state.virtual_desktop(keystone):
        return False
    return enable_state.driver_choice(keystone) == DRIVER_UPSTREAM


def host_check(owner: Any, on: bool, *, fresh: bool) -> "tuple[host.Availability, bool] | None":
    """What the host allows, and whether Start is offered; ``None`` beside a desktop session.

    While the key is *on* it never looks for a desktop and nothing is offered. While it is
    off it reads the native driver's offer (again when *fresh*), and a desktop session
    that driver can use gives ``None``. Blocking; it raises only what *owner* raises.
    """
    if on:
        return owner.availability(), False
    offer = owner.offer(fresh=fresh)
    if not offer.no_desktop:
        return None
    return offer.availability, offer.open


def view(keystone: dict) -> "View | None":
    """The ``private_desktop`` block for the setup document, or ``None`` where none applies."""
    if not _linux() or offer_withheld(keystone):
        return None
    try:
        from kiro_crew.computer_use import enable_state

        owner = pd.gateway_owner()
        if owner is None:
            return None
        on = enable_state.virtual_desktop(keystone)
        checked = host_check(owner, on, fresh=True)
        if checked is None:
            return None
        found, offered = checked
        snapshot = owner.status()
    except Exception:  # noqa: BLE001 -- no block; the session verdict stands
        logger.debug("private desktop block could not be read", exc_info=True)
        return None
    running = on and snapshot.state == pd.STATE_RUNNING
    # The reason and the restart name one verdict. A host check that refuses now gives
    # both, so the line beside Restart Kiro Crew is the refusal that restart clears; only
    # while it does not refuse does the owner's last stop reason show.
    if found.refusal:
        reason = found.reason
    else:
        reason = (snapshot.reason if on else "") or found.reason
    block = {
        "offered": offered,
        "state": snapshot.state if on else pd.STATE_OFF,
        "display": f":{snapshot.display}" if running and snapshot.display is not None else "",
        "size": SIZE if running else "",
        "missing": list(found.missing[:MAX_MISSING]),
        "install_hint": found.install_hint,
        "apps": snapshot.apps if running else 0,
        "reason": reason,
        "restart": RESTART_GATEWAY if found.refusal in _CLEARED_BY_GATEWAY_RESTART else "",
    }
    return View(on, found.refusal, block)


def _refused(found: View) -> Outcome:
    """The state for a host check that refuses: programs to install, for good, or now.

    Every refusal but missing programs names its own next step, so its reason is the
    document's whole answer.
    """
    reason = found.block["reason"]
    if found.refusal == host.REFUSED_MISSING:
        hint = found.block["install_hint"]
        return Outcome(
            _ERROR, hint or TEXT_INSTALL, failed="verify", problem=PROBLEM_MISSING, detail=reason
        )
    if found.refusal in host.PERMANENT_REFUSALS:
        return Outcome(
            _UNSUPPORTED,
            reason,
            failed="verify",
            problem=PROBLEM_UNAVAILABLE,
            detail=shown_reason(found.refusal, reason),
        )
    return Outcome(_ERROR, reason, failed="verify", problem=PROBLEM_FAILED, detail=reason)


def shown_reason(refusal: str, reason: str) -> str:
    """*reason* as Settings shows it: a Linux too old is that alone."""
    return TEXT_TOO_OLD if refusal in _TOO_OLD else reason


def check_identity() -> tuple[tuple[str, str], ...]:
    """What a passed desktop check on this account's private desktop holds for."""
    return pd.check_identity(platform_compat.effective_uid())


def outcome(
    found: View, *, native: bool, session_supported: bool, checked: bool = False
) -> "Outcome | None":
    """The document's state for *found*, or ``None`` when the desktop check decides it.

    *native* is whether the native driver is the one in use, *session_supported* what
    the session check said of the private desktop, and *checked* whether a desktop check
    on it passed on this version, which holds across starts. Each problem says one next
    step: a reason that names its own is the whole answer.
    """
    state = found.block["state"]
    reason = found.block["reason"]
    # Start and every problem sit on the check step, the first one, which a start leaves
    # current, so the steps never go back; a host refused for good fails it too.
    if not found.on:
        if found.refusal:
            return _refused(found)
        return Outcome(_NOT_CONFIGURED, TEXT_START, current="verify")
    if not native:
        # Start sets the native driver again; nothing else drives the private desktop.
        return Outcome(_NOT_CONFIGURED, TEXT_START, current="verify")
    if state == pd.STATE_RUNNING:
        if session_supported:
            return None
        return Outcome(
            _ERROR,
            TEXT_START_AGAIN,
            failed="verify",
            problem=PROBLEM_FAILED,
            detail=ERR_SESSION_FAILED,
        )
    if state == pd.STATE_LATCHED:
        # The owner's text sends the agent to Settings; here the Start beside it is the step.
        return Outcome(
            _ERROR,
            TEXT_START,
            failed="verify",
            problem=PROBLEM_CRASH_LOOP,
            detail=TEXT_LATCHED_STOPS,
        )
    if state == pd.STATE_STUCK:
        # Its own text, as latched has: its view offers the restart that text names,
        # while the block's reason is a refusal's whenever the host check refuses.
        return Outcome(
            _ERROR, pd.TEXT_STUCK, failed="verify", problem=PROBLEM_STUCK, detail=pd.TEXT_STUCK
        )
    if found.refusal:
        return _refused(found)
    if state in (pd.STATE_FAILED, pd.STATE_UNAVAILABLE):
        detail = reason or pd.TEXT_NOT_RUNNING
        return Outcome(
            _ERROR, TEXT_START_AGAIN, failed="verify", problem=PROBLEM_FAILED, detail=detail
        )
    if state == pd.STATE_STARTING:
        # No step to take: Settings reads the document again until the start ends.
        return Outcome(_NOT_CONFIGURED, "", current="verify")
    # Idle: the next call, or the desktop check, starts it. A check it passed on an
    # earlier start still holds, so setup stays ready while it waits.
    if checked:
        return Outcome(_READY, reason or pd.TEXT_NOT_STARTED)
    return Outcome(_NOT_CONFIGURED, reason or pd.TEXT_NOT_STARTED, current="verify")


def check_problem(detail: str) -> str:
    """The problem code of a failed desktop check on the private desktop."""
    return PROBLEM_NO_APPS if detail == ERR_NO_APPS else ""


def ensure_for_check() -> None:
    """Start the private desktop for the owner's desktop check; wait at most 10 s."""
    owner = pd.gateway_owner()
    if owner is not None:
        owner.ensure(math.inf, pd.TRIGGER_VERIFY)


def start(keystone_for_update: Callable[[], dict]) -> str:
    """Turn the key on and ask the owner for a start; ``""``, or why it did not.

    *keystone_for_update* reads the keystone as the base of a rewrite and raises rather
    than read a file it cannot parse as empty.
    """
    from kiro_crew.computer_use import enable_state

    owner = pd.gateway_owner()
    if owner is None or not _linux():
        return ERR_NO_OWNER
    state = keystone_for_update()
    if not enable_state.virtual_desktop(state):
        # The native driver's offer: Start sets that driver.
        offer = owner.offer(fresh=True)
        if not offer.no_desktop:
            return ERR_DESKTOP_FOUND
        if not offer.availability.ok:
            found = offer.availability
            return shown_reason(found.refusal, found.reason or pd.TEXT_NOT_RUNNING)
    state[STATE_KEY_DRIVER] = DRIVER_NATIVE
    state[STATE_KEY_VIRTUAL_DESKTOP] = True
    enable_state.save_state(state)
    owner.request_start(pd.TRIGGER_OWNER)
    return ""


def stop(keystone_for_update: Callable[[], dict]) -> None:
    """Turn the key off; the owner's save listener stops the desktop.

    It raises what the save raises: while a hand edit of the keystone waits for review,
    nothing is written and the desktop keeps running until the owner applies or
    discards that edit, as for every other save of the file.
    """
    from kiro_crew.computer_use import enable_state

    state = keystone_for_update()
    state[STATE_KEY_VIRTUAL_DESKTOP] = False
    enable_state.save_state(state)


__all__ = [
    "ACTIONS",
    "ACTION_START",
    "ACTION_STOP",
    "ERR_NO_APPS",
    "OUTCOME_PROBLEMS",
    "Outcome",
    "PROBLEM_CODES",
    "RESTART_GATEWAY",
    "View",
    "check_problem",
    "ensure_for_check",
    "host_check",
    "offer_withheld",
    "outcome",
    "start",
    "stop",
    "view",
]
