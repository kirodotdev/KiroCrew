"""Help Kiro's Chromium sign a site in when the site sends it to an edition's sign-in host.

Some sites send the browser to a company sign-in service (the "sign-in host"). An
edition that can sign a site in out of band has two OPTIONAL provider methods
(:class:`~kiro_crew.platform.interfaces.BrowserCredentialProvider`, read with
``getattr``): ``sign_in_hosts()``, the hosts of that service, and
``sign_in_for_origin(target, origin, sign_in_url, *, site_cookies)``, which answers the
cookies the SITE sets for that one origin once signed in. The public Default has
neither, so nothing here runs there.

**An assist, never a block.** The guard never refuses a request. When a tab's main
frame goes to a sign-in host with a ``GET`` (a site's redirect, or a script that moved
the page there), the request is held while the background signer is asked for the
site the tab is leaving. When it signs, the held request is dropped and the page is
opened again with the site's new cookies. When it cannot sign, for ANY reason, the
held request goes on to the sign-in host, so the browser signs in there with its own
session, which an edition's bulk ``cookies()`` seeds (as the browser did before the
signer existed). Before that request goes on, and on a main-frame ``401``, the
supervisor re-pulls the edition's cookies when their source changed, so a session the
person renewed on this machine replaces an expired one in the browser.

**A step at the sign-in service.** When the sign-in service then sends the tab, by its
own server redirect, to another sign-in host, a provider with the OPTIONAL
``sign_in_hop`` may answer that one step (:mod:`kiro_crew.browser_harness.sign_in_hop`,
:meth:`SignInGuard._hop`): the tab is redirected to the callback it names, and the
browser finishes the rest itself. Without it, or when it does not answer, the step
goes on as the browser's own.

**Which requests are held.** Only a tab's main-frame ``GET`` to a sign-in host. Every
other request goes on at once: a frame's, a form the page posts there (the signer gets
only a URL, so it could never send the form's body), the agent's own ``navigate`` to a
sign-in host, a hop from a sign-in host's own page, any request while the person holds
the tab, and any bounce of a host the signer was asked about in that browser context
within :data:`RETRY_WINDOW_S` for the same tab and op, or for :data:`SIGNS_PER_WINDOW`
tabs and ops, or of a tab whose page the guard re-opened after a renewal
:data:`RENEWAL_REOPENS_MAX` times with no op that can move it since (a site that bounces again goes
to the browser's own sign-in, never to a loop of signs; the agent's next ``navigate`` of
the site is asked again). A main-frame
``fetch`` or XHR to a sign-in host goes
on too, and may sign the origin it names (below).

**Which origin.** The site the tab is leaving: the host that answered with the
redirect to the sign-in host, or for a script move the page the tab is on; never the
sign-in URL. It must be ``https``, not a sign-in host, pass the caller's URL gate, the
live sign-in switch and the governance ceiling. No domain list narrows it
(``domains()`` and ``browser.credentials.domains`` scope only the bulk cookie pull).

**A landing.** An ``ok`` answer may name ``landing``, the ``https`` URL a sign-in whose
result is a one-time value in the URL ends on. The tab opens it instead of its page,
only when its host is the origin's, one the tab's op asked for or the page the tab
showed before it moved, not a sign-in host, and the caller's URL gate passes.

**A page's own request.** A main-frame ``fetch`` or XHR to a sign-in host goes on, and
signs nothing unless the provider has the OPTIONAL third method
``page_request_origin(sign_in_url) -> str | None``, which reads the origin that URL
signs in (the API host a console calls). That origin is then signed for itself when it
passes the checks above (:meth:`SignInGuard._sign_page_request`); the provider gets no
sign-in URL for it (``""``, ``target.reason == "page_request"``). Its
``target.start_url`` names the page of that origin the request was redirected from
(path, no query; read from the tab's ``Network.requestWillBeSent``), or ``""``: an
API gateway host answers its root with a 403 that redirects nowhere.

**Which cookies.** Each one the provider returns must name ``origin``'s host exactly
(or no domain): it is written host-only (``url=origin``), ``secure``, as a session
cookie, into that tab's browser context, then read back by name. A cookie for any
other host is dropped (``cross_host`` when none is left).

**Values never leave the sign-in block.** The op's ``sign_in`` block and the SEL row get
the host, the outcome and a fixed reason code; never a URL, a cookie name or a value.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from kiro_crew.browser_harness import credentials, sign_in_guard_hop
from kiro_crew.browser_harness.budgets import CREDENTIAL_WORST_S, SIGN_IN_PROVIDER_S
from kiro_crew.browser_harness.sign_in_urls import (
    _as_sent,
    _header,
    _join,
    _set_cookie_pairs,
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

#: What the agent is told per reason. Generic: an edition names its own service in
#: the provider's ``message``. A sign that did not land always let the page go on to
#: the sign-in host, so each note says what the browser then did.
REASON_TEXT = {
    "not_signed_in": "ask the person to sign in again on this machine",
    "device_check_failed": "signing in again will not help; the person must fix the device check",
    "signer_missing": "this machine cannot sign in to this site by itself; the browser signs in",
    "signer_timeout": "the sign-in timed out; the browser signs in by itself",
    "refused": "the browser signs in to this site by itself",
    "other": "the browser signs in to this site by itself",
    "provider_timeout": "the sign-in timed out; the browser signs in by itself",
    "provider_failed": "the browser signs in to this site by itself",
    "provider_bad_shape": "the browser signs in to this site by itself",
    "cross_host": "the sign-in answered for another site; the browser signs in by itself",
    "readback_missing": "the browser did not keep the sign-in; it signs in by itself",
    "nav_failed": "signed in, but the page was not opened again; open it yourself",
    "moved_on": "signed in; the page was left where the last action took it",
    "resubmit": "signed in; the form was not sent, so send it again",
    "reopen_cap": (
        "signed in after the most re-opens one navigate makes, "
        "so the page was not opened again; open it yourself"
    ),
    "rate_cap": "this page asked to sign in more often than allowed; the browser signs in by itself",
}
#: The reason of a new host that signed only after ``sign_in.REOPENS_MAX`` re-opens.
REOPEN_CAP = "reopen_cap"
#: The reason of the row a tab's sign-in step or page-request cap writes when it stops
#: the provider answering (``sign_in_guard_hop.HOPS_MAX``, ``FETCHES_MAX``).
RATE_CAP = "rate_cap"

#: After the signer was asked for a host in a browser context by one tab's op, signed
#: or not, that host's bounces in the same op go on to the sign-in host for this long
#: without asking it again: the browser's own session signs them, and a site that
#: bounces right after a sign never loops through the signer.
RETRY_WINDOW_S = 30.0
#: The most tabs' ops the signer is asked for one host by in a browser context within
#: :data:`RETRY_WINDOW_S`: an agent that opens a site again, or one sign-in host
#: serving several sites in turn, is asked again, but never without bound.
SIGNS_PER_WINDOW = 3
#: How many times the guard re-opens one tab's page after renewals, with no op that can
#: move it started there since, after which that tab's bounces are not put to the
#: signer (the most one ``navigate`` makes, ``sign_in.REOPENS_MAX``): a site that keeps
#: bouncing the re-opened page, however late, then goes to the browser's own sign-in,
#: and the tab's next op that can move it is asked again.
RENEWAL_REOPENS_MAX = 3
#: The statuses a browser follows as a redirect: with a ``Location`` header, CDP's
#: ``Fetch.requestPaused`` marks a redirect response by one of these.
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
#: Hosts of one tab's redirect chain the guard keeps.
_CHAIN_CAP = 16
#: Outcomes kept per tab until an op reads them.
_OUTCOME_CAP = 8
#: Page requests whose URL is kept (``SignInGuard._sent``), newest last.
_SENT_CAP = 64
#: The longest start URL (a page request's URL without its query) kept there; a
#: longer one is kept as ``""``.
_START_URL_CAP = 2048
_MESSAGE_CAP = 200
#: The longest landing URL a provider may name: the ``navigate`` op's own URL cap
#: (``ops._URL_MAX``). A longer one is refused whole, never cut (its one-time value
#: would be lost). The same cap bounds the bounced page's URL the guard keeps.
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


def _request_header(request: Mapping[str, Any], name: str) -> str:
    """A paused request's header *name* (any case), ``""`` when it has none."""
    headers = request.get("headers")
    if not isinstance(headers, Mapping):
        return ""
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == name:
            return str(value)
    return ""


def _final_document(event: Mapping[str, Any]) -> bool:
    """A document answer that is not a redirect: the page the tab now shows."""
    status = event.get("responseStatusCode")
    return (
        event.get("resourceType") == "Document"
        and isinstance(status, int)
        and not 300 <= status < 400
    )


def start_of(url: str, origin: str) -> str:
    """*url* without its query or fragment when it is on *origin*, else ``""``: the
    page a sign-in the provider starts itself begins at (``target.start_url``)."""
    if not origin or origin_of(url) != origin:
        return ""
    return origin + (urlsplit(url).path or "/")


async def _never_denied(_keys: list[str]) -> bool:
    return False


#: A session whose ``Fetch.enable`` was sent but not answered: it may intercept.
_UNKNOWN: tuple[str, ...] = ("",)


@dataclass
class _Signed:
    """A sign that landed, and what the tab needs to open its page again."""

    outcome: dict[str, Any]
    page_url: str
    method: str
    shown: str
    origin: str
    landing: str
    ops_at: int
    during: bool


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
    #: provider and again before a write, so a switch turned off since the last apply
    #: stops a sign.
    settings_of: Callable[[Any], credentials.CredentialSettings] | None = None
    #: Whether the ceiling denies browsing for any of these session keys.
    browse_denied: Callable[[list[str]], Awaitable[bool]] = field(default=_never_denied)
    #: The supervisor's re-pull of the edition's cookies when their source changed
    #: (``HarnessSupervisor.refresh_credentials_if_source_changed``), or ``None``.
    refresh: Callable[[], Awaitable[Any]] | None = None
    #: Off while ``reconcile`` has unhooked it; a sign in flight then writes nothing.
    active: bool = True
    #: Bumped by every ``reconcile``: a sign that began under older settings is dropped.
    generation: int = 0
    #: The sign-in hosts each session's ``Fetch`` holds now, by session id (``None`` is
    #: the browser target): what has really been sent, never what is wanted.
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
    #: The ``tabs new`` each caller has running: caller -> (host asked for, URL gate,
    #: URL). Chats open tabs at the same time, so the tab the gateway opens for a caller
    #: (``CdpRelay.open_tag``) takes that caller's, never another's.
    _expects: dict[str, tuple[str, Callable[[str], bool] | None, str]] = field(default_factory=dict)
    #: Tab -> the runtime session key of the last op's caller on it (governance's key).
    _callers: dict[str, str] = field(default_factory=dict)
    #: Tab -> the URL gate of the last op's caller on it (``OpContext.url_allowed``).
    _gates: dict[str, Callable[[str], bool]] = field(default_factory=dict)
    #: Tab -> origins of URLs its caller's gate passed (the op's request, the tab's page):
    #: a same-origin sign-in hop (``/login``) is that origin's, whatever its path.
    _gated: dict[str, set[str]] = field(default_factory=dict)
    #: Tab -> how many ops have started on it: a renewal re-opens only if none did since.
    _ops: dict[str, int] = field(default_factory=dict)
    #: Tab -> the :attr:`_ops` count its last renewal re-open was in, and how many re-opens
    #: that count has had (a read-only op never starts a new one).
    _reopens: dict[str, tuple[int, int]] = field(default_factory=dict)
    #: Caller -> the tabs its running ``tabs new`` opened (:meth:`take_new`).
    _new_tabs: dict[str, list[str]] = field(default_factory=dict)
    #: When the signer was last asked for each (context, host), signed or not.
    _asked: dict[tuple[str, str], float] = field(default_factory=dict)
    #: (context, host) -> when the signer was last asked for it by each (tab, op),
    #: within :data:`RETRY_WINDOW_S`.
    _asked_ops: dict[tuple[str, str], dict[tuple[str, int], float]] = field(default_factory=dict)
    #: When a page's own request last asked the provider for each (context, host).
    _page_asked: dict[tuple[str, str], float] = field(default_factory=dict)
    _inflight: dict[tuple[str, str], asyncio.Task[dict[str, Any]]] = field(default_factory=dict)
    #: A page request's sign per (context, host): its own, so a bounce's sign never
    #: joins it and one tab's cut never cancels another's.
    _page_inflight: dict[tuple[str, str], asyncio.Task[dict[str, Any]]] = field(
        default_factory=dict
    )
    #: Tabs waiting on each sign in ``_inflight``.
    _waiters: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    _pending: dict[str, set[asyncio.Task[Any]]] = field(default_factory=dict)
    #: Tab -> how many signs have started on it, and the event a waiter for the next
    #: one holds (:meth:`next_sign`).
    _signs_started: dict[str, int] = field(default_factory=dict)
    _sign_started: dict[str, asyncio.Event] = field(default_factory=dict)
    _outcomes: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    #: Tab -> the host of the last main-frame document that answered without a redirect.
    _shown_host: dict[str, str] = field(default_factory=dict)
    #: Tab -> the URL its last main-frame redirect named (a :func:`digest` of it as the
    #: browser sends it), the URL that answered with it (empty past
    #: :data:`LANDING_MAX_CHARS`) and that request's method.
    _redirected: dict[str, tuple[str, str, str]] = field(default_factory=dict)
    #: Tab -> a :func:`digest` of the callback its last sign-in step was answered with
    #: (:meth:`_hop`): that request is the provider's own answer, never a new step.
    _hopped: dict[str, str] = field(default_factory=dict)
    #: Tab -> the hosts whose main-frame redirects led here since the page it last showed
    #: (at most :data:`_CHAIN_CAP`): a sign-in step's callback may return to one.
    _chain: dict[str, list[str]] = field(default_factory=dict)
    #: Tab -> when its sign-in steps were asked for, within :data:`RETRY_WINDOW_S`.
    _hop_times: dict[str, list[float]] = field(default_factory=dict)
    #: Tab -> when its page's own requests were answered on the page it shows, within
    #: :data:`RETRY_WINDOW_S`; a page that lands starts it again.
    _fetch_times: dict[str, list[float]] = field(default_factory=dict)
    #: Tab -> when its page's own requests were answered on any page, within
    #: :data:`RETRY_WINDOW_S`; a landing never starts it again.
    _fetch_window: dict[str, list[float]] = field(default_factory=dict)
    #: (tab, ``via``, host) -> when that cap last wrote its :data:`RATE_CAP` row.
    _capped_at: dict[tuple[str, str, str], float] = field(default_factory=dict)
    #: (tab, network request id) -> the last URL off the sign-in hosts a main-frame
    #: ``fetch``/XHR was sent to, without its query: where a request the sign-in host
    #: then paused was redirected from. At most :data:`_SENT_CAP`, each at most
    #: :data:`_START_URL_CAP` long.
    _sent: dict[tuple[str, str], str] = field(default_factory=dict)
    #: How many of them the cap dropped, oldest first; logged when the first one is.
    _sent_dropped: int = 0

    # ── the relay's hooks ──

    async def on_adopted(self, target_id: str, session_id: str) -> None:
        """Turn interception on for one agent tab's resident session."""
        # A popup a page opened is its opener's chat's until an op runs on it.
        opener = self.relay.opener_of(target_id)
        if opener in self._callers:
            self.note_caller(target_id, self._callers[opener], self._gates.get(opener))
            self._gated.setdefault(target_id, set()).update(self._gated.get(opener, ()))
        # A ``tabs new`` tab has no opener; a popup never takes that op's host or chat.
        caller = self._expecting(target_id) if not opener else None
        if caller is not None:
            host, gate, url = self._expects.pop(caller)
            self._requested[target_id] = {host}
            self._new_tabs.setdefault(caller, []).append(target_id)
            self.note_caller(target_id, caller, gate)
            self._pass_gate(target_id, url)
        await self._set_fetch(session_id, self.hosts if self.active or self._want else ())

    def _expecting(self, target_id: str) -> str | None:
        """The caller whose ``tabs new`` *target_id* is, or ``None``.

        The caller the gateway opened the tab for (``CdpRelay.open_tag``); a tab with no
        such tag takes a ``tabs new`` only when exactly one is running."""
        tag_of = getattr(self.relay, "open_tag", None)
        tag = tag_of(target_id) if callable(tag_of) else ""
        if isinstance(tag, str) and tag:
            return tag if tag in self._expects else None
        return next(iter(self._expects)) if len(self._expects) == 1 else None

    async def _set_fetch(self, session_id: str | None, hosts: tuple[str, ...]) -> None:
        """Make *session_id* hold *hosts* (``()``: none), unless it already does.

        One transition at a time for the whole guard. Before an enable is sent the
        session is marked unknown, so an enable that is cut or still unanswered is
        never read as "holds nothing": the next run disables or re-enables it."""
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
        yet (a popup before the relay adopts it, a worker, a cross-process frame). Each
        goes on as it is, none is signed."""
        event = msg.get("params") or {}
        request_id = event.get("requestId")
        if not isinstance(request_id, str):
            return
        try:
            await self.relay.send("Fetch.continueRequest", {"requestId": request_id})
        except Exception:  # noqa: BLE001 - a request whose target closed needs no answer
            logger.debug("browser sign-in: browser-wide continue not answered", exc_info=True)

    async def on_event(self, target_id: str, session_id: str, msg: dict[str, Any]) -> None:
        if msg.get("method") == "Network.requestWillBeSent":
            self._note_sent(target_id, msg.get("params") or {})
            return
        if msg.get("method") != "Fetch.requestPaused":
            return
        event = msg.get("params") or {}
        request_id = event.get("requestId")
        if not isinstance(request_id, str):
            return
        if self._bare(target_id):
            await self._continue(session_id, request_id)
            return
        main = event.get("frameId") == target_id
        if main and event.get("resourceType") == "Document":
            # Remembered before any answer: the request a redirect leads to then knows
            # which site it left.
            self._note_document(target_id, event)
            if event.get("responseStatusCode") == 401:
                await self._renew_seeded()
        action, sign_in_url = classify(event, self.hosts)
        task: asyncio.Task[Any] | None = None
        page_request = False
        #: Set once the held bounce's request was answered, by whichever step did.
        answered: list[bool] = []
        sent = ""
        if action == "block" and main and event.get("resourceType") in _PAGE_REQUEST_TYPES:
            # Taken before any await: the page this request was redirected from.
            sent = self._sent.pop((target_id, str(event.get("networkId") or "")), "")
            origin = self._fetch_origin(target_id, event)
            if origin:
                fetch = asyncio.ensure_future(
                    self._answer_page(
                        target_id, session_id, request_id, sign_in_url, origin, answered
                    )
                )
                pending = self._pending.setdefault(target_id, set())
                pending.add(fetch)
                fetch.add_done_callback(pending.discard)
                await asyncio.wait({fetch})
                if answered:
                    return
        if (
            action == "block"
            and main
            and event.get("resourceType") in _PAGE_REQUEST_TYPES
            and callable(getattr(self.provider, PAGE_REQUEST_METHOD, None))
        ):
            during = target_id in self._navigating
            task = asyncio.ensure_future(
                self._sign_page_request(target_id, sign_in_url, during, sent)
            )
            page_request = True
        elif action == "sign" and main and self._takes(target_id, event, sign_in_url):
            # Taken now, before any await: an op that starts meanwhile is a move.
            ops_at, during = self._ops.get(target_id, 0), target_id in self._navigating
            task = asyncio.ensure_future(
                self._bounce(
                    target_id, session_id, request_id, event, sign_in_url, ops_at, during, answered
                )
            )
        if task is None:
            if action == "sign" and main:
                step = asyncio.ensure_future(
                    self._hop_or_go_on(
                        target_id, session_id, request_id, event, sign_in_url, answered
                    )
                )
                # Waited for by an op's ``settle`` and cut by its ``end``, but not a
                # sign that re-opens the page: the browser goes on along its own chain.
                pending = self._pending.setdefault(target_id, set())
                pending.add(step)
                step.add_done_callback(pending.discard)
                await asyncio.wait({step})
                if not answered:
                    await self._continue(session_id, request_id)
            else:
                await self._continue(session_id, request_id)
            return
        self._register(target_id, task)
        if page_request:
            await self._continue(session_id, request_id)
        await asyncio.wait({task})
        if not page_request and not answered:
            # Cut before it answered (``end`` or ``halt`` before its first step): the
            # bounce goes on.
            await self._continue(session_id, request_id)

    async def _bounce(
        self,
        target_id: str,
        session_id: str,
        request_id: str,
        event: Mapping[str, Any],
        sign_in_url: str,
        ops_at: int,
        during: bool,
        answered: list[bool],
    ) -> None:
        """Ask the signer for the held bounce's site, then answer the bounce: dropped
        when it signed (the page is opened again), else sent on to the sign-in host.
        A sign that is cut (``end``, ``halt``) or fails lets it go on too; each answer
        is marked in *answered*, so :meth:`on_event` answers one this never reached."""
        try:
            signed = await self._sign(target_id, event, sign_in_url, ops_at, during)
        except asyncio.CancelledError:
            await self._continue(session_id, request_id)
            answered.append(True)
            raise
        except Exception:  # noqa: BLE001 - the browser signs in by itself
            logger.debug("browser sign-in: sign failed", exc_info=True)
            signed = None
        if signed is None:
            await self._hop_or_go_on(
                target_id, session_id, request_id, event, sign_in_url, answered
            )
            return
        await self._answer(
            session_id, "Fetch.failRequest", {"requestId": request_id, "errorReason": "Aborted"}
        )
        answered.append(True)
        await self._after_sign(target_id, session_id, signed)

    async def _go_on(
        self, session_id: str, request_id: str, answered: list[bool] | None = None
    ) -> None:
        """Send a bounce on to the sign-in host, after a fresh seeded session if the
        edition's source changed; answered even when the re-pull is cut."""
        try:
            await self._renew_seeded()
        finally:
            await self._continue(session_id, request_id)
            if answered is not None:
                answered.append(True)

    def _register(self, target_id: str, task: asyncio.Task[Any]) -> None:
        """Registered before the request is answered, so an op's ``settle`` that runs
        as soon as its navigation fails still sees this sign, and its ``end`` cuts it."""
        pending = self._pending.setdefault(target_id, set())
        pending.add(task)
        task.add_done_callback(pending.discard)
        self._signs_started[target_id] = self._signs_started.get(target_id, 0) + 1
        started = self._sign_started.pop(target_id, None)
        if started is not None:
            started.set()

    def _takes(self, target_id: str, event: Mapping[str, Any], sign_in_url: str) -> bool:
        """Whether this main-frame bounce to a sign-in host is held for the signer: a
        redirect there, or the page's own ``GET`` there."""
        method = str((event.get("request") or {}).get("method") or "GET").upper()
        response = event.get("responseStatusCode") is not None
        return (
            self.active
            # A form the page posts there: the signer could never send its body.
            and (response or method == "GET")
            # The agent's own navigate to the sign-in host itself.
            and host_of(sign_in_url) not in self._requested.get(target_id, ())
            # A hop from a sign-in host's own page: no signer signs a sign-in host.
            and self._bounce_host(target_id, event) not in self.hosts
            and not self._held(target_id)
        )

    def _hop_hosts(self, target_id: str, event: Mapping[str, Any]) -> tuple[str, ...]:
        """:func:`sign_in_guard_hop.hop_hosts`."""
        return sign_in_guard_hop.hop_hosts(self, target_id, event)

    async def _hop_or_go_on(
        self,
        target_id: str,
        session_id: str,
        request_id: str,
        event: Mapping[str, Any],
        sign_in_url: str,
        answered: list[bool],
    ) -> None:
        """:func:`sign_in_guard_hop.hop_or_go_on`."""
        return await sign_in_guard_hop.hop_or_go_on(
            self, target_id, session_id, request_id, event, sign_in_url, answered
        )

    async def _hop(
        self,
        target_id: str,
        session_id: str,
        request_id: str,
        hop_url: str,
        hosts: tuple[str, ...],
        answered: list[bool],
    ) -> None:
        """:func:`sign_in_guard_hop.hop`."""
        return await sign_in_guard_hop.hop(
            self, target_id, session_id, request_id, hop_url, hosts, answered
        )

    def _fetch_origin(self, target_id: str, event: Mapping[str, Any]) -> str:
        """:func:`sign_in_guard_hop.fetch_origin`."""
        return sign_in_guard_hop.fetch_origin(self, target_id, event)

    async def _answer_page(
        self,
        target_id: str,
        session_id: str,
        request_id: str,
        url: str,
        origin: str,
        answered: list[bool],
    ) -> None:
        """:func:`sign_in_guard_hop.answer_page`."""
        return await sign_in_guard_hop.answer_page(
            self, target_id, session_id, request_id, url, origin, answered
        )

    def _callback_hosts(self, target_id: str) -> tuple[str, ...]:
        """:func:`sign_in_guard_hop.callback_hosts`."""
        return sign_in_guard_hop.callback_hosts(self, target_id)

    async def _renew_seeded(self) -> None:
        """Have the supervisor re-pull the edition's cookies if their source changed,
        so a session renewed on this machine is in the browser before it signs in.
        Bounded, and never raises."""
        if self.refresh is None:
            return
        try:
            await asyncio.wait_for(self.refresh(), CREDENTIAL_WORST_S)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the browser signs in with what it holds
            logger.debug("browser sign-in: credential re-pull failed", exc_info=True)

    async def _continue(self, session_id: str, request_id: str) -> None:
        await self._answer(session_id, "Fetch.continueRequest", {"requestId": request_id})

    def _note_document(self, target_id: str, event: Mapping[str, Any]) -> None:
        """Remember what a main-frame document answer says about the tab's page: the
        host of a page it shows, or the redirect it names and the URL that named it."""
        request = event.get("request") or {}
        url = str(request.get("url") or "")
        status = event.get("responseStatusCode")
        if status is None:
            return
        if _final_document(event):
            self._shown_host[target_id] = host_of(url)
            self._redirected.pop(target_id, None)
            self._hopped.pop(target_id, None)
            self._chain.pop(target_id, None)
            self._fetch_times.pop(target_id, None)
            return
        location = _header(event, "location")
        to = _join(url, location) if location and status in _REDIRECT_STATUSES else ""
        if to:
            kept = url if len(url) <= LANDING_MAX_CHARS else ""
            method = str(request.get("method") or "GET").upper()
            self._redirected[target_id] = (digest(_as_sent(to)), kept, method)
            chain = self._chain.setdefault(target_id, [])
            if host_of(url) and host_of(url) not in chain:
                chain.append(host_of(url))
                del chain[:-_CHAIN_CAP]
        else:
            self._redirected.pop(target_id, None)

    def _followed(self, target_id: str, event: Mapping[str, Any]) -> tuple[str, str] | None:
        """``(url, method)`` of the page this bounce leaves when that page answered with
        a redirect (this answer itself, or the one this request follows), else ``None``."""
        request = event.get("request") or {}
        url = str(request.get("url") or "")
        if event.get("responseStatusCode") is not None:
            return url, str(request.get("method") or "GET").upper()
        followed = self._redirected.get(target_id)
        if followed is not None and followed[0] == digest(url):
            return followed[1], followed[2]
        return None

    def _bounce_host(self, target_id: str, event: Mapping[str, Any]) -> str:
        """The host of the page a bounce leaves: the host that answered with the
        redirect, or for a script move the tab's last page."""
        followed = self._followed(target_id, event)
        if followed is not None:
            return host_of(followed[0])
        return self._shown_host.get(target_id, "")

    def _note_sent(self, target_id: str, event: Mapping[str, Any]) -> None:
        """Keep the URL of the tab's main-frame ``fetch``/XHR off the sign-in hosts: a
        redirect of it to one is paused with the same id (``networkId``), and its sign
        starts at this page of the origin rather than at its root."""
        request_id = event.get("requestId")
        url = str((event.get("request") or {}).get("url") or "")
        if (
            not isinstance(request_id, str)
            or event.get("frameId") != target_id
            or event.get("type") not in _PAGE_REQUEST_TYPES
            or host_of(url) in self.hosts
        ):
            return
        key = (target_id, request_id)
        self._sent.pop(key, None)
        # A hop to another origin replaces the last one, so it never matches the
        # origin the sign-in URL names. One too long to keep is kept as none, never cut
        # into another URL.
        start = start_of(url, origin_of(url))
        self._sent[key] = start if len(start) <= _START_URL_CAP else ""
        while len(self._sent) > _SENT_CAP:
            del self._sent[next(iter(self._sent))]
            self._sent_dropped += 1
            if self._sent_dropped == 1:
                logger.info(
                    "browser sign-in: over %d page requests kept; the oldest start at the root",
                    _SENT_CAP,
                )

    def _start(self, target_id: str, url: str, origin: str) -> str:
        """``target.start_url``: *url* on *origin*, no query, when the caller's URL gate
        passes it; else ``""`` (the origin's root)."""
        start = start_of(url, origin)
        return start if start and self._gate_allows(target_id, start) else ""

    async def _answer(self, session_id: str, method: str, params: dict[str, Any]) -> None:
        try:
            await self.relay.send(method, params, session_id)
        except Exception:  # noqa: BLE001 - a request whose tab closed needs no answer
            logger.debug("browser sign-in: %s not answered", method, exc_info=True)

    # ── what an op sees ──

    def begin(self, target_id: str, requested_url: str) -> None:
        """An agent ``navigate`` to *requested_url* starts on *target_id*."""
        self._requested[target_id] = {host_of(requested_url)}
        self._navigating.add(target_id)
        self._pass_gate(target_id, requested_url)

    def _pass_gate(self, target_id: str, url: str) -> None:
        if self._gate_allows(target_id, url):
            self._gated.setdefault(target_id, set()).add(origin_of(url))

    def allow(self, target_id: str, requested_url: str) -> None:
        """*requested_url* is the agent's own on *target_id* (a ``tabs new`` that reuses it)."""
        self._requested.setdefault(target_id, set()).add(host_of(requested_url))
        self._pass_gate(target_id, requested_url)

    def expect_new(
        self,
        requested_url: str,
        caller_key: str = "",
        gate: Callable[[str], bool] | None = None,
    ) -> None:
        """An agent ``tabs new`` to *requested_url* by *caller_key* starts; the tab the
        gateway opens for that caller takes it."""
        self._expects[caller_key] = (host_of(requested_url), gate, requested_url)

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
        if gate is not None:
            self._gates[target_id] = gate
            self._gated.pop(target_id, None)  # the new gate judges again
        if caller_key:
            if self._callers.get(target_id, caller_key) != caller_key:
                self._gated.pop(target_id, None)  # another caller's passes are not this one's
            self._callers[target_id] = caller_key

    def take_new(self, caller_key: str = "") -> list[str]:
        """The tabs *caller_key*'s ``tabs new`` opened since the last call; its
        expectation ends. Another caller's are left to it."""
        self._expects.pop(caller_key, None)
        return self._new_tabs.pop(caller_key, [])

    def end(self, target_id: str) -> None:
        """The op on *target_id* ended (or was cut by a takeover): its signs end with it,
        so none re-opens a page the person has moved on from. A bounce a cut sign held
        goes on to the sign-in host."""
        self._requested.pop(target_id, None)
        self._navigating.discard(target_id)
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
        self, target_id: str, event: Mapping[str, Any], sign_in_url: str, ops_at: int, during: bool
    ) -> _Signed | None:
        """Ask the signer for the site this bounce leaves; what the tab needs to open
        its page again when it signed, else ``None`` (the bounce goes on)."""
        try:
            info = await self.relay.send("Target.getTargetInfo", {"targetId": target_id})
        except Exception:  # noqa: BLE001 - a tab already gone has nothing to sign
            return None
        shown = str((info.get("targetInfo") or {}).get("url") or "")
        followed = self._followed(target_id, event)
        page_url, method = followed if followed is not None else (shown, "GET")
        # The redirect's own ``Set-Cookie``: dropped with it when the sign lands.
        set_cookies = _set_cookie_pairs(event)
        origin = origin_of(page_url)
        host = host_of(origin)
        context = self.relay.context_of(target_id)
        key = (context, host)
        self._pass_gate(target_id, shown)  # the page the tab shows
        if not origin or not self._allowed(host) or self._recently_asked(key, target_id):
            return None
        gated = self._gate_allows(target_id, page_url) or origin in self._gated.get(target_id, ())
        if not gated or not await self._allowed_now(target_id, host):
            return None
        shared = self._inflight.get(key)
        # Only the tab whose bounce started the sign opens its landing: a one-time
        # value opened twice is refused by the site the second time.
        starter = shared is None
        if shared is None:
            shared = asyncio.ensure_future(
                self._audited(
                    self._sign_once(
                        target_id, key, origin, page_url, sign_in_url, set_cookies, during
                    )
                )
            )
            self._inflight[key] = shared
        self._waiters.setdefault(key, []).append(target_id)
        op = self._op_of(target_id)
        try:
            outcome = dict(await asyncio.shield(shared))
            if not starter:
                # A tab that joined the sign was asked too: its own next bounce in
                # this op goes on, as the starter's does.
                self._asked_ops.setdefault(key, {})[op] = self._asked.get(key, time.monotonic())
        except asyncio.CancelledError:
            if len(self._waiters[key]) == 1:
                shared.cancel()  # the last tab waiting on it was cut: it writes nothing
            raise
        finally:
            self._waiters[key].remove(target_id)
            if not self._waiters[key]:
                del self._waiters[key]
                if self._inflight.get(key) is shared:
                    del self._inflight[key]
        offered = str(outcome.pop("landing", "")) if starter else ""
        outcome.pop("landing", None)
        # The shared sign is no tab's: each tab is held, or not, on its own.
        if outcome["outcome"] == OUTCOME_SIGNED_IN and self._held(target_id):
            outcome = {**outcome, "outcome": OUTCOME_HELD}
        elif outcome["outcome"] == OUTCOME_HELD and not self._held(target_id):
            outcome = {**outcome, "outcome": OUTCOME_NOT_SIGNED, "reason": "other"}
        if outcome["outcome"] == OUTCOME_SIGNED_IN:
            # The shared sign was judged for the tab that started it: this tab's own
            # caller, URL gate and ceiling are read again before it is opened.
            gated = self._gate_allows(target_id, page_url) or origin in self._gated.get(
                target_id, ()
            )
            if not gated or not await self._allowed_now(target_id, host):
                outcome = {**outcome, "outcome": OUTCOME_NOT_SIGNED, "reason": "other"}
        if outcome["outcome"] != OUTCOME_SIGNED_IN:
            self._record(target_id, outcome)
            return None
        landing = self._landing_for(target_id, origin, offered)
        if landing is None and not outcome.get("count"):
            # A landing this tab may not open, from a sign that wrote no cookie: it
            # signed nothing this tab can use, so the bounce goes on.
            self._record(target_id, {**outcome, "outcome": OUTCOME_NOT_SIGNED, "reason": "other"})
            return None
        return _Signed(outcome, page_url, method, shown, origin, landing or "", ops_at, during)

    async def _after_sign(self, target_id: str, session_id: str, signed: _Signed) -> None:
        """Open the tab's page again after a sign, or say why it was not."""
        outcome = signed.outcome
        if signed.during:
            # The agent's navigate opens its page again (``sign_in.run_op``, bounded).
            outcome["during_navigate"] = True
            if signed.landing:
                outcome["landing"] = signed.landing
            self._record(target_id, outcome)
            return
        landing = signed.landing
        withdrawn = bool(landing) and self._landing_for(target_id, signed.origin, landing) is None
        if withdrawn:
            landing = ""  # the caller's gate narrowed meanwhile: the page itself instead
        if self._held(target_id):
            outcome["outcome"] = OUTCOME_HELD  # signed, but the person's page is left alone
        elif self._ops.get(target_id, 0) != signed.ops_at:
            outcome["reason"] = "moved_on"  # an op ran on the tab while it was signed
        elif withdrawn and not outcome.get("count"):
            outcome["reason"] = "nav_failed"  # a sign whose only result was that landing
        elif signed.method != "GET" and not landing:
            outcome["reason"] = "resubmit"  # a form post that bounced: a GET would drop it
        elif self.active:
            same_origin = signed.shown if origin_of(signed.shown) == signed.origin else ""
            url = landing or next(
                (
                    u
                    for u in (signed.page_url, same_origin)
                    if u and self._gate_allows(target_id, u)
                ),
                "",
            )
            try:
                if not url:
                    raise LookupError("no page the caller may open")
                # Counted before the send: the page's next bounce may come before it returns.
                last, count = self._reopens.get(target_id, (-1, 0))
                count = count + 1 if last == signed.ops_at else 1
                self._reopens[target_id] = (signed.ops_at, count)
                went = await self.relay.send("Page.navigate", {"url": url}, session_id)
                if isinstance(went, Mapping) and went.get("errorText"):
                    raise RuntimeError("the page did not load")  # as ``ops.navigate_to``
            except Exception:  # noqa: BLE001 - the cookies stand; the page is the agent's
                outcome["reason"] = "nav_failed"
        self._record(target_id, outcome)

    def _op_of(self, target_id: str) -> tuple[str, int]:
        return target_id, self._ops.get(target_id, 0)

    def _recently_asked(self, key: tuple[str, str], target_id: str) -> bool:
        """The signer was asked for *key* by *target_id*'s current op within the
        window, or by :data:`SIGNS_PER_WINDOW` tabs' ops, or the tab already had
        :data:`RENEWAL_REOPENS_MAX` renewal re-opens in that op. A site that bounces again in the
        same op (a second sign-in of its own after the first landed) goes on; the
        agent's next ``navigate`` of it, or another tab, is asked again."""
        now = time.monotonic()
        seen = {
            op: at for op, at in self._asked_ops.get(key, {}).items() if now - at < RETRY_WINDOW_S
        }
        self._asked_ops[key] = seen
        last, count = self._reopens.get(target_id, (-1, 0))
        reopened = last == self._ops.get(target_id, 0) and count >= RENEWAL_REOPENS_MAX
        return reopened or self._op_of(target_id) in seen or len(seen) >= SIGNS_PER_WINDOW

    def _landing_for(self, target_id: str, origin: str, landing: str) -> str | None:
        """The provider's *landing* when *target_id*'s caller may open it, ``""`` when
        it named none, ``None`` when it may not: an ``https`` URL on *origin*'s own host,
        a host the tab's op asked for, or the page the tab showed before it moved, never
        a sign-in host, that the caller's URL gate passes."""
        if not landing:
            return ""
        host = host_of(landing)
        own = (
            host == host_of(origin)
            or host in self._requested.get(target_id, ())
            or host == self._shown_host.get(target_id)
        )
        if (
            own
            and origin_of(landing)
            and self._allowed(host)
            and self._gate_allows(target_id, landing)
        ):
            return landing
        return None

    async def _sign_page_request(
        self, target_id: str, sign_in_url: str, during: bool, sent: str = ""
    ) -> None:
        """A main-frame ``fetch`` or XHR of *target_id*'s page went to a sign-in host:
        sign in the origin the provider's ``page_request_origin`` reads from that URL.

        The named origin must be a bare ``https://host``, not a sign-in host, and pass
        the caller's URL gate, the live settings and the ceiling. The provider gets no
        sign-in URL (``""``) and starts its own sign-in at the origin, at the page of it
        the request was redirected from (*sent*, ``target.start_url``) when that is on
        the named origin and the gate passes it. The request itself has gone on. Each
        (context, host) is asked at most once a window."""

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
        key = (self.relay.context_of(target_id), host)

        def waiting() -> bool:
            """Asked within the window, or in flight now."""
            last = max(
                self._asked.get(key, -RETRY_WINDOW_S), self._page_asked.get(key, -RETRY_WINDOW_S)
            )
            return time.monotonic() - last < RETRY_WINDOW_S or key in self._page_inflight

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
        if waiting():  # read again after the awaits
            return
        shared = asyncio.ensure_future(
            self._audited(
                self._sign_named(
                    target_id, key, origin, page_url, self._start(target_id, sent, origin)
                )
            )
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
        self, target_id: str, key: tuple[str, str], origin: str, page_url: str, start: str = ""
    ) -> dict[str, Any]:
        """The provider's work for a page request's *key*, then the same fenced write."""
        context, host = key
        self._page_asked[key] = time.monotonic()
        told = {
            "outcome": OUTCOME_NOT_SIGNED,
            "provider": credentials.provider_name(self.provider),
            "host": host,
            "via": REASON_PAGE_REQUEST,
        }
        generation = self.generation
        cookies, _landing, reason, message = await self._ask(
            context, origin, "", REASON_PAGE_REQUEST, start=start
        )
        if reason is not None:
            return {**told, "reason": reason, **({"message": message} if message else {})}

        def gated() -> bool:
            return self._gate_allows(target_id, page_url) and self._gate_allows(
                target_id, origin + "/"
            )

        may = await self._still_may(target_id, host, generation, gated)
        if self._held(target_id):  # asked after the last await: a takeover during it counts
            return {**told, "outcome": OUTCOME_HELD, "reason": None}
        if not may or not cookies:
            return {**told, "reason": "other"}
        if not await self._write(context, cookies, host):
            return {**told, "reason": "readback_missing"}
        return {**told, "outcome": OUTCOME_SIGNED_IN, "reason": None, "count": len(cookies)}

    @staticmethod
    async def _audited(sign: Awaitable[dict[str, Any]]) -> dict[str, Any]:
        """One SEL row per sign, however many tabs wait on it."""
        outcome = await sign
        _audit(outcome)
        return outcome

    async def _authorizer(
        self, key: tuple[str, str], host: str, origin: str, page_url: str, generation: int
    ) -> str | None:
        """A tab still waiting on the sign for *key*, not held, whose own caller may sign
        *origin* now (URL gate, switch, ceiling), else ``None``."""
        for tab in list(self._waiters.get(key, [])):
            if self._held(tab):
                continue

            def gated(tab: str = tab) -> bool:
                return self._gate_allows(tab, page_url) or origin in self._gated.get(tab, ())

            if await self._still_may(tab, host, generation, gated) and not self._held(tab):
                if tab in self._waiters.get(key, []):
                    return tab
        return None

    async def _still_may(
        self, target_id: str, host: str, generation: int, gated: Callable[[], bool]
    ) -> bool:
        """After the provider's wait: the switch, the ceiling, the caller's URL gate
        (*gated*) and a newer apply win over its answer. The awaited read first, then
        the flags it could have raced with."""
        allowed = await self._allowed_now(target_id, host)
        return allowed and self.active and generation == self.generation and gated()

    async def _sign_once(
        self,
        target_id: str,
        key: tuple[str, str],
        origin: str,
        page_url: str,
        sign_in_url: str,
        set_cookies: list[dict[str, str]],
        during: bool,
    ) -> dict[str, Any]:
        """The provider's work for *key*, shared by every tab waiting on it."""
        context, host = key
        told = {
            "outcome": OUTCOME_NOT_SIGNED,
            "provider": credentials.provider_name(self.provider),
            "host": host or "-",
        }
        generation = self.generation
        try:
            cookies, landing, reason, message = await self._ask(
                context, origin, sign_in_url, "navigate" if during else "renew", set_cookies
            )
            if reason is not None:
                return {**told, "reason": reason, **({"message": message} if message else {})}

            # Authorised for a tab still waiting on it, by that tab's own caller: the
            # tab that started the sign may have been cut meanwhile.
            who = await self._authorizer(key, host, origin, page_url, generation)
            # Asked after the last await, so a takeover during it counts: a sign every
            # waiting tab's person holds writes nothing.
            waiting = self._waiters.get(key, [])
            if waiting and all(self._held(t) for t in waiting):
                return {**told, "outcome": OUTCOME_HELD, "reason": None}
            if who is None:
                return {**told, "reason": "other"}
            if not cookies and not landing:
                return {**told, "reason": "other"}
            if cookies and not await self._write(context, cookies, host):
                return {**told, "reason": "readback_missing"}
        finally:
            self._asked[key] = time.monotonic()
            self._asked_ops.setdefault(key, {})[self._op_of(target_id)] = self._asked[key]
        done = {**told, "outcome": OUTCOME_SIGNED_IN, "reason": None, "count": len(cookies)}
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

    def _bare(self, target_id: str) -> bool:
        return self.relay.context_of(target_id) in getattr(self.relay, "bare_contexts", ())

    def _allowed(self, host: str) -> bool:
        """May *host* be signed at all: a host, and not a sign-in host."""
        return bool(host) and host not in self.hosts

    async def _allowed_now(self, target_id: str, host: str) -> bool:
        """:meth:`_allowed`, while the sign-in switch is on now when a reader is wired,
        and only while the governance ceiling allows browsing (the gateway's and the
        owning chat's): a sign runs outside any op's own gate."""
        return self._allowed(host) and await self._may_act(target_id)

    async def _may_act(self, target_id: str) -> bool:
        """A chat owns *target_id*, the ceiling allows browsing for it and the gateway,
        and the sign-in switch is on now when a reader is wired."""
        if target_id not in self._callers:
            return False  # no chat to judge it for: nothing is signed on its behalf
        keys = ["", self._callers[target_id]]
        if await self.browse_denied(keys):
            return False
        if self.settings_of is None:
            return not self._bare(target_id)
        try:
            now = await asyncio.to_thread(self.settings_of, self.provider)
        except Exception:  # noqa: BLE001 - settings that cannot be read allow nothing
            return False
        return bool(now.enabled) and not self._bare(target_id)

    async def _ask(
        self,
        context: str,
        origin: str,
        sign_in_url: str,
        why: str,
        set_cookies: list[dict[str, str]] | None = None,
        start: str = "",
    ) -> tuple[list[dict[str, Any]], str, str | None, str | None]:
        """The provider's answer, fenced: ``(cookies, landing, reason, message)``. The
        provider gets the site's own cookies: the context's jar plus *set_cookies*, and
        *start* as ``target.start_url``."""
        site_cookies = tuple(await self._jar_pairs(context, host_of(origin)) + (set_cookies or []))
        target = credentials.Target("kiro_chromium", self.headless, why, start)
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
        if context in getattr(self.relay, "bare_contexts", ()):
            return False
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
    refresh: Callable[[], Awaitable[Any]] | None = None,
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
    if refresh is not None:
        guard.refresh = refresh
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
    last.pop("landing", None)  # a URL: the block names hosts only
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
    "RATE_CAP",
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
