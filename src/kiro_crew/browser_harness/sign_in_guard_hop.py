"""The sign-in guard's answers to a step at the sign-in service and to a page's own
sign-in request (:mod:`sign_in_hop`).

:class:`~kiro_crew.browser_harness.sign_in_guard.SignInGuard` delegates here: each
function takes the guard, reads its per-tab state and answers the paused request
through it. The guard module stays the import path; the window, the landing cap,
the outcome name, the audit row and the header reader are its own, read from it at
call time.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import sys
import time
from collections.abc import Mapping
from types import ModuleType
from typing import TYPE_CHECKING, Any

from kiro_crew.browser_harness import credentials, sign_in_hop
from kiro_crew.browser_harness.sign_in_urls import _as_sent, digest, host_of

if TYPE_CHECKING:
    from kiro_crew.browser_harness.sign_in_guard import SignInGuard

logger = logging.getLogger("kiro_crew.browser_harness.sign_in_guard")

#: The most sign-in steps one tab has the provider answer within the guard's
#: ``RETRY_WINDOW_S`` (:mod:`sign_in_hop`); past it a chain that keeps coming
#: back goes on as the browser's own, with one ``RATE_CAP`` row a window. One sign-in can take several: a Microsoft 365
#: sign-in passes the identity provider twice, then once more for the app it opens.
HOPS_MAX = 6
#: The most of a page's own requests to a sign-in host one tab has the provider answer
#: on one page load within the guard's ``RETRY_WINDOW_S``
#: (:data:`sign_in_hop.FETCH_METHOD`); a page asks for one result per API it calls, so
#: more than :data:`HOPS_MAX`, but never unbounded. A page that lands starts it again.
FETCHES_MAX = 12
#: The most of a tab's page requests the provider answers within the window across
#: every load, a landing included: a page that reloads itself is not signed without
#: bound. As many loads as :data:`HOPS_MAX` lets a sign-in chain make.
FETCHES_WINDOW_MAX = FETCHES_MAX * HOPS_MAX


def _guard_module() -> ModuleType:
    """The guard module, looked up at call time: it imports this one."""
    return sys.modules["kiro_crew.browser_harness.sign_in_guard"]


def _rate_capped(guard: SignInGuard, target_id: str, host: str, via: str, now: float) -> None:
    """A cap stopped the provider answering on *target_id*: one ``not_signed`` row with
    ``RATE_CAP`` for that cap (*via*) per tab and *host* a window, never a URL."""
    g = _guard_module()
    # A page chooses the host it moves to, so a key past the window is dropped, never kept.
    guard._capped_at = {k: t for k, t in guard._capped_at.items() if now - t < g.RETRY_WINDOW_S}
    key = (target_id, via, host)
    if key in guard._capped_at:
        return
    guard._capped_at[key] = now
    outcome = {
        "outcome": g.OUTCOME_NOT_SIGNED,
        "provider": credentials.provider_name(guard.provider),
        "host": host or "-",
        "reason": g.RATE_CAP,
        "via": via,
    }
    g._audit(outcome)
    guard._record(target_id, outcome)


def hop_hosts(guard: SignInGuard, target_id: str, event: Mapping[str, Any]) -> tuple[str, ...]:
    """Where the callback may send the tab when this main-frame ``GET`` to a
    sign-in host is a step the provider may answer (:mod:`sign_in_hop`), else
    ``()``. A step a sign-in host's own redirect named may return to any host
    :func:`callback_hosts` names; one the site sent the tab to itself (its own
    redirect, or its page's script), only to that site. Never the agent's own
    ``navigate`` to a sign-in host, nor while the person holds the tab."""
    g = _guard_module()
    request = event.get("request") or {}
    url = str(request.get("url") or "")
    if (
        not guard.active
        or not sign_in_hop.offered(guard.provider)
        or event.get("responseStatusCode") is not None
        or str(request.get("method") or "GET").upper() != "GET"
        or guard._held(target_id)
        or host_of(url) in guard._requested.get(target_id, ())
    ):
        return ()
    if guard._hopped.get(target_id) == digest(url):
        return ()  # the callback a step was answered with: never asked again
    site = guard._bounce_host(target_id, event)
    if not site:
        return ()
    now = time.monotonic()
    recent = [t for t in guard._hop_times.get(target_id, []) if now - t < g.RETRY_WINDOW_S]
    guard._hop_times[target_id] = recent
    if len(recent) >= HOPS_MAX:
        # A chain that keeps coming back: the browser's own from here.
        _rate_capped(guard, target_id, host_of(url), sign_in_hop.VIA_HOP, now)
        return ()
    recent.append(now)
    return guard._callback_hosts(target_id) if site in guard.hosts else (site,)


async def hop_or_go_on(
    guard: SignInGuard,
    target_id: str,
    session_id: str,
    request_id: str,
    event: Mapping[str, Any],
    sign_in_url: str,
    answered: list[bool],
) -> None:
    """A bounce the signer did not sign: a step the provider may answer
    (:func:`hop_hosts`), else on to the sign-in host as the browser's own."""
    hosts = guard._hop_hosts(target_id, event)
    if hosts:
        await guard._hop(target_id, session_id, request_id, sign_in_url, hosts, answered)
    else:
        await guard._go_on(session_id, request_id, answered)


async def hop(
    guard: SignInGuard,
    target_id: str,
    session_id: str,
    request_id: str,
    hop_url: str,
    hosts: tuple[str, ...],
    answered: list[bool],
) -> None:
    """Have the provider answer one step at the sign-in service; send the tab to
    its callback on one of *hosts*, or let the step go on as the browser's own
    when it cannot."""
    g = _guard_module()
    try:
        to = None
        generation = guard.generation
        if await guard._may_act(target_id):
            to = await sign_in_hop.ask(guard.provider, hop_url, hosts)
            # The switch, the ceiling, the caller's URL gate and a takeover win
            # over its answer.
            if to is not None and not (
                await guard._may_act(target_id)
                and guard.active
                and generation == guard.generation
                and not guard._held(target_id)
                and guard._gate_allows(target_id, to)
            ):
                to = None
    except asyncio.CancelledError:
        await guard._continue(session_id, request_id)
        answered.append(True)
        raise
    except Exception:  # noqa: BLE001 - the browser signs in by itself
        logger.debug("browser sign-in: the sign-in step was not answered", exc_info=True)
        to = None
    if to is None:
        await guard._go_on(session_id, request_id, answered)
        return
    # The callback request is the redirect's, as a server redirect would make it:
    # a hop from a sign-in host, which goes on.
    kept = hop_url if len(hop_url) <= g.LANDING_MAX_CHARS else ""
    sent = digest(_as_sent(to))
    guard._redirected[target_id] = (sent, kept, "GET")
    guard._hopped[target_id] = sent
    await guard._answer(
        session_id,
        "Fetch.fulfillRequest",
        {
            "requestId": request_id,
            "responseCode": 302,
            "responseHeaders": [
                {"name": "Location", "value": to},
                {"name": "Cache-Control", "value": "no-store"},
            ],
        },
    )
    answered.append(True)
    outcome = {
        "outcome": g.OUTCOME_SIGNED_IN,
        "provider": credentials.provider_name(guard.provider),
        "host": host_of(hop_url) or "-",
        "reason": None,
        "via": sign_in_hop.VIA_HOP,
    }
    g._audit(outcome)
    guard._record(target_id, outcome)


def fetch_origin(guard: SignInGuard, target_id: str, event: Mapping[str, Any]) -> str:
    """The page's origin when this ``fetch`` or XHR ``GET`` to a sign-in host is
    one the provider may answer (:data:`sign_in_hop.FETCH_METHOD`), else ``""``:
    sent by the page the tab shows (its ``Origin`` header names that page), asking
    for a result issued to that page's own host (:func:`sign_in_hop.issued_to`),
    while the person does not hold the tab, at most :data:`FETCHES_MAX` asked on one
    page load a window."""
    g = _guard_module()
    request = event.get("request") or {}
    shown = guard._shown_host.get(target_id, "")
    origin = f"https://{shown}" if shown else ""
    if (
        not origin
        or not guard.active
        or not sign_in_hop.fetch_offered(guard.provider)
        or str(request.get("method") or "GET").upper() != "GET"
        or g._request_header(request, "origin") != origin
        or not sign_in_hop.issued_to(str(request.get("url") or ""), origin)
        or guard._held(target_id)
        or not guard._gate_allows(target_id, origin + "/")
    ):
        return ""
    now = time.monotonic()
    recent = [t for t in guard._fetch_times.get(target_id, []) if now - t < g.RETRY_WINDOW_S]
    guard._fetch_times[target_id] = recent
    window = [t for t in guard._fetch_window.get(target_id, []) if now - t < g.RETRY_WINDOW_S]
    guard._fetch_window[target_id] = window
    if len(recent) >= FETCHES_MAX or len(window) >= FETCHES_WINDOW_MAX:
        _rate_capped(guard, target_id, shown, sign_in_hop.VIA_FETCH, now)
        return ""
    recent.append(now)
    window.append(now)
    return origin


async def answer_page(
    guard: SignInGuard,
    target_id: str,
    session_id: str,
    request_id: str,
    url: str,
    origin: str,
    answered: list[bool],
) -> None:
    """Have the provider answer the page's own request to a sign-in host; answer
    it ``200`` with that body, readable by *origin* only, or leave it unanswered."""
    g = _guard_module()
    body = None
    try:
        generation = guard.generation
        if await guard._may_act(target_id):
            body = await sign_in_hop.ask_fetch(guard.provider, url, origin)
            if body is not None and not (
                await guard._may_act(target_id)
                and guard.active
                and generation == guard.generation
                and not guard._held(target_id)
                and guard._shown_host.get(target_id) == host_of(origin)
                and guard._gate_allows(target_id, origin + "/")
            ):
                body = None
    except Exception:  # noqa: BLE001 - the request goes on as the browser's own
        logger.debug("browser sign-in: the page's request was not answered", exc_info=True)
        body = None
    if body is None:
        return
    await guard._answer(
        session_id,
        "Fetch.fulfillRequest",
        {
            "requestId": request_id,
            "responseCode": 200,
            "responseHeaders": [
                {"name": "Content-Type", "value": "text/plain; charset=utf-8"},
                {"name": "Access-Control-Allow-Origin", "value": origin},
                {"name": "Access-Control-Allow-Credentials", "value": "true"},
                {"name": "Vary", "value": "Origin"},
                {"name": "Cache-Control", "value": "no-store"},
            ],
            "body": base64.b64encode(body.encode("ascii")).decode("ascii"),
        },
    )
    answered.append(True)
    outcome = {
        "outcome": g.OUTCOME_SIGNED_IN,
        "provider": credentials.provider_name(guard.provider),
        "host": host_of(origin) or "-",
        "reason": None,
        "via": sign_in_hop.VIA_FETCH,
    }
    g._audit(outcome)
    guard._record(target_id, outcome)


def callback_hosts(guard: SignInGuard, target_id: str) -> tuple[str, ...]:
    """Where a sign-in step's callback may send *target_id*: a sign-in host, a host
    whose own redirect this tab's current chain came through, the page it showed
    before, or a host its op asked for. Never any other site."""
    hosts = {*guard.hosts, *guard._chain.get(target_id, ()), *guard._requested.get(target_id, ())}
    hosts.add(guard._shown_host.get(target_id, ""))
    hosts.discard("")
    return tuple(sorted(hosts))


__all__ = [
    "FETCHES_MAX",
    "FETCHES_WINDOW_MAX",
    "HOPS_MAX",
    "answer_page",
    "callback_hosts",
    "fetch_origin",
    "hop",
    "hop_hosts",
    "hop_or_go_on",
]
