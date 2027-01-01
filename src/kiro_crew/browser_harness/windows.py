"""Chat windows: each chat browses in a window of its own, many chats at once.

One browser, one daemon, many chats. A chat's browser work runs in its OWN window
(its own tabs), keyed by the chat's live-hub key: continuing the chat reuses that
window, a new chat gets a new one, and ops of different chats run at the same time.
Each window has a lock of its own (:func:`window_lock`): one op at a time inside a
window, many windows at once.

What makes that safe is that no op moves a tab another chat stands on. The daemon
keeps one current tab per OWNER (Browser Harness's tab ownership, ``BH_OWNER``), and
each window has its own owner (:func:`owner_for`), served by its own helper worker
(``HarnessSupervisor.call(owner=...)``). A helper an op runs therefore acts on that
chat's current tab and no other, and the daemon itself refuses a switch, an attach
or a close on a tab another owner holds (``tab-taken``).

New tabs are opened by the gateway, never by the daemon (:func:`open_tab`). The
daemon sends its creates on the relay's one connection, where nothing says which
chat a create is for, so the relay refuses them, and a chat's tab is opened by the
relay itself, in that chat's browser context and in a new window, then taken by the
chat's own worker. A tab therefore never lands in a context, or a window, of a chat
that did not ask for it.

How many windows may be open at once is ``browser.windows.max_open``
(:func:`limits`). A window is open from its chat's first admitted op until it is
closed: its chat ends (``browser_ops.close_chat_tabs``), another chat needs the place
or memory is short (``browser_windows.make_room``: the longest unused first), the time
an owner set in ``browser.windows.idle_minutes`` passed (none by default,
:func:`arm_idle`), or the browser it lived in went away (an entry on a relay other than
the running one is not counted). Past the cap an op makes room, or waits for it within
the route's one bounded wait, then answers ``browser_busy`` with :func:`full_text`.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import time
import weakref
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from kiro_crew.browser_harness.retiring_lock import RetiringLock
from kiro_crew.browser_harness.retiring_lock import busy as _busy
from kiro_crew.browser_harness.retiring_lock import lock_for

logger = logging.getLogger(__name__)

#: The daemon owner name of a chat window: this prefix plus a hash of its key, so the
#: daemon's own state file names no chat.
OWNER_PREFIX = "kc-"
_OWNER_HASH_CHARS = 20

#: The default ``browser.windows.max_open`` falls back on when the setting cannot be read.
DEFAULT_MAX_OPEN = 12
#: How many windows are let in also while memory is short, where the cap is the number above.
SHORT_MAX_OPEN = 4
#: How often an op past the cap looks again for a window that can make room.
ROOM_LOOK_S = 2.0
#: What an op answers when its own chat's earlier op holds the window past the wait.
BUSY_TEXT = "an earlier browser step of this chat is still running in its window"


def full_text(n: int, *, short: bool, on_screen: bool) -> str:
    """What an op that got no window answers, with *n* open: for the cap, or for *short*
    memory. It names no other chat, since the model of the one that asked reads it."""
    text = f"{n} chat windows are open"
    if short:
        text += " and this computer is short of memory, so no other one is added"
    else:
        text += ", the most that browser.windows.max_open allows"
    if on_screen:
        text += (
            f". All {n} are on the user's own screen and are in use, had a step in the last 15 "
            "minutes or may hold something that was not sent yet, so none was closed. Tell the "
            "user: closing a chat that is done browsing, or every window of it, can free a place"
        )
    else:
        text += (
            f". All {n} are in use or may hold something that was not sent yet, so none was "
            "closed. Tell the user: sending it can free a place, and so can closing one of those "
            "chats"
        )
    if short:
        text += f". There is room as soon as fewer than {SHORT_MAX_OPEN} are left"
        if n < DEFAULT_MAX_OPEN:
            return text + " or memory comes free"
    from kiro_crew.config.sections_browser import WINDOWS_MAX_OPEN_CAP

    if n >= WINDOWS_MAX_OPEN_CAP:
        return text
    return text + (
        f". The user can also raise the limit, to {WINDOWS_MAX_OPEN_CAP} at most: "
        "`kirocrew config set browser.windows.max_open <number>`"
    )


def owner_for(key: str) -> str:
    """The daemon owner of *key*'s window; ``""`` (the gateway's own worker) for no key."""
    if not key:
        return ""
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:_OWNER_HASH_CHARS]
    return f"{OWNER_PREFIX}{digest}"


def limits() -> tuple[int, float]:
    """``browser.windows`` ``max_open`` and the idle time in seconds (0: none), read fresh.

    The defaults when the setting cannot be read: an unreadable file must not stop
    browsing, and the defaults neither widen nor narrow what a chat may reach.
    """
    try:
        from kiro_crew.config import KiroCrewConfig

        windows = KiroCrewConfig.load().browser.windows
        return windows.max_open, (windows.idle_minutes or 0) * 60.0
    except Exception:  # noqa: BLE001 - an unreadable setting keeps the defaults
        return DEFAULT_MAX_OPEN, 0.0


@dataclass
class _Window:
    #: The relay the window's tabs live on; a window of a gone browser does not count.
    relay: Any
    last_used: float
    idle: asyncio.TimerHandle | None = None
    #: The idle periods media still playing has held the window open since its last op.
    media_holds: int = 0
    #: How many ops the window has run. A count, not a clock: two reads of
    #: ``time.monotonic`` a few milliseconds apart can be equal (about 16 ms steps on
    #: Windows), so a timestamp cannot tell whether an op ran between them.
    uses: int = 0


#: One lock per window key, held in here only while an op holds or awaits it.
_LOCKS: dict[str, RetiringLock] = {}
_OPEN: dict[str, _Window] = {}
#: Ops waiting for a free window slot: woken when a window closes.
_WAITERS: list[asyncio.Future[None]] = []


def window_lock(key: str) -> RetiringLock:
    """The one lock of *key*'s window: every op, media read and close of it holds it.

    It leaves :data:`_LOCKS` once nobody holds or awaits it (:class:`RetiringLock`),
    so a key that is done browsing keeps nothing here.
    """
    return lock_for(_LOCKS, key)


def busy(key: str) -> bool:
    """Whether an op holds or awaits *key*'s window lock now. Makes no lock."""
    return _busy(_LOCKS, key)


def _browser(window: _Window) -> Any:
    ref = window.relay
    return ref() if isinstance(ref, weakref.ref) else ref


def _alive(window: _Window, relay: Any) -> bool:
    held = _browser(window)
    return held is not None and held is relay and not getattr(held, "closed", False)


def open_keys(relay: Any) -> list[str]:
    """The keys whose windows are open on *relay*, the browser up now."""
    return [k for k, w in _OPEN.items() if _alive(w, relay)]


def relay_of(key: str) -> Any:
    """The browser *key*'s window is on, or ``None``."""
    window = _OPEN.get(key)
    return _browser(window) if window is not None else None


def is_open(key: str, relay: Any) -> bool:
    window = _OPEN.get(key)
    return window is not None and _alive(window, relay)


def _ref(relay: Any) -> Any:
    try:
        return weakref.ref(relay)
    except TypeError:  # a test double that takes no weak reference
        return relay


async def admit(
    key: str,
    relay: Any,
    deadline: float,
    max_open: int,
    current: Callable[[], Any] | None = None,
    make_room: Callable[[], Awaitable[bool]] | None = None,
    most: Callable[[], Awaitable[int]] | None = None,
) -> int | None:
    """Count *key*'s window as open on *relay*; ``None`` once it is, else the cap.

    *current* reads the browser up now; when given, it replaces *relay* on every
    pass, so an op that waited across a browser restart judges the windows against
    the new browser and never drops the windows recorded on it. *most*, when given, is
    asked on every pass too, and replaces *max_open*.

    A window already open is admitted at once. For a new one past *max_open*,
    *make_room* closes another one, and answers whether it did; while it cannot, the op
    waits for a slot until the loop time *deadline*. Windows on another relay than *relay*
    (a browser that restarted) are dropped as they are found, and a window admitted
    before any browser was up is recorded on *relay*. Such a window is never stale:
    while no browser is up it keeps its slot, so two chats that start together both
    count under the cap.
    """
    loop = asyncio.get_running_loop()
    while True:
        if most is not None:
            max_open = await most()
        if current is not None:
            relay = current()
        for w in _OPEN.values():
            if w.relay is None and relay is not None:
                w.relay = _ref(relay)  # admitted before the browser was up: it is this one's
        for stale in [k for k, w in _OPEN.items() if w.relay is not None and not _alive(w, relay)]:
            _drop(stale)
        if key in _OPEN or len(_OPEN) < max(1, max_open):
            window = _OPEN.get(key)
            if window is None:
                _OPEN[key] = _Window(relay=_ref(relay), last_used=time.monotonic())
            return None
        if make_room is not None and await make_room():
            continue
        remaining = deadline - loop.time()
        if remaining <= 0:
            return len(_OPEN)
        if make_room is not None:
            remaining = min(remaining, ROOM_LOOK_S)
        waiter: asyncio.Future[None] = loop.create_future()
        _WAITERS.append(waiter)
        try:
            await asyncio.wait_for(asyncio.shield(waiter), timeout=remaining)
        except asyncio.TimeoutError:
            pass
        finally:
            if waiter in _WAITERS:
                _WAITERS.remove(waiter)


def touch(key: str, relay: Any = None) -> None:
    """*key*'s window just ran an op, on *relay*: recorded there if it had no browser yet."""
    window = _OPEN.get(key)
    if window is not None:
        window.last_used = time.monotonic()
        window.uses += 1
        if window.relay is None and relay is not None:
            window.relay = _ref(relay)


def arm_idle(key: str, idle_s: float, on_idle: Callable[[str], Coroutine[Any, Any, None]]) -> None:
    """(Re)start *key*'s idle timer: after *idle_s* with no op, *on_idle* closes it."""
    window = _OPEN.get(key)
    if window is None:
        return
    if window.idle is not None:
        window.idle.cancel()
    loop = asyncio.get_running_loop()

    def _fire() -> None:
        window.idle = None
        task = loop.create_task(on_idle(key), name="browser-window-idle")
        _IDLE_TASKS.add(task)
        task.add_done_callback(_IDLE_TASKS.discard)

    window.idle = loop.call_later(max(1.0, idle_s), _fire)


#: Idle closes in flight, held until done (the loop keeps only weak references).
_IDLE_TASKS: set[asyncio.Task[None]] = set()


def uses(key: str) -> int | None:
    """How many ops *key*'s window has run (:attr:`_Window.uses`); ``None`` when not open."""
    window = _OPEN.get(key)
    return window.uses if window is not None else None


def media_holds(key: str) -> int:
    """The idle periods media has held *key*'s window open since its last op."""
    window = _OPEN.get(key)
    return window.media_holds if window is not None else 0


def count_media_hold(key: str) -> None:
    """Media playing held *key*'s window open for one more idle period."""
    window = _OPEN.get(key)
    if window is not None:
        window.media_holds += 1


def clear_media_holds(key: str) -> None:
    """*key*'s window ran an op: the idle periods media holds it count again from zero."""
    window = _OPEN.get(key)
    if window is not None:
        window.media_holds = 0


def idle_for(key: str) -> float:
    """Seconds since *key*'s window last ran an op; ``0`` for a window not open."""
    window = _OPEN.get(key)
    return time.monotonic() - window.last_used if window is not None else 0.0


def closed(key: str) -> None:
    """*key*'s window is gone (its tabs closed): free its slot, wake one waiting op.

    Everything the window kept goes with its :class:`_Window` entry; its lock leaves
    :data:`_LOCKS` when its last holder lets go.
    """
    _drop(key)


def _drop(key: str) -> None:
    window = _OPEN.pop(key, None)
    if window is None:
        return
    if window.idle is not None:
        window.idle.cancel()
    for waiter in list(_WAITERS):
        if not waiter.done() and not waiter.get_loop().is_closed():
            waiter.set_result(None)


async def open_tab(
    call: Callable[..., Awaitable[Any]],
    relay: Any,
    context: str,
    url: str,
    tag: str = "",
    on_open: Callable[[str], bool | None] | None = None,
) -> str:
    """Open one tab of a chat in a new window, in *context*; make it the window's current.

    The relay opens it (``CdpRelay.open_agent_tab``: ``""`` is the default context),
    then the window's own worker *call* takes it (``switch_tab``: the daemon now holds
    it for this window's owner alone) and loads *url*. With no relay that opens tabs
    (none is up, or a stand-in) the open is left to the daemon's ``new_tab``, whose
    create a real relay refuses. *tag* is the caller the tab is for
    (``CdpRelay.open_tag``: the sign-in guard gives the tab that caller's ``tabs new``).
    *on_open* records the tab as the chat's the moment the relay names it, before its
    adoption and its load, so a step that fails or is cancelled there leaves a tab the
    chat's window close still closes.
    """
    opener = getattr(relay, "open_agent_tab", None)
    if not inspect.iscoroutinefunction(opener):
        return str(await call("new_tab", url=url) or "")
    target = await opener(context, tag, on_open)
    await call("switch_tab", target=target, activate=False)
    if url != "about:blank":
        await call("goto", url=url)
    return target


def _reset_for_tests() -> None:
    for window in _OPEN.values():
        if window.idle is not None:
            window.idle.cancel()
    _OPEN.clear()
    _LOCKS.clear()
    _WAITERS.clear()
