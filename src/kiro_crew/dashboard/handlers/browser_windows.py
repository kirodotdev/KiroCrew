"""The op route's side of chat windows (``browser_harness.windows``).

Every browser op of a chat runs on that chat's own window: its own daemon owner
and helper worker (:func:`window_call`), under its own lock, admitted under the
``browser.windows.max_open`` cap (:func:`enter`). Different chats' ops run at the
same time. A window closes when its chat ends (``browser_ops.close_chat_tabs``) or
after ``browser.windows.idle_minutes`` without an op (:func:`_close_idle`), and
:func:`close_window` frees all of it: the stream, the tabs, the chat's browser
context under ``per_session``, the worker and the slot.

A chat sees and drives only its own window. The one widening is read-only: a
chat's ``tabs list`` also names the tabs of the sub-agents that report to it
(:func:`reporting_tabs`), each of which browses in a window of its own.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.browser_harness import windows
from kiro_crew.browser_harness.budgets import LOCK_WAIT_S
from kiro_crew.browser_harness.live_hub import get_live_hub
from kiro_crew.browser_harness.supervisor import BrowserRestarted

logger = logging.getLogger(__name__)


def window_call(
    supervisor: Any,
    key: str,
    hub: Any = None,
    *,
    gate: Callable[[], Awaitable[None]] | None = None,
    tag: str = "",
) -> Any:
    """The helper call of *key*'s window: its own owner and worker, and its own tab opens.

    *tag* is the caller a tab this call opens is for (``CdpRelay.open_tag``).

    With *gate* (``browser_ops.caller_checked_call``: the caller's ceiling), every
    helper first awaits it, and is pinned to the relay the window's bind recorded
    (``LiveHub.bound_relay``), so a daemon restart between the bind and a later step
    refuses the op (``BrowserRestarted``) instead of driving the new browser's
    default context. ``new_tab`` opens the tab through the relay, in the window's
    context and a new window (``windows.open_tab``), never through the daemon. A
    supervisor with no ``owner_call`` (a single-worker double) runs every helper on
    its one worker.
    """

    async def _raw(helper: str, **kwargs: Any) -> Any:
        if gate is not None:
            await gate()
            relay = hub.bound_relay(key) if hub is not None else None
            if relay is not None:
                kwargs["relay"] = relay
        owner_call = getattr(supervisor, "owner_call", None)
        if callable(owner_call) and key:
            return await owner_call(windows.owner_for(key))(helper, **kwargs)
        return await supervisor.call(helper, **kwargs)

    async def _call(helper: str, **kwargs: Any) -> Any:
        if helper != "new_tab":
            return await _raw(helper, **kwargs)
        # The relay the op's gate judged (``browser_op_pin``) and the one the window's
        # bind recorded: the tab opens only on the browser both still name, and every
        # helper of the open carries that pin.
        judged = kwargs.get("relay")
        bound = hub.bound_relay(key) if hub is not None else None
        live = getattr(supervisor, "relay", None)
        if any(pin is not None and pin is not live for pin in (judged, bound)):
            # The browser restarted since the check or the bind: both are stale.
            raise BrowserRestarted("the browser restarted during the op; its context is gone")
        relay = judged or bound or live

        async def _pinned(name: str, **kw: Any) -> Any:
            if judged is not None:
                kw.setdefault("relay", judged)
            return await _raw(name, **kw)

        context = hub.context_of(key) if hub is not None else ""
        url = str(kwargs.get("url") or "about:blank")
        own = hub.tab_claimer(key) if hub is not None else None
        return await windows.open_tab(_pinned, relay, context, url, tag, own)

    return _call


#: The window-key prefixes of a sub-agent run and a cron run (``live_session_key``).
_RUN_PREFIXES = ("subagent_", "cron_")


def _busy(text: str) -> dict[str, Any]:
    return {"ok": False, "code": "browser_busy", "error": text}


async def enter(key: str, supervisor: Any, state: Any = None) -> dict[str, Any] | None:
    """Admit *key*'s window and take its lock; the ``browser_busy`` answer if not.

    One deadline from arrival, :data:`LOCK_WAIT_S`, covers both waits: for a free
    window under the cap, then for this chat's own earlier op. The windows of
    sub-agent and cron runs that have ended are closed first (:func:`reap_ended`),
    so a finished run never holds a slot. A window a close took away while this op
    waited for its lock is admitted again before the op runs. :func:`leave` lets go.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + LOCK_WAIT_S
    max_open, idle_s = await asyncio.to_thread(windows.limits)

    def live() -> Any:
        # Read on every pass: a wait may outlast the browser it began on.
        return getattr(supervisor, "relay", None)

    await reap_ended(state, live(), keep=key)
    full = await windows.admit(key, live(), deadline, max_open, current=live)
    if full is not None:
        return _busy(windows.FULL_TEXT.format(n=full))
    lock = windows.window_lock(key)
    try:
        # A 1 ms floor: ``wait_for(timeout=0)`` cancels the acquire before it runs.
        await asyncio.wait_for(lock.acquire(), timeout=max(0.001, deadline - loop.time()))
    except asyncio.TimeoutError:
        return _busy(windows.BUSY_TEXT)
    if not windows.is_open(key, live()):
        try:
            full = await windows.admit(key, live(), deadline, max_open, current=live)
        except BaseException:
            # A cancel while waiting for a slot: no ``leave`` follows, so let go here.
            lock.release()
            raise
        if full is not None:
            lock.release()
            return _busy(windows.FULL_TEXT.format(n=full))
    # Recorded only once the lock is held, so each entry has the ``leave`` that pops it.
    _IDLE_S[key] = idle_s
    return None


#: The idle timeout ``enter`` last read for each window, so ``leave`` reads no config.
_IDLE_S: dict[str, float] = {}


def leave(key: str, relay: Any = None) -> None:
    """Release *key*'s window lock and restart its idle timer.

    *relay* is the browser the op ran on: a window admitted before the browser was up
    is recorded on it, so it counts, and is closed, like any other.
    """
    # Touched before the lock goes, so a close queued behind this op sees it ran.
    windows.touch(key, relay)
    windows.clear_media_holds(key)  # an op: the idle periods count again from here
    windows.window_lock(key).release()
    idle_s = _IDLE_S.pop(key, windows.DEFAULT_IDLE_MINUTES * 60.0)
    windows.arm_idle(key, idle_s, _close_idle)


def _held_by(key: str, live: frozenset[str]) -> bool:
    """Whether *key* is one of the *live* window keys, or a session under one of them.

    A cron run browses as ``cron:<job>`` or as ``cron:<job>:<run>`` and
    ``cron:<job>:<agent>``; each folds to the job's key plus ``_``.
    """
    return any(key == k or key.startswith(k + "_") for k in live)


def _ended_run(state: Any, key: str, running_cron: frozenset[str]) -> bool:
    """Whether *key* names a sub-agent or cron run that has ended.

    It has ended only when no run in flight browses on *key*: a sub-agent run is
    matched by the session it runs on (a continuation runs on the conversation of
    the run it continues), a cron run by its job. A key the fold shortened cannot be
    matched to its run, so it is never taken as ended; its idle timer closes it. A
    person's chat is never one: it closes its window when the chat ends.
    """
    from kiro_crew.dashboard.state import _SLOT_KEY_KEEP_CHARS

    if len(key) > _SLOT_KEY_KEEP_CHARS:
        return False
    if key.startswith(_RUN_PREFIXES[0]):
        live = _running_subagent_keys(state)
        return live is not None and not _held_by(key, live)
    if key.startswith(_RUN_PREFIXES[1]):
        return not _held_by(key, running_cron)
    return False


def _run_session(info: Any, run_id: str) -> str:
    """The session a sub-agent run browses on: a continuation runs on the one it continues."""
    return str(getattr(info, "conversation_key", "") or "") or f"subagent:{run_id}"


def _running_subagent_keys(state: Any) -> frozenset[str] | None:
    """The window keys of the sub-agent runs in flight; ``None`` when none can be read.

    ``SubagentManager.running`` is a property holding a list.
    """
    from kiro_crew.dashboard.handlers.browser_ops import live_session_key

    subagents = getattr(state, "subagents", None)
    if subagents is None:
        return None
    running = getattr(subagents, "running", None)
    if not isinstance(running, (list, tuple)):
        return None
    return frozenset(live_session_key(_run_session(info, str(info.id))) for info in running)


def _running_cron_keys() -> frozenset[str]:
    """The window keys of the cron jobs with a run in flight now (their markers). Blocking."""
    from kiro_crew import cron_inflight
    from kiro_crew.config.paths import config_dir
    from kiro_crew.dashboard.handlers.browser_ops import live_session_key

    return frozenset(
        live_session_key(f"cron:{job}") for job in cron_inflight.running_since_by_job(config_dir())
    )


async def reap_ended(state: Any, relay: Any, *, keep: str = "") -> list[str]:
    """Close the open windows of sub-agent and cron runs that ended; the keys closed.

    A window in use (its lock held or awaited, read again just before each close) is
    left to its op, so the caller never waits on another chat; *keep* is the caller's
    own. Each one is judged again once its lock is held (:func:`_still_ended`): a run of
    the same job can start on the key while the reaper waits, and its window is kept.
    """
    used = {
        k: windows.uses(k)
        for k in windows.open_keys(relay)
        if k != keep and k.startswith(_RUN_PREFIXES) and not windows.busy(k)
    }
    if not used:
        return []
    cron: frozenset[str] = frozenset()
    if any(k.startswith(_RUN_PREFIXES[1]) for k in used):
        cron = await asyncio.to_thread(_running_cron_keys)
    closed: list[str] = []
    for key, seen in used.items():
        # Read again with no await before the acquire below: a window an op took while
        # the reaper closed another is skipped at once, so the caller never waits on it.
        if not _ended_run(state, key, cron) or windows.busy(key):
            continue
        try:
            async with windows.window_lock(key):
                if not await _still_ended(state, key, relay, seen):
                    continue
                await close_window(key)
        except Exception:  # noqa: BLE001 - another chat's op is waiting; its slot is freed
            logger.warning(
                "browser: closing the window of the ended run %s failed", key, exc_info=True
            )
        closed.append(key)
        logger.info("browser: closed the window of the ended run %s", key)
    return closed


async def _still_ended(state: Any, key: str, relay: Any, seen: int | None) -> bool:
    """Under *key*'s lock: its window is open, unused since *seen*, and its run ended.

    The run is read again here, not from the reaper's earlier snapshot.
    """
    if not windows.is_open(key, relay) or windows.uses(key) != seen:
        return False
    cron: frozenset[str] = frozenset()
    if key.startswith(_RUN_PREFIXES[1]):
        cron = await asyncio.to_thread(_running_cron_keys)
    return _ended_run(state, key, cron)


def _asking(hub: Any, key: str) -> bool:
    """Whether *key*'s chat has a quick ask still waiting for the person's answer."""
    ask = getattr(hub.get(key), "ask", None)
    return ask is not None and not getattr(ask, "outcome", None)


#: How many idle periods media still playing may hold a window open, in a row. A page
#: that plays on with nobody there (a looping clip) cannot hold a slot for good.
MEDIA_HOLD_MAX = 8


async def _playing(key: str) -> bool:
    """Whether any of *key*'s tabs plays media a person can hear (``media_playing``).

    Each tab the chat owns is asked on the relay's own session, so the chat's current
    tab stays where it is. A tab that does not answer is not playing.
    """
    from kiro_crew.browser_harness.budgets import OP_TIMEOUT_S
    from kiro_crew.dashboard.handlers import browser_live

    relay = browser_live._current_relay()
    ask = getattr(relay, "media_playing", None)
    if relay is None or not callable(ask):
        return False
    owned = set(relay.agent_targets())
    for target in get_live_hub().targets_of(key):
        if target not in owned:
            continue
        try:
            if await asyncio.wait_for(ask(target), OP_TIMEOUT_S):
                return True
        except Exception:  # noqa: BLE001 - the tab did not answer: nothing plays there
            continue
    return False


async def _close_idle(key: str) -> None:
    """The idle timer fired: close the window, unless it is in use now."""
    hub = get_live_hub()
    _max_open, idle_s = await asyncio.to_thread(windows.limits)
    if (
        windows.busy(key)
        or hub.in_control(key)
        or _asking(hub, key)
        or windows.idle_for(key) < idle_s - 1.0
    ):
        windows.arm_idle(key, idle_s, _close_idle)
        return
    try:
        async with windows.window_lock(key):
            held = windows.media_holds(key) < MEDIA_HOLD_MAX and await _playing(key)
            if held:
                windows.count_media_hold(key)
            closed = not held and await close_window(key, unless_in_control=True)
    except Exception:  # noqa: BLE001 - a timer task: nobody awaits it, so log it here
        logger.warning("browser: closing the idle window of %s failed", key, exc_info=True)
        return
    if not closed:
        windows.arm_idle(key, idle_s, _close_idle)
        return
    logger.info("browser: closed the idle window of %s", key)


def running_supervisor() -> Any:
    """The gateway's supervisor when its browser is up, else ``None``. Starts nothing."""
    from kiro_crew.config.paths import config_dir
    from kiro_crew.dashboard.handlers import browser_live

    if browser_live._current_relay() is None:
        return None
    sup = importlib.import_module("kiro_crew.browser_harness.supervisor")
    return sup.get_supervisor(config_dir())


async def close_window(key: str, *, unless_in_control: bool = False) -> bool:
    """Close *key*'s window: stream, tabs, context, worker and slot. Under its lock.

    It holds the takeover fence (``LiveHub.op_fence``) throughout, so a person's
    claim either lands first or is refused once this is done (``window_closing``).
    With *unless_in_control*, a window the person holds is kept: ``False``.
    Best effort beside a close that already committed; the slot is freed whatever
    fails, so a broken window never holds the cap.
    """
    hub = get_live_hub()
    async with hub.op_fence(key):
        if unless_in_control and hub.in_control(key):
            return False
        hub.window_closing(key)
        await _close_fenced(hub, key)
    return True


async def _close_fenced(hub: Any, key: str) -> None:
    from kiro_crew.dashboard.handlers import browser_live, browser_ops

    try:
        try:
            await hub.stop_stream(key)
            relay = browser_live._current_relay()
            if relay is not None:
                browser_ops.claim_popups(hub, key, relay)
                try:
                    await relay.close_agent_targets(hub.targets_of(key))
                finally:
                    await relay.dispose_session_context(key)
        finally:
            # The worker stops even when the browser side failed: once the slot goes,
            # nothing comes back to it.
            supervisor = running_supervisor()
            release = getattr(supervisor, "release_owner", None)
            if callable(release):
                await release(windows.owner_for(key))
    finally:
        windows.closed(key)


async def reporting_tabs(
    state: Any, hub: Any, session_key: str, relay: Any
) -> list[dict[str, Any]]:
    """The open tabs of the sub-agents running for *session_key*: ``tabs list`` shows them.

    Read from the browser itself (``Target.getTargets``), not through the sub-agent's
    worker, and only tabs the relay's ledger holds as agent tabs. The caller's gate
    judges each URL before it is shown. Nothing here can switch to or act on one.
    """
    from kiro_crew.dashboard.handlers.browser_ops import live_session_key

    subagents = getattr(state, "subagents", None)
    running = getattr(subagents, "running_agents_for", None)
    if relay is None or not callable(running):
        return []
    children = [str(a.get("id") or "") for a in (running(session_key) or [])]
    lookup = getattr(subagents, "get", None)
    owned = set(relay.agent_targets())
    wanted: dict[str, str] = {}
    for child in filter(None, children):
        info = lookup(child) if callable(lookup) else None
        for target in hub.targets_of(live_session_key(_run_session(info, child))):
            if target in owned:
                wanted[target] = child
    if not wanted:
        return []
    try:
        got = await relay.send("Target.getTargets", {})
    except Exception:  # noqa: BLE001 - the list is a courtesy beside the chat's own tabs
        return []
    return [
        {
            "target_id": info.get("targetId"),
            "url": info.get("url"),
            "title": info.get("title"),
            "from": f"subagent:{wanted[info['targetId']]}",
        }
        for info in got.get("targetInfos") or []
        if isinstance(info, dict) and info.get("targetId") in wanted
    ]


__all__ = ["close_window", "enter", "leave", "reporting_tabs", "running_supervisor", "window_call"]
