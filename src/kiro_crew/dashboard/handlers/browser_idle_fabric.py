"""Stop the agent's browser 30 minutes after its last use (Runtime Fabric on).

Kiro's own headless Chromium holds about half a gigabyte for as long as it runs. While the
gateway runs, :func:`watch` looks at it once a minute and stops it :data:`IDLE_STOP_S`
after its last use; the next use starts it again (``HarnessSupervisor.ensure``).

A browser is in use (:func:`_in_use`) while a call or a tab is on its way, while a window has
a page in it, while a person is at a page, and while a sign-in may be in it that is not on
disk. The 30 minutes start at the latest of its own start, the last look that found it in use,
the last helper call and the last word of a download. So a chat's window stays for as long as
its chat. One with a window on a screen, the person's own browser first of all, is not ours to
stop.

The window of a sub-agent or cron run that ended does not count. Its page is closed in the last
two minutes before the stop, so that what it did last to a sign-in is on disk too; the run's
continuation, the job's next run and a person who types in the job's tab then begin on a blank
page. Nothing tells when any other run ends (a step of a workflow or of the task runner, an app's
own turn, a webhook's run), so its page keeps the browser until its window closes.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
import weakref
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from kiro_crew.browser_harness import chromium, windows
from kiro_crew.browser_harness.live_hub import LiveHub, get_live_hub
from kiro_crew.browser_harness.supervisor import (
    DISCONNECTED,
    HarnessHandle,
    HarnessSupervisor,
    get_supervisor,
)
from kiro_crew.config.paths import data_home
from kiro_crew.dashboard.handlers import browser_windows
from kiro_crew.pre_exec_stops import PRE_EXEC_STOP_TIMEOUT_SECS

if TYPE_CHECKING:
    from aiohttp import web

logger = logging.getLogger(__name__)

#: How long after its last use the browser is stopped.
IDLE_STOP_S = 30 * 60.0
#: How often the browser is looked at.
LOOK_S = 60.0

#: Browser (its relay) -> when it last told of a download, from its first tab on; ``inf`` if it
#: could not be asked.
_DOWNLOADS: "weakref.WeakKeyDictionary[Any, float]" = weakref.WeakKeyDictionary()


async def hear_downloads(relay: Any) -> None:
    """Before a tab opens in *relay*'s browser: have the browser tell of its downloads.

    A download goes on after its tab closed, and the browser tells only of those that began
    after it was asked. While it is asked, the lock of the op that opens the tab holds it; one
    that cannot be asked is not stopped. The person's own browser is left as it is.
    """
    if not getattr(relay, "headless", False) or _DOWNLOADS.get(relay, math.inf) < math.inf:
        return

    async def told(_msg: dict[str, Any]) -> None:
        _DOWNLOADS[relay] = time.monotonic()

    try:
        browser = await relay.send("Target.getTargetInfo")
        session = await relay.attach(browser["targetInfo"]["targetId"], told)
        events = {"behavior": "default", "eventsEnabled": True}
        await relay.send("Browser.setDownloadBehavior", events, session)
    except Exception:  # noqa: BLE001 - the tab opens all the same
        logger.warning("browser: its downloads are not known, so it stays when idle", exc_info=True)
        _DOWNLOADS[relay] = math.inf
        return
    _DOWNLOADS[relay] = time.monotonic()


def _holds_sign_ins(handle: HarnessHandle) -> bool:
    """Whether a sign-in may be in *handle*'s browser that is not on disk.

    Chromium's full build keeps a session-only cookie on disk and reads it at its next start.
    The headless shell, which runs where the full build cannot, never writes one, so it may hold
    one from its first tab on.
    """
    program = handle.choice.executable
    return (
        program is not None
        and program.name == chromium.BUILD_HEADLESS_SHELL
        and handle.relay in _DOWNLOADS
    )


def _person_at(hub: LiveHub, key: str) -> bool:
    """Whether a person watches *key*'s page or has taken it over, seen in the last two hours."""
    sess = hub.get(key)
    if sess is None or not (sess.visible_tabs or sess.lock.held()):
        return False
    return hub.seen_for(key) < browser_windows.KEEP_S


def _in_use(
    state: Any, sup: HarnessSupervisor, handle: HarnessHandle, running_cron: frozenset[str]
) -> bool:
    """Whether a call, a page, a person or a sign-in needs *handle*'s browser now.

    The window of a run that ended (``browser_windows._ended_run``) counts only while a person
    is at it.
    """
    relay = handle.relay
    if windows._LOCKS or sup._owner_locks or sup._call_lock.locked() or relay.opening():
        return True
    if relay.closed:
        return False  # the browser went away, and its pages with it
    if _holds_sign_ins(handle):
        return True
    hub = get_live_hub()
    pages = {*relay.agent_targets(), *relay.session_context_ids()}
    for key in windows.open_keys(relay):
        if browser_windows._ended_run(state, key, running_cron) and not _person_at(hub, key):
            pages -= {*browser_windows._tabs(hub, key, relay), relay.session_context(key)}
    return bool(pages)


async def _stop_unused(
    state: Any, sup: HarnessSupervisor, running_cron: frozenset[str], in_use_at: float
) -> float:
    """:func:`look` under the supervisor's lock. No await lies between its judgement and the
    teardown's first step, so no use can come between them."""
    handle = sup._handle
    if handle is not None:
        if not handle.relay.headless:
            return in_use_at
        now = time.monotonic()
        if _in_use(state, sup, handle, running_cron):
            return now
        told = _DOWNLOADS.get(handle.relay, 0.0)
        idle = now - max(in_use_at, handle.started_at, handle.last_ok_at or 0.0, told)
        if idle < IDLE_STOP_S:
            if idle >= IDLE_STOP_S - 2 * LOOK_S:
                # What is open is of runs that ended. A page can renew a sign-in until it closes,
                # Chromium takes up to 30 seconds to write it, and the stop does not wait for that.
                await handle.relay.close_agent_targets()
            return in_use_at
    elif sup._cut_handle is None:
        return in_use_at
    try:
        await sup._teardown()
    finally:
        sup._set(DISCONNECTED, "")
    logger.info("browser: stopped, since nobody used it; the next use starts it again")
    return in_use_at


async def look(state: Any, sup: HarnessSupervisor, in_use_at: float) -> float:
    """Look at *sup*'s browser once; stop it when its last use is :data:`IDLE_STOP_S` ago.

    Returns when a look last found it in use: now, or *in_use_at* as the look before gave it.
    A use that comes during the stop waits for the supervisor's lock and then starts a fresh
    browser. A stop that outlasts the time the gateway's exit gives the same stop is cut with a
    ``TimeoutError``, and the next use or the next look finishes it.
    """
    if sup._handle is None and sup._cut_handle is None:
        return in_use_at  # none of ours: a daemon that answers on the socket is not ours to stop
    running_cron = await asyncio.to_thread(browser_windows._running_cron_keys)
    async with sup._ensure_lock:
        stopping = _stop_unused(state, sup, running_cron, in_use_at)
        return await asyncio.wait_for(stopping, PRE_EXEC_STOP_TIMEOUT_SECS)


async def _look_forever(app: web.Application) -> None:
    in_use_at = 0.0
    while True:
        await asyncio.sleep(LOOK_S)
        try:
            in_use_at = await look(app["state"], get_supervisor(data_home()), in_use_at)
        except Exception:  # noqa: BLE001 - a look that fails does not end the watch
            logger.warning("browser: a look at whether it is unused failed", exc_info=True)


async def watch(app: web.Application) -> AsyncIterator[None]:
    """The gateway's cleanup context: look at its browser for as long as it runs.

    It ends before the cleanup hooks, one of which stops the browser for good.
    """
    task = asyncio.create_task(_look_forever(app), name="browser-idle-stop")
    yield
    task.cancel()
    await asyncio.wait({task})
