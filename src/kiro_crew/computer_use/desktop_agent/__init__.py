"""The desktop agent's computer-use half: who a desktop session is, and the hold on its run.

The desktop agent is a chat the owner starts from a small panel over the app they are
using. Its ``computer_*`` calls go through the same chokepoint as any other chat's
(:mod:`kiro_crew.computer_use.tools`); this package adds what differs for it:

* :mod:`.identity`: whether a caller is the desktop chat, or a sub-agent of it, which
  desktop chat that is (its root), the stricter answer for a caller nothing can place
  while a desktop turn is live, and :func:`desktop_caller`, the one reading every
  decision below makes from a session key and whether the transport attested it;
* :mod:`.hold`: the latch the person's Stop, Pause and takeover move, whose run is
  one desktop chat's alone, the pointer rule and the refused real click behind;
* :func:`screenshots_withheld`: the screenshot switch. Screenshots are withheld from a
  desktop caller unless the keystone ``desktop_agent_screenshots`` leaf is a literal
  ``true``;
* :func:`approval_declined`: a desktop session's approval request is declined at once
  when its run is not running, paused or set aside at a card;
* :func:`calling` and :func:`call_attested`: whether the call running on this thread
  came with an attested key, for the observation ceiling, which is asked by key alone.

Every function here is a thin wrapper that never raises, because each is called from
inside ``_dispatch`` or the observation ceiling, where an exception would become a
generic tool error instead of the answer the caller needs.
"""

from __future__ import annotations

import logging
import sys
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING, Callable, Final, Iterator

from kiro_crew import platform_compat
from kiro_crew.computer_use.desktop_agent import hold, identity
from kiro_crew.computer_use.desktop_agent.identity import (
    DesktopCaller,
    desktop_caller,
    is_desktop_session,
)
from kiro_crew.computer_use.types_tools import MUTATING_TOOLS
from kiro_crew.session_directive import CORE_MCP_SERVER

if TYPE_CHECKING:
    from kiro_crew.computer_use.desktop_agent.drawing import Drawings

logger = logging.getLogger(__name__)

# Per thread, because one dispatch runs synchronously on one worker thread of computer
# use's dispatch pool, and the pool reuses threads.
_call_local = threading.local()


@contextmanager
def calling(session_key: str, *, attested: bool) -> Iterator[None]:
    """Record, for the enclosed dispatch on this thread, its key and whether it was attested.

    Restores the previous record on exit, so a pooled thread never carries one call's
    answer into the next.
    """
    previous = getattr(_call_local, "call", None)
    _call_local.call = (session_key, attested is True)
    try:
        yield
    finally:
        _call_local.call = previous


def call_attested(session_key: str) -> bool:
    """Whether *session_key* is attested for the call running on this thread. Never raises.

    The running call's own answer when it names *session_key*, and ``False`` when it
    names another key. ``True`` outside any call. The live view's checks run inside
    :func:`calling` with the answer its session's dispatch had.
    """
    call = getattr(_call_local, "call", None)
    if not isinstance(call, tuple):
        return True
    key, attested = call
    return attested is True and key == session_key


def screenshots_withheld(session_key: str, *, attested: bool) -> bool:
    """Whether screenshots are withheld from the caller naming *session_key*. Never raises.

    *attested* is whether the transport attested the key (:func:`desktop_caller`).
    ``True`` for a desktop caller while the keystone leaf is anything but ``true``, and
    when the answer cannot be read at all.
    """
    try:
        if not desktop_caller(session_key, attested=attested).desktop:
            return False
        from kiro_crew.computer_use import enable_state

        return not enable_state.desktop_agent_screenshots()
    except Exception:
        logger.debug("desktop agent screenshot check failed", exc_info=True)
        return True


def hold_refusal(tool_name: str, caller: DesktopCaller) -> "str | None":
    """The hold's refusal for desktop caller *caller*'s *tool_name*, or ``None``.

    A mutating verb passes only for the running run's own desktop chat and its
    sub-agents (``caller.root``); any other caller, one whose root cannot be named
    included, is refused as a request that has ended.
    """
    try:
        return hold.get_hold().refusal_for(tool_name, caller.root)
    except Exception:
        logger.debug("desktop agent hold read failed", exc_info=True)
        return hold.REFUSAL_STOPPED if tool_name in MUTATING_TOOLS else None


def admitted_refusal(tool_name: str, caller: DesktopCaller, run: int) -> "str | None":
    """:func:`hold_refusal` for a call that passed it in *run* (:func:`run_generation`).

    A Stop and a new ask in the same chat, or a Resume, made another run since: that one
    did not ask for this call.
    """
    refusal = hold_refusal(tool_name, caller)
    return refusal or (None if run_generation() == run else hold.REFUSAL_NOT_RUNNING)


def open_refusal(session_key: str, run: int) -> "str | None":
    """BLOCKING (a takeover may still be settling). The hold's refusal for the desktop
    chat *session_key*'s ``open_in_app``, asked in *run* (:func:`run_generation`), or
    ``None``. Never raises.

    The latch the mutating ``computer_*`` verbs pass: the open raises the main window, so
    it waits out a pause and a stop as they do. *session_key* is the attested caller.
    """
    try:
        caller = desktop_caller(session_key, attested=True)
        refusal = hold.get_hold().run_refusal(caller.root)
        # A Resume or a newer ask while the open was read: that run did not ask for it.
        return refusal or (None if run_generation() == run else hold.REFUSAL_NOT_RUNNING)
    except Exception:
        logger.debug("desktop agent hold read failed", exc_info=True)
        return hold.REFUSAL_STOPPED


def run_generation() -> int:
    """Which run the hold is in now: every ask and every Resume makes a new one."""
    return hold.get_hold().snapshot().generation


#: The desktop agent's drawing tools (``mcp_tools.GIVEN_DOMAINS``; a test holds them equal).
DRAWING_TOOLS: Final = frozenset({"screen_draw", "screen_clear"})


def draws_unasked(server: str, tool: str, session_key: str) -> bool:
    """Whether this call draws, or clears a drawing, without an approval card. Never raises.

    The narrowest exemption there is: these two names of ``kirocrew-core``, from a desktop
    agent chat's own session, on a Mac. They are no reads, and no other tool or chat gets
    this. What makes it safe is what a drawing is held to, not that anyone agreed to it:
    clicks go through it, the ghost says whose it is, a clear and Stop end it, it is hidden
    beside a password field or a macOS prompt, and no text of it lies over System Settings.
    """
    if tool not in DRAWING_TOOLS or server != CORE_MCP_SERVER or not platform_compat.IS_MACOS:
        return False
    try:
        return identity.is_desktop_chat_key(session_key)
    except Exception:
        logger.debug("desktop agent drawing check failed", exc_info=True)
        return False


def approval_declined(session_key: str) -> bool:
    """Whether an approval request from *session_key* is declined at once. Never raises.

    *session_key* is the session the chat runner asks for, which the gateway named
    itself, so it is read as attested (:func:`desktop_caller`). ``False`` for a caller
    that is not a desktop caller. A desktop caller's request is asked only while the
    run is running or paused for its own desktop chat, or is set aside at a card
    (``Hold.is_aside``); once the run is stopped or has ended, or is another chat's, it is
    declined, and so it is when the hold cannot be read.
    """
    caller = desktop_caller(session_key, attested=True)
    if not caller.desktop:
        return False
    try:
        root = caller.root
        if hold.get_hold().is_aside(root):
            return False
        run = hold.get_hold().snapshot()
        if run.state not in (hold.RUN_RUNNING, hold.RUN_PAUSED):
            return True
        return not (bool(run.session_key) and isinstance(root, str) and root == run.session_key)
    except Exception:
        logger.debug("desktop agent approval check failed", exc_info=True)
        return True


def approval_declined_as_ended(session_key: str) -> bool:
    """Whether *session_key*'s approval request is declined because its run ended. Never raises.

    The part of :func:`approval_declined` that is nobody's act: the run went back to idle
    when its turn ended, there is none, it is another chat's, or the hold cannot be read.
    A run stopped for this desktop chat (the person's Stop, Computer Use turned off) is
    declined as that stop declines it, and is not this.
    """
    if not approval_declined(session_key):
        return False
    try:
        run = hold.get_hold().snapshot()
        root = identity.desktop_root(session_key)
        stopped_here = run.state == hold.RUN_STOPPED and root == run.session_key
        return not (bool(run.session_key) and stopped_here)
    except Exception:
        logger.debug("desktop agent approval check failed", exc_info=True)
        return True


def pointer_refusal() -> "str | None":
    """The pointer rule's refusal for a desktop session's pointer-moving verb, or ``None``."""
    try:
        return hold.get_hold().pointer_refusal()
    except Exception:
        logger.debug("desktop agent pointer rule failed", exc_info=True)
        return hold.REFUSAL_PERSON_ACTIVE


def click_behind_refusal(window: str, front: "Callable[[], bool | None]") -> "str | None":
    """The refusal of a real-pointer click on *window*, or ``None`` when its app is in front or
    this request has tried ``sky_click`` there. *front* asks the app, ``None`` when it does not
    say; not called when the answer changes nothing."""
    if hold.get_hold().sky_click_tried(window) or (is_front := front()):
        return None
    return hold.REFUSAL_CLICK_UNSURE if is_front is None else hold.REFUSAL_CLICK_BEHIND


@contextmanager
def sky_clicking(window: str, run: int) -> Iterator[None]:
    """Held around a desktop session's ``sky_click`` on *window*, let through in *run*: one it
    has a form of, a single or double left click.

    It counts as tried once the driver has answered, with a refusal too: where macOS or the
    app takes no ``sky_click``, the real pointer is what is left. A call that never reached
    the driver (the window moved, say) does not count.
    """
    from kiro_crew.computer_use.service import ActionRefused

    try:
        yield
    except ActionRefused:
        hold.get_hold().note_sky_click(window, run)
        raise
    hold.get_hold().note_sky_click(window, run)


def drawings() -> "Drawings | None":
    """What the desktop agent has drawn (:mod:`.drawing`), or ``None`` when it never drew.

    The module is loaded at the first drawing, so a gateway that never draws pays nothing.
    """
    # In the middle of that import the module is there and its accessor is not.
    made = getattr(sys.modules.get(f"{__name__}.drawing"), "made", None)
    return made() if made is not None else None


def end_drawings(reason: str, session_key: str = "", *, ago: float = 0.0) -> None:
    """The person ended what the chat *session_key* has drawn, or for ``""`` every chat, *ago*
    seconds before now. For any thread; never raises."""
    drawn = drawings()
    if drawn is not None:
        drawn.end(reason, session_key, ago=ago)


def note_target(name: str, pid: int, *, since_ask: bool = False) -> None:
    """Record the app a desktop session's mutating verb acts on."""
    from kiro_crew.computer_use import structured

    if not structured.may_go_on():
        # A late call of a run that is over: the target is a newer run's.
        return
    try:
        # A fast run's window counts from the ask, also one that it had to open first.
        since_ask = since_ask or structured.guarded()
        hold.get_hold().note_target(name, pid, since_ask=since_ask)
    except Exception:
        logger.debug("desktop agent target note failed", exc_info=True)


@contextmanager
def own_input() -> Iterator[None]:
    """Count as the gateway's own the HID events a pointer-moving call posts, and only those.

    Held around a ``global`` click or drag, the one kind of call that posts to the
    HID event tap; the poster tells the hold each event (see :mod:`.hold`).
    """
    with hold.get_hold().own_input():
        yield


__all__ = [
    "DesktopCaller",
    "approval_declined",
    "approval_declined_as_ended",
    "call_attested",
    "calling",
    "click_behind_refusal",
    "desktop_caller",
    "drawings",
    "draws_unasked",
    "end_drawings",
    "hold",
    "admitted_refusal",
    "hold_refusal",
    "identity",
    "is_desktop_session",
    "note_target",
    "open_refusal",
    "run_generation",
    "own_input",
    "pointer_refusal",
    "screenshots_withheld",
    "sky_clicking",
]
