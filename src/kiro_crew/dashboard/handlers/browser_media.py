"""``/api/browser/media``: the owner's play, pause, seek and volume buttons on an app page.

``POST`` body ``{"session_key", "action", "value"?}``, ``action`` one of ``play``,
``pause``, ``seek``, ``volume``; ``value`` is seconds for ``seek`` and 0-1 for
``volume``. ``action`` ``recipe`` with ``recipe: "<name>"`` runs one of the app's
approved ``permissions.browserRecipes`` (``apps/browser_recipes.py``,
``browser_harness/recipes.py``) and answers ``{"ok": true, "session_key", "recipe",
"steps"}``, or a refusal naming the failed ``step``; a recipe the owner has not
approved (or the app does not declare) is 403 ``recipe_not_approved``, and any
recipe while the ``app_browser_sdk`` Feature Preview is off is 403 ``preview_off``. ``GET ?session_key=`` reads the state: a GET, so a player's poll writes no
row through the mutating-call audit middleware. Answers ``{"ok": true, "session_key", "media": {...}}`` with the
element's state (``paused``, ``currentTime``, ``duration``, ``volume``, ``muted``),
or ``{"ok": false, "code", "error"}`` with HTTP 200 when the tab said no
(``no_media``, ``redirect_refused``, ``bad_value``), so the page reads one shape.

Who may call it, in order, like the live card's routes (``handlers/browser_live.py``):

* the internal secret is refused (403 ``internal_secret_required``): it is how the
  agent's tools reach the gateway, and these buttons are the person's, not the
  agent's;
* only the dashboard owner (403 ``owner_only``);
* ``capabilities.browse`` (403 ``policy_denied``);
* ``session_key`` must name a slot this dashboard holds (404 ``unknown_session``),
  owned by an app that holds approved ``browserSites`` (403 ``not_app_browser``),
  so this drives only a tab such an app's own agent opened.

It never starts the browser: with none running, or no tab bound to the session, it
answers 409 ``no_tab``. While the person has taken the tab over it answers
``user_in_control`` and touches nothing. It takes the lock of the session's own
window and the same per-session takeover fence the agent's ops do
(``windows.window_lock``), queueing for it through that window's media gate so
however many media requests arrive, at most one waits ahead of the chat's next op, and
another chat's window is never waited on; it makes the session's own tab its window's
current tab without raising it, and runs the walker's ``media`` method in the isolated world
(``browser_harness/media.py``). The page is judged first, so one off the app's
pages is blanked and refused.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
from typing import Any

from aiohttp import web

from kiro_crew.apps import browser_sites
from kiro_crew.browser_harness import media, recipes, windows
from kiro_crew.browser_harness.budgets import LOCK_WAIT_S, OP_TIMEOUT_S
from kiro_crew.browser_harness.governance import DASHBOARD_SURFACE_KEY
from kiro_crew.browser_harness.live_hub import get_live_hub
from kiro_crew.browser_harness.retiring_lock import RetiringLock, busy, lock_for
from kiro_crew.dashboard.handlers import browser_live, browser_ops
from kiro_crew.dashboard.handlers._shared import read_bounded_json
from kiro_crew.dashboard.handlers.browser_policy import browse_refusal

logger = logging.getLogger(__name__)

#: Largest body; a real one is under 100 bytes.
_MAX_BODY_BYTES = 1024
#: The ``action`` that runs one of the app's approved browser recipes.
RECIPE_ACTION = "recipe"


def _error(code: str, message: str, status: int) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


def _value(action: str, raw: Any) -> tuple[bool, float | None]:
    """``(ok, value)`` for *action*: a finite number for seek/volume, nothing otherwise."""
    if action not in ("seek", "volume"):
        return True, None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return False, None
    try:
        value = float(raw)
    except OverflowError:  # an int too large for a float is out of range anyway
        return False, None
    if value != value or value < 0 or (action == "volume" and value > 1):
        return False, None
    if action == "seek" and value > 7 * 24 * 3600:
        return False, None
    return True, value


def _running_supervisor() -> Any:
    """The gateway's supervisor when its browser is up, else ``None``. Starts nothing."""
    if browser_live._current_relay() is None:
        return None
    from kiro_crew.config.paths import config_dir

    sup = importlib.import_module("kiro_crew.browser_harness.supervisor")
    return sup.get_supervisor(config_dir())


#: Per chat window, one media request at a time may wait in the window's queue. Every
#: agent op and tab close of that window waits on the window's lock too
#: (``windows.window_lock``), so without this gate a page could fire a thousand GETs
#: or POSTs over its session key and the chat's next op would wait behind all of them
#: until ``browser_busy``. With it, that op waits behind at most the one media request
#: already queued (and the one running). Both locks are FIFO, so media requests still
#: run in arrival order. Another chat's window is never touched.
#: A gate leaves the dict once no media request holds or awaits it (``RetiringLock``).
_MEDIA_GATES: dict[str, RetiringLock] = {}


def media_gate(key: str) -> RetiringLock:
    """The media gate of *key*'s window (see :data:`_MEDIA_GATES`)."""
    return lock_for(_MEDIA_GATES, key)


def gate_busy(key: str) -> bool:
    """Whether a media request holds *key*'s media gate now. Makes no gate."""
    return busy(_MEDIA_GATES, key)


async def _acquire_op_lock(key: str) -> bool:
    """Take *key*'s window lock through its media gate; ``False`` once ``LOCK_WAIT_S`` passed.

    One deadline from arrival covers both waits, so a media request answers
    ``browser_busy`` no later than it does without the gate. The gate is let go as soon
    as the window lock is held (or the wait ends), so the next media request can queue
    while this one runs.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + LOCK_WAIT_S
    gate = media_gate(key)
    try:
        await asyncio.wait_for(gate.acquire(), timeout=LOCK_WAIT_S)
    except TimeoutError:
        return False
    try:
        # A 1 ms floor: ``wait_for(timeout=0)`` cancels the acquire before it runs, so
        # a lock that is free at the deadline would still answer ``browser_busy``.
        await asyncio.wait_for(
            windows.window_lock(key).acquire(), timeout=max(0.001, deadline - loop.time())
        )
    except TimeoutError:
        return False
    finally:
        gate.release()
    return True


async def api_browser_media(request: web.Request) -> web.Response:
    """POST /api/browser/media (an action) and GET (``state``) -- see the module docstring."""
    refusal = await browser_live._owner_gate(request, "browser_media")
    if refusal is not None:
        return refusal
    # Audited for an action, as the sibling routes audit theirs; a state poll is not.
    refusal = await browse_refusal(audit=request.method != "GET")
    if refusal is not None:
        return refusal
    if request.method == "GET":
        # The read a player polls: a GET, so the mutating-call audit middleware writes
        # no row per poll; it changes nothing to audit.
        body: dict[str, Any] = {"session_key": request.query.get("session_key"), "action": "state"}
    else:
        parsed, err = await read_bounded_json(request, max_bytes=_MAX_BODY_BYTES)
        if err is not None or parsed is None:
            return err if err is not None else _error("invalid_json", "invalid JSON", 400)
        body = parsed
    key = browser_live._owned_session_key(request, body)
    if key is None:
        return _error("unknown_session", "session_key does not name an open session", 404)
    action = body.get("action")
    allowed = ("state",) if request.method == "GET" else (*media.ACTIONS[1:], RECIPE_ACTION)
    if not isinstance(action, str) or action not in allowed:
        return _error("bad_action", f"action must be one of: {', '.join(allowed)}", 400)
    recipe = None
    if action == RECIPE_ACTION:
        if not await _recipes_preview_on():
            return _error("preview_off", _preview_off_text(), 403)
        recipe = await _approved_recipe(request, key, body.get("recipe"))
        if recipe is None:
            return _error(
                "recipe_not_approved",
                "the app has no recipe of that name the owner approved",
                403,
            )
    ok, value = _value(action, body.get("value"))
    if not ok:
        return _error("bad_value", "value must be seconds for seek, or 0 to 1 for volume", 400)
    sites = await browser_ops.session_sites(request, key)
    if sites == browser_sites.NO_PAGES:
        return _error("not_app_browser", browser_ops.SITES_REVOKED_TEXT, 403)
    if not sites:
        return _error("not_app_browser", "this session is not an app's own browsing session", 403)
    if action != "state" and await asyncio.to_thread(
        browser_sites.app_browser_read_only, browser_ops.session_app(request, key)
    ):
        # Play, pause, seek and recipes act on the page (an unlock click, a script).
        return _error(browser_sites.READ_ONLY_CODE, browser_sites.READ_ONLY_TEXT, 403)
    hub = get_live_hub()
    supervisor = _running_supervisor()
    if supervisor is None or not hub.target_of(key):
        return _error("no_tab", "this session has no open browser tab", 409)
    if hub.in_control(key):
        # The person holds this tab: a read or a click now could blank or move the
        # page under their hands.
        return _error("user_in_control", "you are using this browser tab", 409)
    if not await _acquire_op_lock(key):
        return _error("browser_busy", windows.BUSY_TEXT, 409)
    try:
        # The takeover's fence (``LiveHub.op_fence``), as every agent op takes it: a
        # claim waits for this to leave, and one that landed first is seen here.
        async with hub.op_fence(key):
            if action != "state":
                if await asyncio.to_thread(
                    browser_sites.app_browser_read_only, browser_ops.session_app(request, key)
                ):
                    return _error(browser_sites.READ_ONLY_CODE, browser_sites.READ_ONLY_TEXT, 403)
                hub.page_used(key)
            if hub.in_control(key):
                result = {"ok": False, "code": "user_in_control", "error": "you are using this tab"}
            elif action == RECIPE_ACTION:
                # Approval must still hold after waiting for the browser and takeover locks.
                sites = await browser_ops.session_sites(request, key)
                recipe = await _approved_recipe(request, key, body.get("recipe"))
                if not await _recipes_preview_on():
                    result = {"ok": False, "code": "preview_off", "error": _preview_off_text()}
                elif not sites or sites == browser_sites.NO_PAGES:
                    result = {
                        "ok": False,
                        "code": "not_app_browser",
                        "error": (
                            browser_ops.SITES_REVOKED_TEXT
                            if sites == browser_sites.NO_PAGES
                            else "this session is not an app's own browsing session"
                        ),
                    }
                elif recipe is None:
                    result = {
                        "ok": False,
                        "code": "recipe_not_approved",
                        "error": "the app has no recipe of that name the owner approved",
                    }
                else:
                    result = await asyncio.wait_for(
                        _run_recipe(hub, key, supervisor, sites, recipe), timeout=OP_TIMEOUT_S
                    )
            else:
                result = await asyncio.wait_for(
                    _run(hub, key, supervisor, sites, action, value), timeout=OP_TIMEOUT_S
                )
    except asyncio.TimeoutError:
        result = {"ok": False, "code": "timeout", "error": f"{action} took too long"}
    except Exception as exc:  # noqa: BLE001 - the daemon or the browser failed
        logger.warning("browser media %s failed: %s", action, type(exc).__name__)
        result = {"ok": False, "code": "browser_error", "error": "the browser did not answer"}
    finally:
        if action != "state":
            hub.note_input(key, getattr(supervisor, "relay", None))
        windows.window_lock(key).release()
    if result.get("ok"):
        # A player page driving or reading its media is the window in use.
        windows.touch(key)
    # A ``state`` read changes nothing and a player page polls it, so it writes no
    # row: one per poll would crowd real events out of the size-capped log.
    if action != "state":
        # A recipe row names the recipe and how it clicked (``recipes.CLICK_KIND``),
        # so a click the site ignored is traceable to a script click.
        named = str(body.get("recipe"))[:32]
        extra = (
            {"resources": f"{request.path} recipe={named!r} click={recipes.CLICK_KIND}"}
            if action == RECIPE_ACTION
            else {}
        )
        browser_live._audit(
            request,
            operation="browser_recipe" if action == RECIPE_ACTION else "browser_media",
            outcome="allowed" if result.get("ok") else "error",
            error="" if result.get("ok") else str(result.get("code") or ""),
            **extra,
        )
    if result.get("ok") and recipe is not None:
        return web.json_response(
            {
                "ok": True,
                "session_key": key,
                "recipe": recipe.name,
                "steps": result.get("steps"),
                "click": recipes.CLICK_KIND,
            }
        )
    if result.get("ok"):
        state = {k: v for k, v in result.items() if k not in ("ok", "center")}
        return web.json_response({"ok": True, "session_key": key, "media": state})
    return web.json_response(result)


async def _recipes_preview_on() -> bool:
    """Whether the ``app_browser_sdk`` preview that recipes sit behind is on, read fresh."""
    from kiro_crew.apps.browser_recipes import preview_on  # noqa: PLC0415

    return await asyncio.to_thread(preview_on)


def _preview_off_text() -> str:
    from kiro_crew.apps.browser_sdk import PREVIEW_OFF_TEXT  # noqa: PLC0415

    return PREVIEW_OFF_TEXT


async def _approved_recipe(request: web.Request, key: str, name: Any) -> Any:
    """The approved recipe *name* of the app that owns slot *key*, read fresh; else ``None``."""
    from kiro_crew.apps.browser_recipes import app_browser_recipes  # noqa: PLC0415

    app = browser_ops.slot_app(request.app["state"], key)
    if not app or not isinstance(name, str):
        return None
    approved = await asyncio.to_thread(app_browser_recipes, app)
    return next((r for r in approved if r.name == name), None)


async def own_tab_context(hub: Any, key: str, supervisor: Any, sites: tuple[str, ...]) -> Any:
    """An op context on *key*'s own tab, switched to without raising it; ``None`` when
    the session has no tab the gateway opened."""
    target = hub.target_of(key)
    if not target or target not in set(browser_ops._ledgered_targets(supervisor)):
        return None
    ctx = browser_ops.build_context(
        key, supervisor, hub, caller_key=DASHBOARD_SURFACE_KEY, sites=sites
    )
    tab = await ctx.helper("current_tab")
    current = (
        str(tab.get("targetId") or tab.get("target_id") or "") if isinstance(tab, dict) else ""
    )
    if current != target:
        await ctx.helper("switch_tab", target=target, activate=False)
    return ctx


_NO_TAB = {"ok": False, "code": "no_tab", "error": "this session has no open browser tab"}


async def _run(
    hub: Any,
    key: str,
    supervisor: Any,
    sites: tuple[str, ...],
    action: str,
    value: float | None,
) -> dict[str, Any]:
    """Point the daemon at *key*'s own tab, then run the media action there."""
    ctx = await own_tab_context(hub, key, supervisor, sites)
    if ctx is None:
        return dict(_NO_TAB)
    return await media.control(ctx, action, value)


async def _run_recipe(
    hub: Any, key: str, supervisor: Any, sites: tuple[str, ...], recipe: Any
) -> dict[str, Any]:
    """Point the daemon at *key*'s own tab, then run *recipe* there."""
    ctx = await own_tab_context(hub, key, supervisor, sites)
    if ctx is None:
        return dict(_NO_TAB)
    return await recipes.run(ctx, recipe)


__all__ = ["RECIPE_ACTION", "api_browser_media", "own_tab_context"]
