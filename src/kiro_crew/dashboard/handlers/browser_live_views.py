"""``/api/browser/live/views/*``: a second live view of one of an app slot's own tabs.

What an app page's ``BrowserView`` with a ``tabId`` calls (RFC app-sdk-browser,
section 5), for two tabs side by side. All ``POST``, JSON body:

* ``/api/browser/live/views/tabs`` ``{"session_key"}``: the slot's own tabs,
  ``{"tabs": [{"tab_id", "url", "title", "current"}]}``, through the one browser
  door (``browser_ops.run_browser_op``, the ``tabs`` op), so the slot's tab ledger,
  its ``browserSites`` and ``capabilities.browse`` apply as to the Bot;
* ``/api/browser/live/views/open`` ``{"session_key", "tab_id"}``: start a view of
  that tab, ``{"view_key"}``. The page then shows it through the card's own routes
  under ``view_key``, which accept a view on the look-only legs only;
* ``/api/browser/live/views/close`` ``{"session_key": <view_key>}``: end it,
  ``{"closed"}``. Ending always answers, like the card's close.

Who may call, in order: the card routes' own gates (``browser_live._run``: the
internal secret refused, the dashboard owner only, ``capabilities.browse``, a slot
this dashboard holds, and 403 ``app_disabled`` while the slot's app is turned off);
then, for ``tabs`` and ``open``, an app slot (404 ``not_app_slot``), the
``app_browser_sdk`` preview on (404 ``preview_off``) and the owner's approval of
the app's ``view`` verb (403 ``permission_denied``). ``tab_id`` must be one of the
slot's own tabs (``LiveHub.targets_of``) that the browser still lists, else 404
``not_agent_tab``: never another app's, another chat's or the person's own tab.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from kiro_crew.browser_harness import live_hub_views
from kiro_crew.browser_harness.live_hub import LiveHub
from kiro_crew.dashboard.handlers import browser_live

logger = logging.getLogger(__name__)

#: A CDP target id: hex in Chromium, bounded either way.
_TAB_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


_error = browser_live._error
_slot_app = browser_live._slot_app


async def _view_refusal(request: web.Request, key: str, operation: str) -> web.Response | None:
    """An app slot, the preview on, and the app's ``view`` verb approved, or why not."""
    from kiro_crew.apps.browser_sdk import verb_refusal  # noqa: PLC0415

    app = _slot_app(request, key)
    if not app:
        browser_live._audit(request, operation=operation, outcome="denied", error="not_app_slot")
        return _error("not_app_slot", "a second view is for an app's own slot", 404)
    # Use the single authoritative gate rather than re-implementing preview + verb checks.
    refused = await asyncio.to_thread(verb_refusal, app, "view")
    if refused is not None:
        code, message = refused
        browser_live._audit(request, operation=operation, outcome="denied", error=code)
        status = 404 if code == "preview_off" else 403
        return _error(code, message, status)
    return None


def _mapped_names(hub: LiveHub, key: str) -> frozenset[str] | None:
    """The host names the running browser maps to loopback, or ``None`` when it is not *key*'s.

    A name the browser resolves to this computer by itself is inward whatever the system
    resolver says. The names are only true of the relay that holds the tab, so a browser
    that restarted since gives ``None`` and the caller refuses.
    """
    from kiro_crew.browser_harness import supervisor as supervisor_mod  # noqa: PLC0415
    from kiro_crew.config.paths import config_dir  # noqa: PLC0415

    parent = hub.get(key)
    relay = parent.relay if parent is not None else None
    bound, names = supervisor_mod.get_supervisor(config_dir()).loopback_binding()
    return names if relay is not None and bound is relay else None


async def _page_allowed(
    own_origins: tuple[str, ...], sites: tuple[str, ...], url: str, mapped: frozenset[str]
) -> bool:
    """Whether the slot may show *url*: the ``tabs list`` op's own predicate.

    The committed-URL gate, the slot's approved sites when it has any, and the host
    check that refuses a name resolving to this computer or a private network, or
    mapped to loopback by the browser (*mapped*).
    """
    from kiro_crew.apps.browser_sites import url_matches  # noqa: PLC0415
    from kiro_crew.dashboard.handlers import browser_ops  # noqa: PLC0415

    if url == "about:blank":
        return True
    # The gate reads the operator's config from disk: off the event loop.
    if not await asyncio.to_thread(browser_ops.committed_url_allowed, url, own_origins):
        return False
    if sites and not url_matches(sites, url):
        return False
    check = await browser_ops.check_listed_host(url, mapped)
    return check is None or not check.inward


async def _slot_tabs(request: web.Request, hub: LiveHub, key: str) -> list[dict[str, Any]] | None:
    """The slot's own tabs it may show, or ``None`` when no browser is running.

    Read from the running browser (:func:`live_hub_views.tab_infos`), never through a
    browser op: an op starts a browser, binds a tab and moves the slot's own card, and a
    page that only looks must do none of those.
    """
    from kiro_crew.dashboard.handlers import browser_ops  # noqa: PLC0415

    if not hub.targets_of(key):
        return []
    parent = hub.get(key)
    if parent is not None and parent.relay is not None:
        # A popup a tab opened since the last op is the slot's own too.
        browser_ops.claim_popups(hub, key, parent.relay)
    infos = await live_hub_views.tab_infos(hub, key)
    mapped = _mapped_names(hub, key)
    if infos is None or mapped is None:
        return None
    sites = await browser_ops.slot_sites(request.app["state"], key)
    own = browser_ops._own_origins(request)
    allowed = await asyncio.gather(
        *(_page_allowed(own, sites, str(t.get("url") or ""), mapped) for t in infos)
    )
    return [t for t, ok in zip(infos, allowed) if ok]


async def _shown_page_allowed(
    state: Any,
    own: tuple[str, ...],
    hub: LiveHub,
    view_key: str,
    *,
    unreadable: bool,
    url: str | None = None,
) -> bool:
    """Whether the page view *view_key*'s tab shows now may be shown.

    The address is asked of the browser, so a tab that navigated is judged on where it
    is; a caller that already read it passes it as *url*, so one address is judged and
    no second read can see another page. *unreadable* is the answer when the address
    cannot be read.
    """
    from kiro_crew.dashboard.handlers import browser_ops  # noqa: PLC0415

    parent = live_hub_views.parent_of(hub, view_key)
    sess = hub.get(view_key)
    parent_sess = hub.get(parent) if parent else None
    relay = parent_sess.relay if parent_sess is not None else None
    if sess is None or relay is None or not sess.shown_target:
        return unreadable
    if url is None:
        url = await live_hub_views.target_url(relay, sess.shown_target)
    if url is None:
        return unreadable
    mapped = _mapped_names(hub, parent)
    if mapped is None:
        return False
    sites = await browser_ops.slot_sites(state, parent)
    return await _page_allowed(own, sites, url, mapped)


async def view_page_refusal(request: web.Request, hub: LiveHub, key: str) -> bool:
    """Whether view *key* shows a page the slot may not show now.

    The sites are read fresh, so a withdrawn site ends the view. An address that cannot
    be read is no proof of a refused page.
    """
    from kiro_crew.dashboard.handlers import browser_ops  # noqa: PLC0415

    own = browser_ops._own_origins(request)
    return not await _shown_page_allowed(request.app["state"], own, hub, key, unreadable=True)


#: How long a verdict on one address is reused by a view's frame gate.
_GATE_TTL_S = 5.0


def _frame_gate(request: web.Request, hub: LiveHub, view_key: str) -> Callable[[], Awaitable[bool]]:
    """The gate a view's frames pass: its tab's current page must be allowed, else none go out.

    Asked per frame, answered from the browser's own address for the tab. The verdict on
    an address is reused for :data:`_GATE_TTL_S`, so a navigation is judged at once and
    an unchanged page costs one address read per frame. An address that cannot be read
    shows nothing.
    """
    from kiro_crew.dashboard.handlers import browser_ops  # noqa: PLC0415

    state = request.app["state"]
    own = browser_ops._own_origins(request)
    last: list[tuple[str, bool, float]] = []

    async def gate() -> bool:
        parent = live_hub_views.parent_of(hub, view_key)
        sess = hub.get(view_key)
        parent_sess = hub.get(parent) if parent else None
        relay = parent_sess.relay if parent_sess is not None else None
        if sess is None or relay is None or not sess.shown_target:
            return False
        url = await live_hub_views.target_url(relay, sess.shown_target)
        if url is None:
            return False
        now = hub._clock()
        if last and last[0][0] == url and now - last[0][2] < _GATE_TTL_S:
            return last[0][1]
        ok = await _shown_page_allowed(state, own, hub, view_key, unreadable=False, url=url)
        last[:] = [(url, ok, now)]
        return ok

    return gate


async def api_browser_live_views_tabs(request: web.Request) -> web.Response:
    """POST /api/browser/live/views/tabs: the slot's own tabs, to pick one to show."""

    async def act(hub: LiveHub, key: str, body: dict[str, Any]) -> dict[str, Any] | web.Response:
        refused = await _view_refusal(request, key, "browser_live_views_tabs")
        if refused is not None:
            return refused
        listed = await _slot_tabs(request, hub, key)
        from kiro_crew.apps.browser_page_port import _redacted  # noqa: PLC0415

        sess = hub.get(key)
        current = sess.target_id if sess is not None else ""
        tabs = [
            {
                "tab_id": t.get("target_id"),
                # Redact url and title: tab metadata is passed to app pages and
                # may contain credentials embedded in the page address.
                # _redacted runs both redact_exfiltration_urls and redact_credentials.
                "url": str(_redacted(str(t.get("url") or ""))),
                "title": str(_redacted(str(t.get("title") or ""))),
                "current": t.get("target_id") == current,
            }
            for t in listed or []
            if isinstance(t.get("target_id"), str)
        ]
        return {"tabs": tabs}

    return await browser_live._run(request, "browser_live_views_tabs", act)


async def api_browser_live_views_open(request: web.Request) -> web.Response:
    """POST /api/browser/live/views/open: show one of the slot's own tabs in a second view."""

    async def act(hub: LiveHub, key: str, body: dict[str, Any]) -> dict[str, Any] | web.Response:
        tab_id = body.get("tab_id")
        if not isinstance(tab_id, str) or not _TAB_ID_RE.fullmatch(tab_id):
            return _error("invalid_tab", "tab_id must be one of this slot's tabs", 400)
        refused = await _view_refusal(request, key, "browser_live_views_open")
        if refused is not None:
            return refused
        # Only a tab ``tabs list`` shows can be opened: the slot's site policy decides.
        listed = await _slot_tabs(request, hub, key)
        if listed is None:
            return _error("tab_gone", "that tab cannot be shown in a view", 409)
        if tab_id not in {t.get("target_id") for t in listed}:
            return _error("not_agent_tab", "that tab cannot be shown in a view", 404)
        view_key = live_hub_views.free_view_key(hub, key)
        if not view_key:
            return _error(
                "view_cap", f"this slot already has {live_hub_views.VIEW_CAP} views open", 409
            )
        browser_live.refresh_live_config(hub)
        try:
            stream = await live_hub_views.start_view(
                hub,
                key,
                view_key,
                tab_id,
                app=_slot_app(request, key),
                frame_gate=_frame_gate(request, hub, view_key),
            )
        except LookupError as exc:
            return _error(str(exc) or "not_agent_tab", "that tab cannot be shown in a view", 404)
        except Exception:
            logger.debug("start_view failed for tab %s", tab_id, exc_info=True)
            return _error("tab_gone", "that tab cannot be shown in a view", 409)
        if stream is None:
            return _error("live_off", "the live view is turned off", 409)
        view_sess = hub._sessions.get(view_key)
        if view_sess is None:
            return _error("view_closed", "the view was closed while it opened", 409)
        return {"view_key": view_key, "turn_id": view_sess.turn_id}

    return await browser_live._run(request, "browser_live_views_open", act)


async def api_browser_live_views_close(request: web.Request) -> web.Response:
    """POST /api/browser/live/views/close: end a second view. ``closed`` false for any other key.

    The body must carry ``turn_id`` matching the view's current turn so a stale
    component subscribed to a recycled key cannot close a later view.
    """

    async def act(hub: LiveHub, key: str, body: dict[str, Any]) -> dict[str, Any] | web.Response:
        turn_id = body.get("turn_id")
        if not isinstance(turn_id, str) or not turn_id:
            return _error("missing_turn_id", "turn_id is required to close a view", 400)
        sess = hub._sessions.get(key)
        if sess is None or not sess.view_of or sess.state == "done":
            return {"closed": False}
        if sess.turn_id != turn_id:
            return {"closed": False, "stale": True}
        return {"closed": await live_hub_views.stop_view(hub, key)}

    return await browser_live._run(
        request, "browser_live_views_close", act, policy=browser_live.UNGATED, views=True
    )


__all__ = [
    "api_browser_live_views_close",
    "api_browser_live_views_open",
    "api_browser_live_views_tabs",
    "view_page_refusal",
]
