"""Sign a site in for one origin when Kiro's Chromium is sent to an edition's sign-in host.

Some sites send the browser to a company sign-in service (the "sign-in host") that
the agent cannot use itself. An edition that can sign a site in out of band has two
OPTIONAL provider methods (:class:`~kiro_crew.platform.interfaces.BrowserCredentialProvider`,
read with ``getattr``): ``sign_in_hosts()``, the hosts of that service, and ``sign_in_for_origin(target, origin, sign_in_url, *, site_cookies)``, which
answers the cookies the SITE sets for that one origin once signed in. The public
Default has neither, so nothing here runs there.

**When.** :func:`declared_hosts` is non-empty only for a provider with both methods
and a valid host; the supervisor turns the guard on after each credential apply on
Kiro's own Chromium with ``browser.credentials.enabled`` on, and off otherwise.

**Where.** ``Fetch.enable`` on the relay's own session of every agent tab (the one
the relay adopts for focus emulation, ``CdpRelay._adopt_once``), for the tab's life:
a site's token can run out at any time and the page then sends itself to sign in.
Two kinds of pattern (:func:`patterns`): every ``Document`` response, to catch a 3xx
whose ``Location`` is a sign-in host; and every request to a sign-in host, of any
resource type. Only a main-frame bounce the background signer takes is failed (a
form the page posts to a sign-in host is none: the signer could not send its body); every
other request to a sign-in host goes on, so the browser may sign in there with its own
session (an edition's ``cookies()`` may seed it, and nothing sweeps it). Only a tab's
main frame is signed; a frame goes on unsigned. A main-frame ``fetch`` or XHR to a
sign-in host goes on, and may sign its named origin (below).

**The browser's own session, and a clear failure.** When the signer cannot sign a
tab's site (:data:`NATIVE_REASONS`), the page is opened once more and that site's
bounces on that tab go on to the sign-in host for :data:`RENEW_WINDOW_S`; whatever the
sign-in host then answers is shown as it is. When this machine's own session is not
usable (:data:`HOST_SESSION_REASONS`), the tab shows :func:`failure_page` naming the
site and what to do, once per tab per window, and the agent gets the same note.

**Which origin.** The origin of the URL whose response redirected (or, for a
script that went to the sign-in host itself, the page the tab is on), never the
sign-in URL. It must be ``https`` and not a sign-in host; no domain list narrows it
(``domains()`` and ``browser.credentials.domains`` only scope the bulk cookie pull). It is either the host the agent's own ``navigate`` asked for
(:meth:`SignInGuard.begin`), a host that an HTTP redirect of that navigation's own
requests led to from a host it may sign (:meth:`SignInGuard._follow_chain`), or a
host already signed in this browser context (a renewal). Any other host is one the
tab's page moved to by itself (a script, a meta refresh, a link): with the
provider's ``page_request_origin`` (below) it is signed for itself,
``via=page_move``; without it, it is ``origin_not_requested``. With that method, a
sign-in URL the page built (a script that went to the sign-in host itself) reaches
the provider with ``target.reason == "page_request"``: the provider runs it only as
that origin's own sign-in (its redirect names that origin), and otherwise starts its
own sign-in at the origin. A URL a host's own HTTP 3xx answer named is plain only
for a host in both domain lists; a host off them wrote that URL itself, so it is
marked page-built too, and a provider without the method signs no such host.

**A landing.** An ``ok`` answer may name ``landing``, the ``https`` URL a sign-in
whose result is a one-time value in the URL (not a cookie) ends on. The tab opens it
instead of its page at the re-open, only when its host is the origin's or one the
tab's op asked for or the page the tab showed before it moved, not a sign-in host,
and the caller's URL gate passes. Otherwise a sign that also wrote cookies re-opens
the page as any sign does, and one that wrote none is ``nav_failed``. Only the tab
whose bounce started a shared sign opens it. It is never audited or logged; the page it opens shows its one-time value to
the agent as any page's URL is shown (an owner decision: the value is the page's
own, already in the tab's address bar and history, and redeemed at load).

**A page's own request.** A main-frame ``fetch`` or XHR to a sign-in host goes on,
and signs nothing unless the provider has the OPTIONAL third method
``page_request_origin(sign_in_url) -> str | None``, which reads the origin that URL
signs in (the API host a console calls). That origin is then signed for itself when
it passes every check above plus the caller's URL gate, whichever page names it
(:meth:`SignInGuard._sign_page_request`). The provider gets no sign-in URL for it
(``""``, ``target.reason == "page_request"``): the page built that URL, so the
provider starts its own sign-in at the origin.

**Which cookies.** Each one the provider returns must name ``origin``'s host
exactly (or no domain): it is written host-only (``url=origin``), ``secure``, as a
session cookie, into that tab's browser context, then read back by name. A cookie
for any other host is dropped (``cross_host`` when none is left), so a sign-in for
one site never reaches another.

**Values never leave the sign-in block.** The op's ``sign_in`` block and the SEL row
get the host, the outcome and a fixed reason code; never a URL, a cookie name or a
value. A landing the tab opens is a page like any other: its URL, one-time value
included, is the tab's committed URL the agent sees (an owner decision).
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from kiro_crew.browser_harness import credentials
from kiro_crew.browser_harness.budgets import SIGN_IN_PROVIDER_S
from kiro_crew.browser_harness.sign_in_urls import (
    _as_sent,
    _header,
    _join,
    _set_cookie_pairs,
    _sign_in_kind,
    classify,
    digest,
    host_of,
    origin_of,
    patterns,
)
from kiro_crew.config.sections_browser import CREDENTIAL_DOMAIN_PATTERN
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

logger = logging.getLogger(__name__)

#: The two optional provider methods, read with ``getattr``.
HOSTS_METHOD = "sign_in_hosts"
SIGN_METHOD = "sign_in_for_origin"
#: The optional third: which origin a page's own request to a sign-in host signs in.
PAGE_REQUEST_METHOD = "page_request_origin"
#: ``target.reason`` of a sign a page's own request started.
REASON_PAGE_REQUEST = "page_request"
#: The ``via`` of a sign for a host the tab's page moved to by itself.
VIA_PAGE_MOVE = "page_move"
#: The resource types of a page's own request (``fetch``, ``XMLHttpRequest``).
_PAGE_REQUEST_TYPES = frozenset({"Fetch", "XHR"})

OUTCOME_SIGNED_IN = "signed_in"
OUTCOME_NOT_SIGNED = "not_signed"
OUTCOME_HELD = "held"

#: The codes a provider may answer; anything else reads as ``other``.
PROVIDER_REASONS = frozenset(
    {
        "not_signed_in",
        "device_check_failed",
        "signer_missing",
        "signer_timeout",
        "refused",
        "other",
    }
)

#: What the agent is told per reason. Generic: an edition names its own service
#: in the provider's ``message``.
REASON_TEXT = {
    "not_signed_in": "ask the person to sign in again on this machine",
    "device_check_failed": "signing in again will not help; the person must fix the device check",
    "signer_missing": "this machine cannot sign in to this site by itself",
    "signer_timeout": "the sign-in timed out; try again later",
    "refused": "this site cannot be signed in to automatically",
    "other": "could not sign in automatically",
    "origin_not_requested": "the page was sent to sign in for a site the agent did not open",
    "provider_timeout": "the sign-in timed out; try again later",
    "provider_failed": "could not sign in automatically",
    "provider_bad_shape": "could not sign in automatically",
    "cross_host": "the sign-in answered for another site, so nothing was set",
    "readback_missing": "the browser did not keep the sign-in",
    "still_redirected": "the site asked to sign in again right after signing in",
    "nav_failed": "signed in, but the page was not opened again; open it yourself",
    "moved_on": "signed in; the page was left where the last action took it",
    "resubmit": "signed in; the form was not sent, so send it again",
    "reopen_cap": (
        "signed in after the most re-opens one navigate makes, "
        "so the page was not opened again; open it yourself"
    ),
}
#: The reason of a new host that signed only after ``sign_in.REOPENS_MAX`` re-opens.
REOPEN_CAP = "reopen_cap"
#: Refusals no retry can cure: this machine's own sign-in session is not usable.
#: The tab is sent to :func:`failure_page`.
HOST_SESSION_REASONS = frozenset({"not_signed_in", "device_check_failed", "signer_missing"})
#: Refusals after which the page is opened once more and its next bounce goes on to
#: the sign-in host, for the browser to sign in with its own session.
NATIVE_REASONS = frozenset(
    {
        "refused",
        "other",
        "signer_timeout",
        "provider_timeout",
        "provider_failed",
        "provider_bad_shape",
        "cross_host",
        "readback_missing",
        "still_redirected",
    }
)


def failure_page(host: str, note: str) -> str:
    """The static page naming *host* and *note*, written into an empty tab in place
    of the browser's own error page when a site cannot be signed in. No script."""
    return (
        "<!doctype html><meta charset=utf-8><title>Sign-in did not finish</title>"
        f"<h1>Could not sign in to {html.escape(host)}</h1><p>{html.escape(note)}</p>"
    )


def _final_document(event: Mapping[str, Any]) -> bool:
    """A document answer that is not a redirect: the page the tab now shows."""
    status = event.get("responseStatusCode")
    return (
        event.get("resourceType") == "Document"
        and isinstance(status, int)
        and not 300 <= status < 400
    )


def _posted_to_sign_in_host(event: Mapping[str, Any]) -> bool:
    """The browser's own non-``GET`` request (a form the page posts), not a redirect
    answer: paused before it is sent, so its body has not reached the host yet."""
    if event.get("responseStatusCode") is not None:
        return False
    return str((event.get("request") or {}).get("method") or "GET").upper() != "GET"


def _note_of(outcome: Mapping[str, Any]) -> str:
    """The note the agent is told for *outcome* (``told``'s own choice)."""
    message = outcome.get("message")
    if isinstance(message, str) and message:
        return message
    return REASON_TEXT.get(str(outcome.get("reason")), REASON_TEXT["other"])


#: The ``origin_not_requested`` note for the one case opening the site cures: the host
#: was neither asked for nor signed in this context.
_OPEN_IT_NOTE = (
    "the page was sent to sign in for a site the agent did not open; "
    "open that site yourself, then this page again"
)

#: A host signed in a context this recently that bounces again is not re-signed,
#: unless the bounce is to a sign-in that host has not had in the window: a site
#: whose own sign-in sits behind a sign-in proxy on the same host signs twice.
RENEW_WINDOW_S = 30.0
#: The most distinct sign-ins one host gets in a context within the window.
SIGN_INS_PER_WINDOW = 2
#: The statuses a browser follows as a redirect: with a ``Location`` header, CDP's
#: ``Fetch.requestPaused`` marks a redirect response by one of these.
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
#: Outcomes kept per tab until an op reads them.
_OUTCOME_CAP = 8
_MESSAGE_CAP = 200
#: The longest landing URL a provider may name: the ``navigate`` op's own URL cap
#: (``ops._URL_MAX``). A longer one is refused whole, never cut (its one-time value
#: would be lost).
LANDING_MAX_CHARS = 4096
_HOST = re.compile(CREDENTIAL_DOMAIN_PATTERN)


def declared_hosts(provider: Any) -> tuple[str, ...]:
    """The provider's sign-in hosts, exact and lowercase; ``()`` without both methods."""
    hosts_of, sign = getattr(provider, HOSTS_METHOD, None), getattr(provider, SIGN_METHOD, None)
    if not callable(hosts_of) or not callable(sign):
        return ()
    try:
        raw = hosts_of()
    except Exception:  # noqa: BLE001 - a broken declaration is no declaration
        logger.warning("browser sign-in: provider %s() raised; none used", HOSTS_METHOD)
        return ()
    if isinstance(raw, str) or not isinstance(raw, (list, tuple, set, frozenset)):
        return ()
    out = set()
    for host in raw:
        if isinstance(host, str):
            host = host.strip().lower()
            if _HOST.fullmatch(host) and not host.replace(".", "").isdigit():
                out.add(host)
    return tuple(sorted(out))


def fence(raw: Any, origin: str) -> list[dict[str, Any]]:
    """The provider's cookies that name *origin*'s host exactly, as host-only CookieParams."""
    host = host_of(origin)
    if not host or not isinstance(raw, (list, tuple)):
        return []
    now = time.time()
    out = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        domain = item.get("domain")
        if domain is not None and (not isinstance(domain, str) or domain.strip().lower() != host):
            continue
        cookie = credentials.normalize_cookie({**item, "domain": host, "secure": True}, now)
        if cookie is None:
            continue
        cookie.pop("domain")
        out.append({**cookie, "url": origin})
    return out


async def _never_denied(_keys: list[str]) -> bool:
    return False


#: A session whose ``Fetch.enable`` was sent but not answered: it may intercept.
_UNKNOWN: tuple[str, ...] = ("",)


@dataclass
class SignInGuard:
    """The interception for one browser connection. Holds no cookie value.

    *relay* is the :class:`~kiro_crew.browser_harness.relay.CdpRelay`; *provider*
    the edition's; *hosts* :func:`declared_hosts`; *allowed* the effective
    ``browser.credentials.domains`` and *declared* the provider's ``domains()``.
    """

    relay: Any
    provider: Any
    hosts: tuple[str, ...]
    allowed: tuple[str, ...]
    declared: tuple[str, ...]
    headless: bool = False
    #: Whether the person holds *target* (takeover); the supervisor wires the live hub.
    held: Callable[[str], bool] = lambda _target: False
    #: ``browser.credentials`` as it is NOW (the supervisor's reader), asked before the
    #: provider and again before a write, so a switch turned off or a domain removed
    #: since the last apply stops a sign.
    settings_of: Callable[[Any], credentials.CredentialSettings] | None = None
    #: Whether the ceiling denies browsing for any of these session keys.
    browse_denied: Callable[[list[str]], Awaitable[bool]] = field(default=_never_denied)
    #: Off while ``reconcile`` has unhooked it; a sign in flight then writes nothing.
    active: bool = True
    #: Bumped by every ``reconcile``: a sign that began under older settings is dropped.
    generation: int = 0
    #: The sign-in hosts each session's ``Fetch`` holds now, by session id (``None`` is
    #: the browser target): what has really been sent, never what is wanted. A session
    #: not here holds none.
    _fetch: dict[str | None, tuple[str, ...]] = field(default_factory=dict)
    #: Serializes every ``Fetch.enable`` / ``Fetch.disable`` this guard sends.
    _fetch_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    #: The hosts interception should hold; ``()`` is off.
    _want: tuple[str, ...] = ()
    #: Whether the last :func:`converge` landed all of :attr:`_want`. Until it does,
    #: the supervisor runs it again (``refresh_credentials_if_source_changed``).
    settled: bool = False
    #: The cookies a sign set, per context; deleted before the browser stops.
    placed: credentials.PlacedCookies = field(default_factory=credentials.PlacedCookies)
    #: Tab -> the hosts the agent asked for in the op running on it.
    _requested: dict[str, set[str]] = field(default_factory=dict)
    #: Tabs an agent ``navigate`` runs on: that op opens the page again, not the guard.
    _navigating: set[str] = field(default_factory=set)
    #: Tab -> the URL its running ``navigate`` asked for, as sent (:func:`_as_sent`):
    #: where its redirect chain starts, and starts again for the op's re-open.
    _navigate_url: dict[str, str] = field(default_factory=dict)
    #: Tab -> the one URL, as sent, whose answer is the next of that navigation's
    #: redirect chain (``_follow_chain``); none once the chain has ended.
    _chain_next: dict[str, str] = field(default_factory=dict)
    #: The host a ``tabs new`` asked for, and its caller; the next adopted tab gets them.
    _expect_new: str = ""
    _expect_caller: str = ""
    _expect_gate: Callable[[str], bool] | None = None
    _expect_url: str = ""
    #: Tab -> the runtime session key of the last op's caller on it (governance's key).
    _callers: dict[str, str] = field(default_factory=dict)
    #: Tab -> the URL gate of the last op's caller on it (``OpContext.url_allowed``): a
    #: renewal signs and re-opens only a page that caller may open.
    _gates: dict[str, Callable[[str], bool]] = field(default_factory=dict)
    #: Tab -> origins of URLs its caller's gate passed (the op's request, the tab's page):
    #: a same-origin sign-in hop (``/login``) is that origin's, whatever its path.
    _gated: dict[str, set[str]] = field(default_factory=dict)
    #: Tab -> how many ops have started on it: a renewal re-opens only if none did since.
    _ops: dict[str, int] = field(default_factory=dict)
    _new_tabs: list[str] = field(default_factory=list)
    _signed: dict[tuple[str, str], float] = field(default_factory=dict)
    #: The sign-ins (:func:`_sign_in_kind`) each (context, host) was signed for since
    #: its window opened: a second, different one in the window is not a loop.
    _signed_kinds: dict[tuple[str, str], set[str]] = field(default_factory=dict)
    #: When a page's own request last asked the provider for each (context, host),
    #: signed or not: a page that retries every few seconds asks at most once a window.
    _page_asked: dict[tuple[str, str], float] = field(default_factory=dict)
    _inflight: dict[tuple[str, str], asyncio.Task[dict[str, Any]]] = field(default_factory=dict)
    #: Tabs whose page the guard is re-opening: their landing is judged by the gate.
    _reopening: set[str] = field(default_factory=set)
    #: A page request's sign per (context, host): its own, so a navigate's sign never
    #: joins it and one tab's cut never cancels another's. In ``_pending`` too.
    _page_inflight: dict[tuple[str, str], asyncio.Task[dict[str, Any]]] = field(
        default_factory=dict
    )
    #: Tabs waiting on each sign in ``_inflight``.
    _waiters: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    _pending: dict[str, set[asyncio.Task[None]]] = field(default_factory=dict)
    #: Tab -> how many signs have started on it, and the event a waiter for the next
    #: one holds (:meth:`next_sign`).
    _signs_started: dict[str, int] = field(default_factory=dict)
    _sign_started: dict[str, asyncio.Event] = field(default_factory=dict)
    _outcomes: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    #: (tab, site host) -> when the background signer last could not sign that site
    #: there: until the window ends, its bounces go on with the browser's own session.
    _native: dict[tuple[str, str], float] = field(default_factory=dict)
    #: Tab -> when its failure page was last opened: one per window, never a loop.
    _failure_shown: dict[str, float] = field(default_factory=dict)
    #: Tab -> the host of the last main-frame document that answered without a redirect.
    _shown_host: dict[str, str] = field(default_factory=dict)
    #: Tab -> the URL its last main-frame redirect named (as the browser sends it)
    #: and the host that answered with it (:meth:`_bounce_host`).
    _redirected: dict[str, tuple[str, str]] = field(default_factory=dict)

    # ── the relay's hooks ──

    async def on_adopted(self, target_id: str, session_id: str) -> None:
        """Turn interception on for one agent tab's resident session."""
        # A popup a page opened is its opener's chat's until an op runs on it.
        opener = self.relay.opener_of(target_id)
        if opener in self._callers:
            self.note_caller(target_id, self._callers[opener], self._gates.get(opener))
            # Only origins the opener's own gate passed: a popup's same-origin login hop.
            self._gated.setdefault(target_id, set()).update(self._gated.get(opener, ()))
        # A ``tabs new`` tab has no opener; a popup never takes that op's host or chat.
        if self._expect_new and not opener:
            self._requested[target_id] = {self._expect_new}
            self._new_tabs.append(target_id)
            self.note_caller(target_id, self._expect_caller, self._expect_gate)
            self._pass_gate(target_id, self._expect_url)
            self._expect_new = ""
        # Nothing while the guard is being turned off; else the hosts it holds.
        await self._set_fetch(session_id, self.hosts if self.active or self._want else ())

    async def _set_fetch(self, session_id: str | None, hosts: tuple[str, ...]) -> None:
        """Make *session_id* hold *hosts* (``()``: none), unless it already does.

        One transition at a time for the whole guard (an adoption's enable and a
        reconcile's disable never interleave). Before an enable is sent the session
        is marked unknown, so an enable that is cut or still unanswered is never
        read as "holds nothing": the next run disables or re-enables it."""
        async with self._fetch_lock:
            if self._fetch.get(session_id, ()) == hosts:
                return
            if hosts:
                wanted = patterns(hosts) if session_id is not None else patterns(hosts)[1:]
                self._fetch[session_id] = _UNKNOWN
                await self.relay.send("Fetch.enable", {"patterns": wanted}, session_id)
                self._fetch[session_id] = hosts
            else:
                await self.relay.send("Fetch.disable", {}, session_id)
                self._fetch.pop(session_id, None)

    async def on_browser_paused(self, msg: dict[str, Any]) -> None:
        """A request the browser-wide pattern paused: a target with no guarded session
        yet (a popup before the relay adopts it, a worker, a cross-process frame). Only
        sign-in-host patterns reach here; each goes on as it is, none is signed."""
        event = msg.get("params") or {}
        request_id = event.get("requestId")
        if not isinstance(request_id, str):
            return
        method, params = "Fetch.continueRequest", {"requestId": request_id}
        try:
            await self.relay.send(method, params)
        except Exception:  # noqa: BLE001 - a request whose target closed needs no answer
            logger.debug("browser sign-in: browser-wide %s not answered", method, exc_info=True)

    async def on_event(self, target_id: str, session_id: str, msg: dict[str, Any]) -> None:
        if msg.get("method") != "Fetch.requestPaused":
            return
        event = msg.get("params") or {}
        request_id = event.get("requestId")
        if not isinstance(request_id, str):
            return
        action, sign_in_url = classify(event, self.hosts)
        await self._follow_chain(target_id, event)
        if action == "continue" and self._off_gate_landing(target_id, event):
            # A page the guard re-opened went on to one its caller may not open.
            await self._answer(
                session_id,
                "Fetch.failRequest",
                {"requestId": request_id, "errorReason": "BlockedByClient"},
            )
            return
        main = event.get("frameId") == target_id
        if main and _final_document(event):
            self._shown_host[target_id] = host_of((event.get("request") or {}).get("url"))
            self._redirected.pop(target_id, None)
        elif main and event.get("resourceType") == "Document":
            self._note_redirect(target_id, event)
        if action == "continue":
            await self._answer(session_id, "Fetch.continueRequest", {"requestId": request_id})
            return
        task = None
        # Every request to a sign-in host goes on (the browser may carry its own
        # session there), except a main-frame bounce the background signer takes.
        goes_on = True
        if (
            action == "block"
            and main
            and event.get("resourceType") in _PAGE_REQUEST_TYPES
            and callable(getattr(self.provider, PAGE_REQUEST_METHOD, None))
        ):
            # Taken now, before any await: a sign during the agent's navigate re-runs it.
            during = target_id in self._navigating
            task = asyncio.ensure_future(self._sign_page_request(target_id, sign_in_url, during))
        elif (
            action == "sign"
            and main
            and not self._native_now(target_id, self._bounce_host(target_id, event))
            # The agent's own navigate to the sign-in host itself goes on.
            and host_of(sign_in_url) not in self._requested.get(target_id, ())
            # So does a bounce from a sign-in host's own page: no signer signs one.
            and not self._from_sign_in_host(target_id, event)
            # So does a form the page posts to the sign-in host itself: the signer
            # gets only its URL, so it could never send what the form carries.
            and not _posted_to_sign_in_host(event)
        ):
            # Taken now, before any await: an op that starts meanwhile is a move. A
            # bounce while the guard re-opens the page is that re-open's answer.
            answers_reopen = target_id in self._reopening
            self._reopening.discard(target_id)
            bounce = (self._ops.get(target_id, 0), target_id in self._navigating, answers_reopen)
            task = asyncio.ensure_future(
                self._sign(target_id, session_id, event, sign_in_url, bounce)
            )
            goes_on = False
        if task is not None:
            # Registered before the request is answered, so an op's ``settle`` that
            # runs as soon as its navigation fails still sees this sign, and its
            # ``end`` cuts it.
            pending = self._pending.setdefault(target_id, set())
            pending.add(task)
            task.add_done_callback(pending.discard)
            self._signs_started[target_id] = self._signs_started.get(target_id, 0) + 1
            started = self._sign_started.pop(target_id, None)
            if started is not None:
                started.set()
        if goes_on:
            await self._answer(session_id, "Fetch.continueRequest", {"requestId": request_id})
        else:
            reason = "Aborted" if event.get("responseStatusCode") is not None else "BlockedByClient"
            await self._answer(
                session_id, "Fetch.failRequest", {"requestId": request_id, "errorReason": reason}
            )
        if task is not None:
            await task

    def _native_now(self, target_id: str, host: str) -> bool:
        """Whether *host*'s bounces on *target_id* go on to the sign-in host as they
        are: the background signer could not sign that site there within
        :data:`RENEW_WINDOW_S`, so the browser signs in with its own session (an
        edition's ``cookies()``) and shows whatever that answers."""
        at = self._native.get((target_id, host))
        return at is not None and time.monotonic() - at < RENEW_WINDOW_S

    def _bounce_host(self, target_id: str, event: Mapping[str, Any]) -> str:
        """The host of the page a bounce leaves: the host that answered with the
        redirect, or for a script move the tab's last page."""
        url = str((event.get("request") or {}).get("url") or "")
        if event.get("responseStatusCode") is not None:
            return host_of(url)
        # The request a redirect the guard let go on leads to leaves the host that
        # answered with it, not the tab's last page: a chain of redirects shows none.
        followed = self._redirected.get(target_id)
        if followed is not None and followed[0] == digest(url):
            return followed[1]
        return self._shown_host.get(target_id, "")

    def _note_redirect(self, target_id: str, event: Mapping[str, Any]) -> None:
        """Remember the URL a main-frame redirect answer names, as the browser sends
        it (as a :func:`digest`, so its size is bounded), and the host that answered;
        any other answer forgets it."""
        status = event.get("responseStatusCode")
        location = _header(event, "location") if isinstance(status, int) else ""
        url = str((event.get("request") or {}).get("url") or "")
        to = _join(url, location) if location and status in _REDIRECT_STATUSES else ""
        if to:
            self._redirected[target_id] = (digest(_as_sent(to)), host_of(url))
        elif status is not None:
            self._redirected.pop(target_id, None)

    def _from_sign_in_host(self, target_id: str, event: Mapping[str, Any]) -> bool:
        """Whether the page this bounce leaves is a sign-in host's own."""
        return self._bounce_host(target_id, event) in self.hosts

    async def _failure_page(
        self, target_id: str, session_id: str, outcome: Mapping[str, Any], ops_at: int
    ) -> None:
        """Open the static failure page for *outcome* in the tab, unless the person
        holds it or an op has moved the tab on since *ops_at* (read again after each
        await, so a newer op's page is never replaced)."""

        def moved() -> bool:
            return not self.active or self._held(target_id) or self._ops.get(target_id, 0) != ops_at

        if moved():
            return
        shown = self._failure_shown.get(target_id)
        if shown is not None and time.monotonic() - shown < RENEW_WINDOW_S:
            return  # one page per tab per window: never a loop
        self._failure_shown[target_id] = time.monotonic()
        # An empty page the guard writes itself: no site is opened, so no URL gate
        # judges it, and nothing but this fixed, escaped text is in it.
        html_text = failure_page(str(outcome.get("host") or "-"), _note_of(outcome))
        await self._answer(session_id, "Page.navigate", {"url": "about:blank"})
        if moved():
            return
        await self._answer(
            session_id, "Page.setDocumentContent", {"frameId": target_id, "html": html_text}
        )

    async def _answer(self, session_id: str, method: str, params: dict[str, Any]) -> None:
        try:
            await self.relay.send(method, params, session_id)
        except Exception:  # noqa: BLE001 - a request whose tab closed needs no answer
            logger.debug("browser sign-in: %s not answered", method, exc_info=True)

    async def _follow_chain(self, target_id: str, event: Mapping[str, Any]) -> None:
        """While the agent's own ``navigate`` runs, a main-frame HTTP redirect in that
        navigation's own chain, answered by a host the op may sign (the one it asked
        for, or one an earlier redirect in it added), adds the host it leads to, when
        both hosts are ``https`` and each passes :meth:`_allowed_now`: never a sign-in
        host, the switch, the ceiling.

        The chain is one request at a time: its first answer is the one to the URL the
        op asked for, and each next one is the answer to the exact URL the last
        redirect named, a ``GET`` compared as the browser sent it. Any other answer
        (another URL, a ``POST``, an earlier page's own navigation) is not this
        navigation's and adds nothing. The first answer of the chain that does not
        extend it ends it for the rest of the op: a page that loads (and may then move
        itself, even to the same URL), or a redirect from or to a host it may not sign.
        Only the op's own re-open of its URL (:meth:`restart_chain`) starts it again.
        The bounce to a sign-in host leaves it as it is: the signer's answer is failed
        and goes nowhere, and one that goes on comes back only through that host. A frame adds nothing. An added host is signed only
        for itself, through every check a sign makes."""
        requested = self._requested.get(target_id)
        expected = self._chain_next.get(target_id)
        if requested is None or not expected:
            return
        if event.get("frameId") != target_id or event.get("resourceType") != "Document":
            return
        status = event.get("responseStatusCode")
        if status is None or classify(event, self.hosts)[0] == "sign":
            return  # a request, or the bounce to sign-in: neither moves the navigation
        request = event.get("request") or {}
        url = str(request.get("url") or "")
        if url != expected or str(request.get("method") or "GET").upper() != "GET":
            return  # another navigation's answer, compared as the browser sent it
        location = _header(event, "location")
        to = _join(url, location) if location else ""
        linked = (
            isinstance(status, int)
            and status in _REDIRECT_STATUSES
            and host_of(url) in requested
            and bool(origin_of(url) and origin_of(to))
            and await self._allowed_now(target_id, host_of(url))
            and await self._allowed_now(target_id, host_of(to))
        )
        current = self._requested.get(target_id) is requested
        if not current or self._chain_next.get(target_id) != expected:
            return  # the op, or the chain, that saw this answer has moved on
        if linked:
            requested.add(host_of(to))
            self._chain_next[target_id] = _as_sent(to)
        else:
            self._chain_next.pop(target_id, None)

    # ── what an op sees ──

    def begin(self, target_id: str, requested_url: str) -> None:
        """An agent ``navigate`` to *requested_url* starts on *target_id*."""
        self._requested[target_id] = {host_of(requested_url)}
        self._navigating.add(target_id)
        self._navigate_url[target_id] = _as_sent(requested_url)
        self._chain_next.pop(target_id, None)
        self.restart_chain(target_id)
        self._pass_gate(target_id, requested_url)

    def restart_chain(self, target_id: str) -> None:
        """The running ``navigate`` on *target_id* requests its URL (again, for the op's
        re-open): that request's answer is the first of its redirect chain."""
        asked = self._navigate_url.get(target_id)
        if asked and target_id in self._navigating:
            self._chain_next[target_id] = asked

    def _pass_gate(self, target_id: str, url: str) -> None:
        if self._gate_allows(target_id, url):
            self._gated.setdefault(target_id, set()).add(origin_of(url))

    def allow(self, target_id: str, requested_url: str) -> None:
        """*requested_url*'s host may be signed on *target_id*; the guard re-opens it."""
        self._requested.setdefault(target_id, set()).add(host_of(requested_url))
        self._pass_gate(target_id, requested_url)

    def expect_new(
        self,
        requested_url: str,
        caller_key: str = "",
        gate: Callable[[str], bool] | None = None,
    ) -> None:
        """An agent ``tabs new`` to *requested_url* starts; its tab is adopted next."""
        self._expect_new, self._expect_caller = host_of(requested_url), caller_key
        self._expect_gate, self._expect_url = gate, requested_url

    def note_caller(
        self,
        target_id: str,
        caller_key: str,
        gate: Callable[[str], bool] | None = None,
        *,
        moves: bool = True,
    ) -> None:
        """An op by *caller_key* starts on *target_id*: a renewal there is judged against
        it and its URL *gate*, and one already in flight leaves the page an op that
        *moves* it (not a read-only one) takes it to."""
        if moves:
            self._ops[target_id] = self._ops.get(target_id, 0) + 1
            # The op's page supersedes a re-open the guard still waits on: a bounce
            # from here on is the op's, not that re-open's answer.
            self._reopening.discard(target_id)
        if gate is not None:
            self._gates[target_id] = gate
            # Passes are the old gate's: the new one judges again (a revoked site).
            self._gated.pop(target_id, None)
        if caller_key:
            if self._callers.get(target_id, caller_key) != caller_key:
                self._gated.pop(target_id, None)  # another caller's passes are not this one's
            self._callers[target_id] = caller_key

    def take_new(self) -> list[str]:
        """The tabs a ``tabs new`` opened since the last call."""
        self._expect_new = ""
        tabs, self._new_tabs = self._new_tabs, []
        return tabs

    def end(self, target_id: str) -> None:
        """The op on *target_id* ended (or was cut by a takeover): its signs end with it,
        so none re-opens a page the person has moved on from."""
        self._requested.pop(target_id, None)
        self._navigating.discard(target_id)
        self._navigate_url.pop(target_id, None)
        self._chain_next.pop(target_id, None)
        self._signs_started.pop(target_id, None)
        self._sign_started.pop(target_id, None)
        for task in self._pending.pop(target_id, set()):
            task.cancel()

    async def settle(self, target_id: str, timeout: float | None = None) -> None:
        """Wait (bounded, and by *timeout* when shorter) for a sign in flight on
        *target_id*'s tab."""
        tasks = set(self._pending.get(target_id, ()))
        if tasks:
            bound = SIGN_IN_PROVIDER_S + 2
            await asyncio.wait(tasks, timeout=bound if timeout is None else min(bound, timeout))

    def signs_started(self, target_id: str) -> int:
        """How many signs have started on *target_id*'s tab so far."""
        return self._signs_started.get(target_id, 0)

    async def next_sign(self, target_id: str, after: int, timeout: float) -> bool:
        """Wait up to *timeout* for a sign to start on *target_id*'s tab once
        :meth:`signs_started` passed *after*; whether one did."""
        if self.signs_started(target_id) > after:
            return True
        started = self._sign_started.setdefault(target_id, asyncio.Event())
        try:
            await asyncio.wait_for(started.wait(), max(0.0, timeout))
        except asyncio.TimeoutError:
            pass
        return self.signs_started(target_id) > after

    def take(self, target_id: str) -> list[dict[str, Any]]:
        """The outcomes on *target_id* since the last take."""
        return self._outcomes.pop(target_id, [])

    # ── signing ──

    async def _sign(
        self,
        target_id: str,
        session_id: str,
        event: Mapping[str, Any],
        sign_in_url: str,
        bounce: tuple[int, bool, bool],
    ) -> None:
        try:
            info = await self.relay.send("Target.getTargetInfo", {"targetId": target_id})
        except Exception:  # noqa: BLE001 - a tab already gone has nothing to sign
            return
        tab = info.get("targetInfo") or {}
        # The relay's own name for the tab's context: ``""`` is the default one.
        context = self.relay.context_of(target_id)
        response = event.get("responseStatusCode") is not None
        page_url = str((event.get("request") or {}).get("url") if response else tab.get("url"))
        origin = origin_of(page_url)
        key = (context, host_of(origin))
        ops_at_bounce, during, answers_reopen = bounce
        self._pass_gate(target_id, str(tab.get("url")))  # the page the tab shows
        if not (
            self._gate_allows(target_id, page_url)
            or origin_of(page_url) in self._gated.get(target_id, ())
        ):
            # The caller may not open this page (an app's own sites): nothing is signed.
            told = {
                "outcome": OUTCOME_NOT_SIGNED,
                "provider": credentials.provider_name(self.provider),
                "host": host_of(origin) or "-",
                "reason": "origin_not_requested",
            }
            _audit(told)
            self._record(target_id, told)
            return
        shared = self._inflight.get(key)
        # Only the tab whose bounce started the sign opens its landing: a one-time
        # value opened twice is refused by the site the second time.
        starter = shared is None
        if shared is None:
            shared = asyncio.ensure_future(
                self._audited(self._sign_once(target_id, key, origin, sign_in_url, event, page_url))
            )
            self._inflight[key] = shared
        self._waiters.setdefault(key, []).append(target_id)
        try:
            outcome = dict(await asyncio.shield(shared))
        except asyncio.CancelledError:
            if len(self._waiters[key]) == 1:
                # The last tab waiting on it was cut (``end``, a stop): the sign writes
                # nothing after that. Another tab still waiting keeps it going.
                shared.cancel()
            raise
        finally:
            self._waiters[key].remove(target_id)
            if not self._waiters[key]:
                del self._waiters[key]
                if self._inflight.get(key) is shared:
                    del self._inflight[key]
        # The shared sign is no tab's: each tab is held, or not, on its own.
        if outcome["outcome"] == OUTCOME_HELD and not self._held(target_id):
            outcome = {**outcome, "outcome": OUTCOME_NOT_SIGNED, "reason": "other"}
        offered = str(outcome.pop("landing", ""))  # off every copy, opened by one tab
        if not starter:
            offered = ""
        landing = self._landing_for(target_id, origin, offered)
        if landing is None and outcome.get("count"):
            # A landing this tab may not open, from a sign that also wrote the site's
            # cookies: those sign it in, so the page is re-opened as for any sign.
            landing = ""
        if landing is None:
            # A landing this tab may not open: signed, but the page stays the agent's.
            self._record(target_id, {**outcome, "reason": "nav_failed"})
            return
        failed = outcome["outcome"] == OUTCOME_NOT_SIGNED
        if failed and outcome.get("reason") in HOST_SESSION_REASONS:
            # Nothing on this machine can sign in now: the person is told why, unless
            # an op has moved the tab on since it bounced (its page stands).
            await self._failure_page(target_id, session_id, outcome, ops_at_bounce)
        elif failed and outcome.get("reason") in NATIVE_REASONS:
            # The signer could not sign this site: the page is opened once more, and its
            # next bounce goes on to the sign-in host with the browser's own session.
            # Expired entries go first, so a page naming host after host keeps only
            # the ones still inside the window.
            now = time.monotonic()
            self._native = {k: at for k, at in self._native.items() if now - at < RENEW_WINDOW_S}
            self._native[(target_id, str(outcome.get("host")))] = now
            outcome["native"] = True
        # A second tab that bounced while the first one's sign ran shares its cookies,
        # and is opened again the same way.
        # Only a sign that signed is told "signed in" below; a native one keeps the
        # provider's refusal code whatever stops its re-open.
        signed = outcome["outcome"] == OUTCOME_SIGNED_IN
        reopen = (signed or bool(outcome.get("native"))) and target_id not in self._navigating
        allowed = not reopen or await self._allowed_now(target_id, outcome["host"])
        # The landing is judged again after that last await (the caller's gate may have
        # narrowed meanwhile). Withdrawn, a sign that wrote cookies is re-opened like any
        # other (so a form post still is not), and one that wrote none opens nothing.
        withdrawn = False
        if landing and self._landing_for(target_id, origin, landing) is None:
            withdrawn = not outcome.get("count")
            landing = ""
        if not allowed:
            # A tab that shared another tab's sign is judged against its own caller.
            outcome = {**outcome, "outcome": OUTCOME_NOT_SIGNED, "reason": "origin_not_requested"}
        elif reopen and self._held(target_id):
            if signed:
                outcome["outcome"] = OUTCOME_HELD  # signed, but the person's page is left alone
        elif reopen and self._ops.get(target_id, 0) != ops_at_bounce:
            # An op ran on the tab while it was signed (a click, a navigate): its page
            # stands. A page's own redirect or an error page the block left is no move.
            if signed:
                outcome["reason"] = "moved_on"
        elif reopen and withdrawn:
            if signed:
                outcome["reason"] = "nav_failed"
        elif (
            reopen
            and not landing
            and str((event.get("request") or {}).get("method") or "GET") != "GET"
        ):
            # A form post that bounced: a GET would drop what it sent. The cookies stand;
            # the agent sends it again. A landing is the sign's own result, opened below
            # by itself: the post is not sent again.
            if signed:
                outcome["reason"] = "resubmit"
        elif reopen and answers_reopen and signed and not outcome.get("round"):
            # The guard's own re-open was sent back to sign in and this sign opened a
            # new window: re-opening again would repeat that every window for as long
            # as the tab stays open. The page is the agent's to open. A second, other
            # sign-in inside the window (``round``) and a native outcome keep their
            # re-open below: each is bounded per window.
            outcome["reason"] = "nav_failed"
        elif reopen and self.active:
            try:
                # The page itself when the caller's gate allows it; else the same-origin
                # page the tab showed (a login hop's start), which now carries the cookies.
                # Neither: ``nav_failed``, the page is the agent's to open.
                # A landing the provider named (judged again above) comes first.
                shown = str(tab.get("url"))
                url = landing or next(
                    (
                        u
                        for u in (page_url, shown if origin_of(shown) == origin else "")
                        if u and self._gate_allows(target_id, u)
                    ),
                    "",
                )
                if not url:
                    raise LookupError("no page the caller may open")
                self._reopening.add(target_id)
                went = await self.relay.send("Page.navigate", {"url": url}, session_id)
                if isinstance(went, Mapping) and went.get("errorText"):
                    raise RuntimeError("the page did not load")  # as ``ops.navigate_to``
            except Exception as exc:  # noqa: BLE001 - the cookies stand; the page is the agent's
                # A re-open that never loaded has no answer to wait for. One whose reply
                # only timed out may still load and be sent back: its mark stays, and its
                # answer or its landing clears it.
                if not isinstance(exc, asyncio.TimeoutError):
                    self._reopening.discard(target_id)
                if signed:
                    outcome["reason"] = "nav_failed"
        if landing:
            # Kept on the tab's record so the op's re-open opens it (``sign_in``);
            # ``told`` drops it.
            outcome["landing"] = landing
        if during:
            outcome["during_navigate"] = True  # the op's navigate re-runs (``sign_in``)
        self._record(target_id, outcome)

    def _landing_for(self, target_id: str, origin: str, landing: str) -> str | None:
        """The provider's *landing* when *target_id*'s caller may open it, ``""`` when
        it named none, ``None`` when it may not: an ``https`` URL on *origin*'s own host
        or on a host the tab's op asked for (:attr:`_requested`) or the page the tab
        showed before it moved (:attr:`_shown_host`), never a sign-in
        host, that the caller's URL gate passes."""
        if not landing:
            return ""
        host = host_of(landing)
        own = (
            host == host_of(origin)
            or host in self._requested.get(target_id, ())
            # The page the tab showed before it moved to the site that signed.
            or host == self._shown_host.get(target_id)
        )
        if own and origin_of(landing) and self._allowed(host):
            if self._gate_allows(target_id, landing):
                return landing
        return None

    async def _sign_page_request(self, target_id: str, sign_in_url: str, during: bool) -> None:
        """A main-frame ``fetch`` or XHR of *target_id*'s page went to a sign-in host:
        sign in the origin the provider's ``page_request_origin`` reads from that URL.

        Any page the caller's URL gate passes may name one. The named origin must be a
        bare ``https://host``, not a sign-in host, and pass the caller's URL gate, the
        live settings and the ceiling. The page's URL is only
        read for that name: the provider gets no sign-in URL (``""``) and starts its own
        sign-in at the origin. The request itself goes on to the sign-in host (the
        browser may carry its own session there) and the guard re-opens nothing.
        A sign that lands while the agent's ``navigate`` runs (*during*) is marked so,
        and that op opens its page again (``sign_in.run_op``, bounded), for a page that
        asks only once; otherwise the page's own retry carries the cookie. A refused
        name signs nothing, and a host asked within the window, or in flight, is not
        asked again."""

        try:
            named = getattr(self.provider, PAGE_REQUEST_METHOD)(sign_in_url)
        except Exception:  # noqa: BLE001 - a provider that cannot read the URL names none
            named = None
        host = host_of(named)
        origin = f"https://{host}"
        # A well-formed host name only: a backslash or other character a browser
        # reads as a separator must never name one host and sign another.
        valid = bool(_HOST.fullmatch(host)) and not host.replace(".", "").isdigit()
        if not valid or not isinstance(named, str) or named.rstrip("/") != origin:
            return
        try:
            info = await self.relay.send("Target.getTargetInfo", {"targetId": target_id})
        except Exception:  # noqa: BLE001 - a tab already gone has nothing to sign
            return
        page_url = str((info.get("targetInfo") or {}).get("url") or "")
        context = self.relay.context_of(target_id)
        key = (context, host)

        def waiting() -> bool:
            """Asked or signed within the window, or in flight now."""
            last = max(
                self._signed.get(key, -RENEW_WINDOW_S), self._page_asked.get(key, -RENEW_WINDOW_S)
            )
            return time.monotonic() - last < RENEW_WINDOW_S or key in self._page_inflight

        if waiting():
            return
        if (
            not self.active
            or self._held(target_id)
            or not self._gate_allows(target_id, page_url)
            or not self._gate_allows(target_id, origin + "/")
            or not await self._allowed_now(target_id, host)
        ):
            return
        # Read again after the awaits: another request for this host may have been
        # asked, and finished, while this one waited.
        if waiting():
            return
        shared = asyncio.ensure_future(
            self._audited(self._sign_named(target_id, key, origin, page_url))
        )
        self._page_inflight[key] = shared
        try:
            outcome = await shared
        finally:
            if self._page_inflight.get(key) is shared:
                del self._page_inflight[key]
        if during and outcome["outcome"] == OUTCOME_SIGNED_IN:
            outcome = {**outcome, "during_navigate": True}  # the op's navigate re-runs
        self._record(target_id, outcome)

    async def _sign_named(
        self, target_id: str, key: tuple[str, str], origin: str, page_url: str
    ) -> dict[str, Any]:
        """The provider's work for a page request's *key*: the checks again after the
        provider's wait, then the same fenced write as any sign."""
        context, host = key
        self._page_asked[key] = time.monotonic()
        told = {
            "outcome": OUTCOME_NOT_SIGNED,
            "provider": credentials.provider_name(self.provider),
            "host": host,
            "via": REASON_PAGE_REQUEST,
        }
        generation = self.generation
        # No URL is opened for a page request's sign: a landing it answers is dropped.
        cookies, _landing, reason, message = await self._ask(
            target_id, context, origin, "", {}, why=REASON_PAGE_REQUEST
        )
        if reason is not None:
            return {**told, "reason": reason, **({"message": message} if message else {})}
        # The awaited read first, then the flags it could have raced with.
        allowed = await self._allowed_now(target_id, host)
        if (
            not allowed
            or not self.active
            or generation != self.generation
            or self._held(target_id)
            # The tab's caller, and its URL gate, may have changed meanwhile.
            or not self._gate_allows(target_id, page_url)
            or not self._gate_allows(target_id, origin + "/")
        ):
            return {**told, "reason": "origin_not_requested"}
        if not cookies:
            return {**told, "reason": "other"}
        if not await self._write(context, cookies, host):
            return {**told, "reason": "readback_missing"}
        self._signed[key] = time.monotonic()
        return {**told, "outcome": OUTCOME_SIGNED_IN, "reason": None, "count": len(cookies)}

    @staticmethod
    async def _audited(sign: Awaitable[dict[str, Any]]) -> dict[str, Any]:
        """One SEL row per sign, however many tabs wait on it."""
        outcome = await sign
        _audit(outcome)
        return outcome

    def _live_waiter(self, key: tuple[str, str], first: str) -> str | None:
        """A tab still waiting on the sign for *key* that the person does not hold."""
        return next((t for t in self._waiters.get(key, [first]) if not self._held(t)), None)

    async def _authorizer(
        self, key: tuple[str, str], first: str, origin: str, page_url: str
    ) -> tuple[str | None, bool]:
        """``(tab, any_unheld)``: a waiting tab the person does not hold whose own
        caller may sign *origin* now (governance, settings, URL gate), else ``None``."""
        for tab in list(self._waiters.get(key, [first])):
            if self._held(tab):
                continue
            gated = self._gate_allows(tab, page_url) or origin in self._gated.get(tab, ())
            if gated and await self._allowed_now(tab, key[1]) and not self._held(tab):
                return tab, True
        # Asked after the awaits above: a takeover during them counts.
        return None, self._live_waiter(key, first) is not None

    async def _sign_once(
        self,
        target_id: str,
        key: tuple[str, str],
        origin: str,
        sign_in_url: str,
        event: Mapping[str, Any],
        page_url: str,
    ) -> dict[str, Any]:
        """The provider's work for *key*, shared by every tab waiting on it; authorised
        on behalf of a waiting tab the person does not hold."""
        context, host = key
        name = credentials.provider_name(self.provider)
        told = {"outcome": OUTCOME_NOT_SIGNED, "provider": name, "host": host or "-"}
        # Held is asked after every await: a takeover can land during any of them.
        who, unheld = await self._authorizer(key, target_id, origin, page_url)
        if not unheld:
            return {**told, "outcome": OUTCOME_HELD, "reason": None}
        if who is None or not self.active:
            return {**told, "reason": "origin_not_requested"}
        # A host the tab's page moved to by itself (a script, a meta refresh, a link):
        # signed for itself, when the provider can start a sign-in at an origin. A
        # sign-in URL the page itself built reaches the provider marked
        # ``page_request`` (below).
        moved = not (
            host in self._requested.get(target_id, ())
            or host in self._requested.get(who, ())
            or (context, host) in self._signed
        )
        can_start = callable(getattr(self.provider, PAGE_REQUEST_METHOD, None))
        if moved and not can_start:
            return {**told, "reason": "origin_not_requested", "message": _OPEN_IT_NOTE}
        # The domain lists do not pick which host is signed; they pick only whose
        # own 3xx ``Location`` reaches the provider plain: a host off them built that
        # URL itself, as a page would, so it is marked page-built, and a provider that
        # cannot start at an origin signs no such host.
        listed = credentials.domain_allowed(host, self.declared) and credentials.domain_allowed(
            host, await self._domains_now()
        )
        if not listed and not can_start:
            return {**told, "reason": "origin_not_requested"}
        if moved:
            told["via"] = VIA_PAGE_MOVE
        signed_at = self._signed.get((context, host))
        kind = _sign_in_kind(sign_in_url)
        kinds = self._signed_kinds.get((context, host), set())
        again = signed_at is not None and time.monotonic() - signed_at < RENEW_WINDOW_S
        if again and (not kind or kind in kinds or len(kinds) >= SIGN_INS_PER_WINDOW):
            return {**told, "reason": "still_redirected"}
        generation = self.generation
        # A script that went to the sign-in host itself built that URL, and so did a host
        # off the lists. The provider gets it with ``target.reason == "page_request"``,
        # so it runs it only as that origin's own sign-in, else starts at the origin.
        built = can_start and (event.get("responseStatusCode") is None or not listed)
        cookies, landing, reason, message = await self._ask(
            target_id,
            context,
            origin,
            sign_in_url,
            event,
            why=REASON_PAGE_REQUEST if built else "",
        )
        if reason is not None:
            return {**told, "reason": reason, **({"message": message} if message else {})}
        # Asked again after the provider's wait: a takeover, the switch turned off, or
        # the ceiling or URL gate tightened meanwhile wins over the answer. The awaited read first,
        # then the flags it could have raced with.
        who, unheld = await self._authorizer(key, target_id, origin, page_url)
        if not unheld:
            return {**told, "outcome": OUTCOME_HELD, "reason": None}
        if who is None or not self.active or generation != self.generation:
            return {**told, "reason": "origin_not_requested"}
        if not cookies and not landing:
            return {**told, "reason": "other"}
        if cookies and not await self._write(context, cookies, host):
            return {**told, "reason": "readback_missing"}
        # A window opens with the first sign; a second, different sign-in in it joins it
        # and does not move it, so the window still ends 30 s after the first.
        if not again:
            self._signed[(context, host)] = time.monotonic()
            kinds = set()
        self._signed_kinds[(context, host)] = kinds | {kind or "-"}
        done = {**told, "outcome": OUTCOME_SIGNED_IN, "reason": None, "count": len(cookies)}
        if again:
            done["round"] = len(self._signed_kinds[(context, host)])  # for the op's re-open
        # Judged per tab in ``_sign``; never audited, never told.
        return {**done, "landing": landing} if landing else done

    def _gate_allows(self, target_id: str, url: str) -> bool:
        """The tab caller's URL gate on *url*; no gate recorded is the op route's own."""
        gate = self._gates.get(target_id)
        try:
            return gate is None or bool(gate(url))
        except Exception:  # noqa: BLE001 - a gate that cannot answer refuses
            return False

    def _held(self, target_id: str) -> bool:
        """The person holds *target_id*, or a tab it was opened from: a popup the
        live hub has not claimed yet is its opener's chat's."""
        seen: set[str] = set()
        while target_id and target_id not in seen:
            if self.held(target_id):
                return True
            seen.add(target_id)
            target_id = self.relay.opener_of(target_id)
        return False

    def _off_gate_landing(self, target_id: str, event: Mapping[str, Any]) -> bool:
        """While a page the guard re-opened loads: is this main-frame document one its
        caller's URL gate refuses? The re-open ends at the first final answer."""
        if target_id not in self._reopening or event.get("frameId") != target_id:
            return False
        if event.get("resourceType") != "Document" or event.get("responseStatusCode") is None:
            return False
        status = event.get("responseStatusCode")
        if not (isinstance(status, int) and 300 <= status < 400):
            self._reopening.discard(target_id)
        url = str((event.get("request") or {}).get("url") or "")
        if self._gate_allows(target_id, url):
            return False
        self._reopening.discard(target_id)
        return True

    def _allowed(self, host: str) -> bool:
        """May *host* be signed at all: a host, and not a sign-in host. No domain list
        narrows it: a host is signed only for itself, through the provider, which
        decides whether its sign-in service answers for that host."""
        return bool(host) and host not in self.hosts

    async def _domains_now(self) -> tuple[str, ...]:
        """``browser.credentials.domains`` as it is now when a reader is wired, else the
        last applied; ``()`` (nothing listed) when it cannot be read."""
        if self.settings_of is None:
            return self.allowed
        try:
            now = await asyncio.to_thread(self.settings_of, self.provider)
        except Exception:  # noqa: BLE001 - settings that cannot be read list nothing
            return ()
        return tuple(now.domains)

    async def _allowed_now(self, target_id: str, host: str) -> bool:
        """:meth:`_allowed`, while the sign-in switch is on now when a reader is wired,
        and only while the governance ceiling allows browsing (the gateway's and the
        owning chat's): a sign runs outside any op's own gate."""
        if target_id not in self._callers:
            return False  # no chat to judge it for: nothing is signed on its behalf
        keys = ["", self._callers[target_id]]
        if not self._allowed(host) or await self.browse_denied(keys):
            return False
        if self.settings_of is None:
            return True
        try:
            now = await asyncio.to_thread(self.settings_of, self.provider)
        except Exception:  # noqa: BLE001 - settings that cannot be read allow nothing
            return False
        return bool(now.enabled)

    async def _ask(
        self,
        target_id: str,
        context: str,
        origin: str,
        sign_in_url: str,
        event: Mapping[str, Any],
        why: str = "",
    ) -> tuple[list[dict[str, Any]], str, str | None, str | None]:
        """The provider's answer, fenced: ``(cookies, landing, reason, message)``.

        *landing* is the ``https`` URL an ``ok`` answer names in ``landing`` (a sign-in
        whose result is a one-time value in the URL, not a cookie), else ``""``; it is
        judged per tab before it is opened (:meth:`_landing_for`)."""
        site_cookies = tuple(
            await self._jar_pairs(context, host_of(origin)) + _set_cookie_pairs(event)
        )
        reason = why or ("navigate" if target_id in self._requested else "renew")
        target = credentials.Target("kiro_chromium", self.headless, reason)
        method = getattr(self.provider, SIGN_METHOD)
        try:
            answer = await asyncio.wait_for(
                asyncio.to_thread(method, target, origin, sign_in_url, site_cookies=site_cookies),
                SIGN_IN_PROVIDER_S,
            )
        except asyncio.TimeoutError:
            return [], "", "provider_timeout", None
        except Exception as exc:  # noqa: BLE001 - its text could carry a secret; reduced to a code
            logger.warning("browser sign-in: provider failed (%s)", type(exc).__name__)
            return [], "", "provider_failed", None
        if not isinstance(answer, Mapping) or not isinstance(answer.get("ok"), bool):
            return [], "", "provider_bad_shape", None
        if not answer["ok"]:
            code = answer.get("reason")
            message = answer.get("message")
            text = None
            if isinstance(message, str):
                # Redacted whole first: a cut could split a secret past the pattern.
                clean = redact_credentials(redact_exfiltration_urls(message)[0])[0]
                text = (
                    "".join(ch for ch in clean if ch.isprintable()).strip()[:_MESSAGE_CAP] or None
                )
            return [], "", (code if code in PROVIDER_REASONS else "other"), text
        landing = answer.get("landing")
        if landing is not None and not (
            isinstance(landing, str) and origin_of(landing) and len(landing) <= LANDING_MAX_CHARS
        ):
            return [], "", "provider_bad_shape", None
        raw = answer.get("cookies")
        kept = fence(raw, origin)
        if raw and not kept:
            # All dropped: for naming another host, or (none did) for being malformed.
            elsewhere = any(
                isinstance(c, Mapping)
                and c.get("domain") is not None
                and str(c.get("domain")).strip().lower() != host_of(origin)
                for c in raw
            )
            return [], "", ("cross_host" if elsewhere else "provider_bad_shape"), None
        return kept, landing or "", None, None

    async def _jar_pairs(self, context: str, host: str) -> list[dict[str, str]]:
        scope = {"browserContextId": context} if context else {}
        try:
            got = await self.relay.send("Storage.getCookies", scope)
        except Exception:  # noqa: BLE001 - no jar read is an empty one
            return []
        return [
            {"name": str(c.get("name")), "value": str(c.get("value", ""))}
            for c in got.get("cookies") or []
            if isinstance(c, Mapping) and credentials.cookie_host(str(c.get("domain", ""))) == host
        ]

    async def _write(self, context: str, cookies: list[dict[str, Any]], host: str) -> bool:
        """Set *cookies* into *context*, then read them back by name and host."""
        # Remembered BEFORE the write: a stop that cancels it mid-reply still deletes
        # and purges whatever landed.
        self.placed._record(context, cookies, {})
        landed = await credentials._set_cookies(self.relay, cookies, context)
        if len(landed) != len(cookies):
            return False
        scope = {"browserContextId": context} if context else {}
        try:
            got = await self.relay.send("Storage.getCookies", scope)
        except Exception:  # noqa: BLE001 - no read-back is a missing one
            return False
        # Name, path AND value: an older cookie of the same name, which the site
        # rejects, must not read as the new one. Compared here, never logged.
        held = {
            (c.get("name"), c.get("path") or "/", c.get("value"))
            for c in got.get("cookies") or []
            if isinstance(c, Mapping) and c.get("domain") == host
        }
        return all((c["name"], c["path"], c["value"]) in held for c in cookies)

    def _record(self, target_id: str, outcome: dict[str, Any]) -> None:
        held = self._outcomes.setdefault(target_id, [])
        held.append(outcome)
        del held[:-_OUTCOME_CAP]


async def _keys_browse_denied(keys: list[str]) -> bool:
    """The ceiling denies browsing for any of *keys* (``""`` is the gateway's own)."""
    from kiro_crew.browser_harness import governance

    for key in keys:
        if await governance.browse_denied_async(key or governance.HOST_KEY, audit=False):
            return True
    return False


def _tab_held(target_id: str) -> bool:
    """Whether the person holds *target_id* (a takeover), read from the live hub."""
    try:
        from kiro_crew.browser_harness.live_hub import get_live_hub

        hub = get_live_hub()
        key = hub.owner_of_target(target_id)
        return key is not None and hub.in_control(key)
    except Exception:  # noqa: BLE001 - no hub is no takeover
        return False


def prepare(
    current: SignInGuard | None,
    relay: Any,
    provider: Any,
    settings: credentials.CredentialSettings,
    choice: Any,
    settings_of: Callable[[Any], credentials.CredentialSettings] | None = None,
) -> SignInGuard | None:
    """The guard for *relay*, with what it should do set but nothing sent yet.

    Synchronous, so the caller holds the guard before any await that a timeout can
    cut. ``None`` when no guard exists and none is wanted.
    """
    guard = current if current is not None and current.relay is relay else None
    hosts: tuple[str, ...] = ()
    if choice.kind == "kiro_chromium" and settings.enabled and credentials.provider_name(provider):
        hosts = declared_hosts(provider)
    if guard is None and not hosts:
        return None
    if guard is None:
        guard = SignInGuard(relay, provider, hosts, settings.domains, (), choice.headless)
        guard.held, guard.browse_denied = _tab_held, _keys_browse_denied
    guard.generation += 1
    guard.provider, guard.settings_of, guard.allowed = provider, settings_of, settings.domains
    guard._want, guard.settled = hosts, False
    # On only once every session holds the hosts; off at once (signs stop).
    guard.active = bool(hosts) and guard.active
    if hosts:
        guard.hosts = hosts
    return guard


async def converge(guard: SignInGuard) -> bool:
    """Send each session the ``Fetch`` state *guard* wants; whether all of it landed.

    Each session is sent only what it does not hold yet, and recorded only once the
    browser answered, so a run cut short (a timeout, a cancel) or a refused send is
    simply done again by the next run. The relay's hooks stay on until every
    session's interception is off, so a request still paused is always answered.
    """
    relay, want = guard.relay, guard._want
    if want:
        relay.on_tab_adopted, relay.on_tab_event = guard.on_adopted, guard.on_event
        relay.on_browser_paused = guard.on_browser_paused
        try:
            guard.declared = credentials.normalize_declared_domains(
                await asyncio.wait_for(
                    asyncio.to_thread(guard.provider.domains), credentials.PROVIDER_TIMEOUT_SECS
                )
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - no domains: every host is unlisted
            guard.declared = ()
    sessions: list[str | None] = [None, *relay.adopted_sessions().values()]
    for gone in [s for s in guard._fetch if s not in sessions]:
        del guard._fetch[gone]
    done = True
    for sid in sessions:
        try:
            await guard._set_fetch(sid, want)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - not landed: the next run sends it again
            done = False
    if want:
        guard.active = done or guard.active
    elif done:
        relay.on_tab_adopted = relay.on_tab_event = relay.on_browser_paused = None
    guard.settled = done
    return done


async def reconcile(
    current: SignInGuard | None,
    relay: Any,
    provider: Any,
    settings: credentials.CredentialSettings,
    choice: Any,
    settings_of: Callable[[Any], credentials.CredentialSettings] | None = None,
) -> SignInGuard | None:
    """:func:`prepare` then :func:`converge`: the guard for *relay*, on, retuned or off."""
    guard = prepare(current, relay, provider, settings, choice, settings_of)
    if guard is not None:
        await converge(guard)
    return guard


def live(guard: SignInGuard | None, relay: Any) -> SignInGuard | None:
    """*guard* while it intercepts on *relay* (the connected browser's), else ``None``."""
    if guard is None or relay is None or guard.relay is not relay:
        return None
    return guard if guard.active and relay.on_tab_event is not None else None


async def halt(guard: SignInGuard | None, relay: Any) -> SignInGuard | None:
    """Before *relay*'s browser stops: no sign of *guard* lands after this returns.

    Turns it off, cancels every sign in flight and waits for them, so the cookies it
    remembers are all the cookies it set. ``None`` when it is not *relay*'s guard.
    """
    if guard is None or guard.relay is not relay:
        return None
    guard.active, guard.generation = False, guard.generation + 1
    tasks = [
        *guard._inflight.values(),
        *guard._page_inflight.values(),
        *(t for held in guard._pending.values() for t in held),
    ]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.wait(tasks, timeout=SIGN_IN_PROVIDER_S)
    return guard


def told(outcomes: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The op result's ``sign_in`` block: the last outcome, with the agent's text."""
    if not outcomes:
        return None
    last = dict(outcomes[-1])
    last.pop("count", None)
    last.pop("during_navigate", None)
    last.pop("round", None)
    last.pop("landing", None)  # a URL: the block names hosts only
    last.pop("native", None)
    reason = last.get("reason")
    if reason:
        last["note"] = last.pop("message", None) or REASON_TEXT.get(reason, REASON_TEXT["other"])
    return last


def _audit(outcome: Mapping[str, Any]) -> None:
    """One SEL row per sign: provider, host, outcome, reason, count. Never a URL or value."""

    def clean(text: Any) -> str:
        return "".join(ch for ch in str(text or "") if ch.isprintable() and ch != " ")[:253] or "-"

    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="gateway",
            operation="browser_harness.sign_in",
            outcome=clean(outcome.get("outcome")),
            source="browser_api",
            resources=(
                f"provider={clean(outcome.get('provider'))} host={clean(outcome.get('host'))} "
                f"reason={clean(outcome.get('reason'))} cookies={int(outcome.get('count') or 0)}"
                + (f" via={clean(outcome['via'])}" if outcome.get("via") else "")
            ),
        )
    except Exception:  # noqa: BLE001 - an audit failure never stops the browser
        logger.warning("browser sign-in: SEL write failed", exc_info=True)


__all__ = [
    "HOSTS_METHOD",
    "OUTCOME_HELD",
    "OUTCOME_NOT_SIGNED",
    "OUTCOME_SIGNED_IN",
    "PAGE_REQUEST_METHOD",
    "PROVIDER_REASONS",
    "REASON_TEXT",
    "SIGN_METHOD",
    "SignInGuard",
    "classify",
    "declared_hosts",
    "fence",
    "origin_of",
    "halt",
    "live",
    "patterns",
    "reconcile",
    "told",
]
