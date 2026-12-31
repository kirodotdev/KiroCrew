"""Social login via the loopback-callback (PKCE) flow — desktop / local install shapes.

Used when the browser and the gateway share a machine (or a container with the callback
port mapped to host loopback). The flow drives Kiro's own portal exactly as kiro-cli does
and exchanges the returned code at the social service:

  open  {portal}/signin?state=…&code_challenge=…&code_challenge_method=S256
                        &redirect_uri=http://localhost:<port>&redirect_from=kirocli
                        &state_ext=amp1&signin_methods=<google|github>
  callback  http://localhost:<port>/oauth/callback?login_option=<p>&code=…&state=…
  exchange  POST {service}/oauth/token  {code, code_verifier, redirect_uri}

``state_ext=amp1`` asks the portal to return its analytics device ID on the Google
and GitHub callback as ``state=<state>.<base64url(device id)>``
(:func:`split_callback_state`); a portal or browser that does not add it returns
``state`` unchanged, and the sign-in is the same either way. The organization
(external IdP) sign-in URL does not carry it.

The callback listener binds only a Cognito-allowlisted loopback port (the auth service
rejects any other redirect URI). ``redirect_uri`` sent to /oauth/token must equal the
callback URL rebuilt as ``http://localhost:<port><path>?login_option=<p>`` (kiro-cli
portal.rs handle_social_callback).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import json
import logging
import re
import secrets
import socket
import string
import urllib.parse
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TypeVar

import aiohttp
from aiohttp import web

from kiro_crew import platform_compat
from kiro_crew.auth.login.builder_id import OrganizationBlockedError
from kiro_crew.auth.login.endpoints import (
    CALLBACK_PORTS,
    USER_AGENT,
    portal_url,
    social_service_url,
)
from kiro_crew.auth.login.reach import REACH_PATH, ReachCheck
from kiro_crew.auth.store import KasToken, SocialProvider
from kiro_crew.cloud import ssm
from kiro_crew.http_proxy import resolve_proxy

logger = logging.getLogger(__name__)

_HEADERS = {"Content-Type": "application/json", "User-Agent": USER_AGENT}

_T = TypeVar("_T")

#: ``KasToken.extra`` key marking a sign-in made in the browser, which has a session of
#: its own, so a sign-out may revoke it. One made with a code has no mark: it can share
#: its session with the browser page that approved it. Renewals keep it; it is never sent.
BROWSER_SIGN_IN_EXTRA_KEY = "browser_sign_in"

# The whole time a sign-out's revoke call may take. The local sign-out is already
# done by then, so this only bounds a shell command's or a shutdown's wait for it.
REVOKE_TIMEOUT = aiohttp.ClientTimeout(total=5)

# The tab's answer once the code exchange has run. Fixed words: the exchange error
# can carry the auth service's response body, which never reaches the page.
_SIGNED_IN_PAGE = "Login complete. You can close this window and go back to Kiro Crew."
# A company or organization sign-in that lists one Kiro profile. The dashboard saves it
# after this page, unless a newer sign-in or a sign-out came first.
APPROVED_PAGE = (
    "Your company account is confirmed. You can close this window and go back to Kiro Crew "
    "to finish signing in."
)
# A company or organization sign-in that lists several Kiro profiles: approved, not stored yet.
CHOOSE_PROFILE_PAGE = (
    "Almost done. Go back to Kiro Crew and choose a Kiro profile to finish signing in."
)
# A company or organization sign-in that lists no Kiro profile: nothing is stored.
NO_PROFILE_PAGE = (
    "Sign-in not finished. Ask your administrator to give this sign-in a Kiro profile, "
    "then sign in again from Kiro Crew."
)
# A company sign-in whose profiles Kiro did not list, where the dashboard shows a code, or
# that the organization's own rule refused, where it shows why: nothing is stored.
NOT_SIGNED_IN_PAGE = "Kiro Crew couldn't sign you in. Go back to Kiro Crew to try again."
_EXCHANGE_FAILED = "Sign-in could not finish: the sign-in service did not complete it."
# What to do after a failure: Google and GitHub fall back to a code, the organization
# sign-in has none.
_USE_THE_CODE = "Go back to Kiro Crew and finish signing in with the code shown there."
_RETRY = "You can close this window and retry from Kiro Crew."
#: Where Kiro sends a person whose account it refused.
SUPPORT_URL = "https://support.aws.amazon.com/#/contacts/kiro"
_REFUSED_PAGE = (
    "Kiro couldn't sign in with this account. You can try the code in Kiro Crew. "
    f"Contact Support for help: {SUPPORT_URL}"
)
# A hit after the first outcome, and a tab of a sign-in a newer one replaced.
_FINISHED_PAGE = "This sign-in has already finished. Go back to Kiro Crew to see the result."
_REPLACED_PAGE = (
    "This sign-in was replaced by a newer one. You can close this window and finish "
    "signing in from Kiro Crew."
)
# Every page the tab lands on is titled, so the tab does not read as an untitled page.
_PAGE_HEAD = (
    "<!DOCTYPE html><html><head><meta charset='utf-8'>"
    "<meta name='color-scheme' content='light dark'><title>Kiro Crew sign-in</title>"
    "<style>body{font:16px/1.5 system-ui,sans-serif;max-width:36em;margin:3em auto;"
    "padding:0 1em}</style></head><body>"
)

# Close tasks of signed-in listeners still answering late tabs (held against GC).
_CLOSING: set[asyncio.Task[None]] = set()

# The failed page's reason for each RFC 6749 section 4.1.2.1 error code, in fixed
# words: the callback request is untrusted and error_description is developer text,
# so nothing the request carries is put on the page.
_PORTAL_ERROR_REASONS = {
    "access_denied": "the sign-in was cancelled or not approved",
    "server_error": "the sign-in service ran into a problem",
    "temporarily_unavailable": "the sign-in service is temporarily unavailable",
    **dict.fromkeys(
        ("invalid_request", "unauthorized_client", "unsupported_response_type", "invalid_scope"),
        "the sign-in service did not accept the request",
    ),
}


class PortalAuthError(Exception):
    """Loopback portal login failed."""


class AccountRefusedError(PortalAuthError):
    """The service refused the account itself and sent the person to Support.

    Distinct so the dashboard can name Support beside the code it offers.
    """


class PortalTimeoutError(PortalAuthError):
    """No callback arrived before the listener deadline.

    Distinct so the caller can degrade to the device-code flow (the browser is
    probably not on this machine) rather than report a generic failure.
    """


class PortalAddressError(PortalAuthError):
    """The browser came back with this sign-in's state to a path not listened on.

    Distinct so the caller can say so: the browser did reach this machine.
    """


def generate_code_verifier() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")


def generate_code_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def generate_state(n: int = 10) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(n))


class _HeldListener(socket.socket):
    """The IPv4 listener, holding ``[::1]`` at its port until it closes."""

    _hold: socket.socket | None = None

    def close(self) -> None:
        hold, self._hold = self._hold, None
        if hold is not None:
            hold.close()
        super().close()


def bind_allowed_port() -> tuple[socket.socket, int]:
    """Bind the first free Cognito-allowlisted loopback port (kiro-cli bind_allowed_port).

    The redirect says ``localhost``, which a browser may try on ``[::1]`` first, so
    ``[::1]`` at the same port is held (bound, never listening) for the listener's
    life: a port whose ``[::1]`` is taken is skipped, and a host without IPv6
    loopback holds nothing.
    """
    last_err: OSError | None = None
    for port in CALLBACK_PORTS:
        sock = _HeldListener(socket.AF_INET, socket.SOCK_STREAM)
        if platform_compat.IS_POSIX:
            # Lets a restart rebind through TIME_WAIT; a live listener still refuses it.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        elif hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            # On Windows two listeners that both set SO_REUSEADDR share one address, so the
            # browser's callback can reach either. SO_EXCLUSIVEADDRUSE makes a held port fail
            # the bind, and the loop moves on to the next allowlisted port.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind(("127.0.0.1", port))
            sock._hold = ssm.hold_loopback_port(sock.getsockname()[1])
            # Listen immediately: the browser can be redirected back before the
            # serving task has started, and a bound-but-not-listening socket
            # refuses that connection instead of queueing it in the backlog.
            sock.listen(8)
            return sock, port
        except OSError as err:
            last_err = err
            sock.close()
    raise PortalAuthError(f"all callback ports in use; last error: {last_err}")


def build_auth_url(
    port: int,
    state: str,
    challenge: str,
    *,
    signin_methods: str = "",
    external_idp: Mapping[str, str] | None = None,
    ask_device_id: bool = True,
) -> str:
    """The portal ``/signin`` URL for this listener.

    *signin_methods* narrows the choices the portal offers (``google`` or ``github``
    for that button, ``external_idp`` for the organization sign-in). *external_idp*
    adds the portal's optional lookup hints (``external_idp_domain``,
    ``external_idp_start_url``, ``external_idp_region``); only those keys are sent,
    and only when non-empty. *ask_device_id* adds the
    ``state_ext`` opt-in; it is for the Google and GitHub sign-in only, and the
    organization sign-in passes False (its callback never carries a device ID).
    """
    redirect_base = f"http://localhost:{port}"
    url = (
        f"{portal_url()}/signin"
        f"?state={state}"
        f"&code_challenge={challenge}"
        f"&code_challenge_method=S256"
        f"&redirect_uri={urllib.parse.quote(redirect_base, safe='')}"
        f"&redirect_from=kirocli"
    )
    if ask_device_id:
        url += f"&state_ext={STATE_EXT_OPT_IN}"
    extra: dict[str, str] = {}
    if signin_methods:
        extra["signin_methods"] = signin_methods
    for key in EXTERNAL_IDP_HINT_KEYS:
        value = (external_idp or {}).get(key, "")
        if value:
            extra[key] = value
    if extra:
        url += "&" + urllib.parse.urlencode(extra)
    return url


#: The opt-in asking the portal to add its analytics device ID to the callback
#: ``state`` (``<state>.<base64url(device id)>``), the value kiro-cli sends.
STATE_EXT_OPT_IN = "amp1"

#: A device ID suffix is base64url text, padding optional; anything else is ignored.
_DEVICE_ID_SUFFIX_RE = re.compile(r"[A-Za-z0-9_-]{1,400}={0,2}")
#: The decoded device ID: printable ASCII with no space, at most 256 characters.
_DEVICE_ID_RE = re.compile(r"[\x21-\x7e]{1,256}")


def split_callback_state(returned: str) -> tuple[str, str | None]:
    """Split a callback ``state`` into the part to check and the portal's device ID.

    The split is at the LAST ``.``. The first part is what the caller compares with
    the state it sent, by strict equality as before, so the suffix never loosens
    that check: ``<other>.<anything>`` still fails it. The second part is decoded as
    ``base64url(device id)``. A ``state`` with no ``.`` comes back whole. A suffix
    that is empty, not base64url, not UTF-8 or not a plain printable id gives
    ``None``: the device ID is dropped and the sign-in goes on as it would without
    one. A ``state`` with nothing before the ``.`` also comes back whole, so it
    reads as another sign-in's state, as it did before the opt-in. The device ID
    is only returned, never logged or stored.
    """
    base, dot, suffix = returned.rpartition(".")
    if not dot or not base:
        return returned, None
    return base, _decode_device_id(suffix)


def _decode_device_id(suffix: str) -> str | None:
    if not _DEVICE_ID_SUFFIX_RE.fullmatch(suffix):
        return None
    try:
        raw = base64.urlsafe_b64decode(suffix + "=" * (-len(suffix) % 4))
        device_id = raw.decode("utf-8")
    except ValueError:  # binascii.Error and UnicodeDecodeError are both ValueErrors
        return None
    return device_id if _DEVICE_ID_RE.fullmatch(device_id) else None


#: The portal's optional organization-lookup hints for the external_idp sign-in.
EXTERNAL_IDP_HINT_KEYS = ("external_idp_domain", "external_idp_start_url", "external_idp_region")

#: ``login_option`` value of the portal's external_idp hand-off leg.
EXTERNAL_IDP_LOGIN_OPTION = "external_idp"

#: Callback path the customer IdP redirects back to with the authorization code.
IDP_CALLBACK_PATH = "/oauth/callback"

#: ``login_option`` values of an AWS sign-in the Kiro page leaves to the client: Builder
#: ID and IAM Identity Center. Their callback carries no code, only the choice and, for
#: Identity Center, the start URL (``issuer_url``) and maybe its Region (``idc_region``).
AWS_LOGIN_OPTIONS = frozenset({"builderid", "awsidc", "internal"})

#: Answers the portal's external_idp leg: given its query, return the IdP
#: authorization URL to redirect the browser to and the ``state`` that URL carries.
IdpHandoff = Callable[[Mapping[str, str]], Awaitable[tuple[str, str]]]


#: Query keys naming the choice a hand-off leg carries. The dashboard's "open the
#: sign-in page again" replays the same leg; a leg naming another start URL or Region
#: (another company picked on the reopened page) is not that replay.
_HANDOFF_CHOICE_KEYS = ("login_option", "issuer_url", "idc_region", "external_idp_region")


def _choice_of(query: Mapping[str, str]) -> tuple[str, ...]:
    return tuple(query.get(key, "") for key in _HANDOFF_CHOICE_KEYS)


def _page(text: str, status: int = 200) -> web.Response:
    """The tab's answer: *text* on the titled sign-in page."""
    body = f"{_PAGE_HEAD}<p>{html.escape(text)}</p></body></html>"
    return web.Response(status=status, text=body, content_type="text/html")


def _failed_page(reason: str) -> web.Response:
    failed = f"Login failed: {reason}." if reason else "Login failed."
    return _page(f"{failed} {_RETRY}")


def _stray() -> web.Response:
    """The answer to a hit that carries no sign-in's state."""
    return web.Response(status=404, text="Not found.", content_type="text/plain")


def rebuild_redirect_uri(port: int, callback_path: str, login_option: str) -> str:
    """Reproduce the redirect_uri kiro-cli sends to /oauth/token (must match exactly)."""
    return (
        f"http://localhost:{port}{callback_path}"
        f"?login_option={urllib.parse.quote(login_option, safe='')}"
    )


def _names_support(body: str) -> bool:
    """Whether a refused exchange's message sends the person to Support.

    Other 401s (a used code, paused sign-ups) carry no such link.
    """
    try:
        data = json.loads(body)
    except ValueError:
        return False
    message = data.get("message") if isinstance(data, dict) else None
    return isinstance(message, str) and SUPPORT_URL in message


async def exchange_code(
    provider: SocialProvider,
    code: str,
    code_verifier: str,
    redirect_uri: str,
    *,
    session: aiohttp.ClientSession,
) -> KasToken:
    """Exchange the authorization code for a token at {service}/oauth/token."""
    url = f"{social_service_url()}/oauth/token"
    payload = {"code": code, "code_verifier": code_verifier, "redirect_uri": redirect_uri}
    async with session.post(url, json=payload, headers=_HEADERS, proxy=resolve_proxy(url)) as resp:
        if resp.status != 200:
            body = await resp.text()
            if resp.status == 401 and _names_support(body):
                raise AccountRefusedError(f"account refused: HTTP {resp.status} {body}")
            raise PortalAuthError(f"token exchange failed: HTTP {resp.status} {body}")
        try:
            data = await resp.json(content_type=None)
        except (aiohttp.ClientError, ValueError) as err:
            raise PortalAuthError("token exchange returned an undecodable body") from err
    if not isinstance(data, dict):
        raise PortalAuthError("token exchange returned a non-object body")

    access_token = data.get("accessToken")
    if not isinstance(access_token, str) or not access_token:
        raise PortalAuthError("token exchange returned no access token")
    profile_arn = data.get("profileArn")
    if not profile_arn:
        raise PortalAuthError("token exchange returned no profile ARN")
    try:
        expires_in = int(data.get("expiresIn") or 3600)
    except (TypeError, ValueError) as err:
        raise PortalAuthError("token exchange returned a non-numeric expiry") from err
    return KasToken(
        access_token=access_token,
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in),
        provider=provider.value,
        identity="social",
        refresh_token=data.get("refreshToken"),
        profile_arn=profile_arn,
        extra={BROWSER_SIGN_IN_EXTRA_KEY: True},
    )


async def revoke_sign_in(session: aiohttp.ClientSession, refresh_token: str) -> None:
    """Ask the sign-in service to revoke a signed-out browser sign-in.

    Best effort: the local sign-out is done, so a failure is only logged, and
    never with the token.
    """
    url = f"{social_service_url()}/logout"
    try:
        # Off the loop: on Windows it reads the registry.
        proxy = await asyncio.to_thread(resolve_proxy, url)
        async with session.post(
            url,
            json={"refreshToken": refresh_token},
            headers=_HEADERS,
            proxy=proxy,
            timeout=REVOKE_TIMEOUT,
            allow_redirects=False,  # the token goes to this host only
        ) as resp:
            if not 200 <= resp.status < 300:
                logger.warning("sign-out revoke answered HTTP %s", resp.status)
    except Exception as err:  # noqa: BLE001 - signed out already, whatever failed
        logger.warning("sign-out revoke failed: %s", type(err).__name__)


@dataclass(frozen=True)
class SocialSignIn:
    """A Google or GitHub sign-in in the browser, through Kiro's own page."""

    provider: SocialProvider

    def auth_url(self, port: int, state: str, challenge: str) -> str:
        # This sign-in is built for Google and GitHub; offer the one clicked.
        return build_auth_url(port, state, challenge, signin_methods=self.provider.value.lower())

    async def exchange(
        self,
        callback: Mapping[str, str],
        verifier: str,
        port: int,
        *,
        session: aiohttp.ClientSession,
    ) -> KasToken:
        option = callback["login_option"]
        # The page is asked to offer only the clicked provider, but the sign-in
        # happens there. Trust the callback's login_option so the stored provider
        # matches the account.
        chosen = next(
            (p for p in SocialProvider if p.value.lower() == option.lower()), self.provider
        )
        redirect_uri = rebuild_redirect_uri(port, callback["path"], option)
        return await exchange_code(
            chosen, callback["code"], verifier, redirect_uri, session=session
        )


async def wait_for_callback(
    sock: socket.socket,
    port: int,
    expected_state: str,
    finish: Callable[[dict], Awaitable[_T]],
    timeout_secs: float = 600,
    *,
    on_idp_handoff: IdpHandoff | None = None,
    on_aws_choice: IdpHandoff | None = None,
    signed_in_page: Callable[[_T], str] | None = None,
    reach: ReachCheck | None = None,
) -> _T:
    """Serve the pre-bound loopback socket until the portal redirects back, then finish.

    Accepts GET on ``/oauth/callback`` or ``/signin/callback`` (kiro-cli honours
    both) and hands ``{login_option, code, state, path, amplitude_device_id}`` to
    ``finish``, the token exchange, returning what it returns. A portal ``state``
    may carry the device ID suffix the ``state_ext`` opt-in asks for: every check
    against *expected_state* compares the part before it
    (:func:`split_callback_state`), and the decoded device ID, or None, is
    ``amplitude_device_id``. It is always None on the organization sign-in, whose
    code arrives on the IdP's own ``state``. The tab's reply waits for ``finish``, so
    it says "Login complete" only once the exchange has succeeded, and names a
    failure when it raises. ``finish`` runs as its own task, so a tab closed early
    does not stop it. Any other GET path carrying this sign-in's state fails the
    sign-in at once. Raises PortalAuthError on a portal-reported error, a callback
    with no code, or timeout, and whatever ``finish`` raises. A callback carrying
    no state or another sign-in's (the CSRF check) is answered and changes nothing:
    any page in the browser can send one. ``timeout_secs`` bounds the wait for the
    callback; ``finish`` brings its own bound. The socket is taken over by aiohttp and closed with the
    listener: at once on a failure, timeout or cancel; after a sign-in at the
    deadline, or sooner by :func:`close_finished_listeners`, so a second tab of
    this sign-in still gets a page.

    With *on_idp_handoff* the listener runs the two-leg organization sign-in. The
    first hit carrying this sign-in's state must be the portal's
    ``login_option=external_idp`` leg (no code); it is answered with a 302 to the
    URL *on_idp_handoff* returns, and from then on only the state that URL carries
    completes the sign-in. The second hit is the customer IdP's redirect with the
    code, handed to ``finish`` with ``login_option`` ``external_idp`` and ``path``
    :data:`IDP_CALLBACK_PATH`. A code before the hand-off fails the sign-in. The
    hand-off leg again with this sign-in's own state and the same choice (the
    dashboard's "open the sign-in page again" replays the first portal URL) gets the
    same 302 and changes nothing, nor does any other hit with that state after the
    hand-off: a leg naming another login option, start URL or Region is never sent
    to the first one's page. A hand-off still running when the listener stops
    (cancel, deadline) is stopped with it.

    With *on_aws_choice* a first hit carrying this sign-in's state, no code and a
    ``login_option`` in :data:`AWS_LOGIN_OPTIONS` (the Kiro page's Continue for an
    AWS session) is handed off the same way, to the AWS sign-in page
    *on_aws_choice* returns, on either listener. The AWS redirect's code is then
    handed to ``finish`` with that ``login_option`` and ``path``
    :data:`IDP_CALLBACK_PATH`.

    *signed_in_page* picks the tab's words from what ``finish`` returned, for a
    sign-in that listed its Kiro profiles; without it, or when it
    answers ``""``, they are "Login complete".

    *reach* answers the dashboard's question whether the browser gets here.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_secs
    # Resolves to the running exchange once a valid callback arrives.
    result: asyncio.Future[asyncio.Future[_T]] = loop.create_future()
    reason = ""
    # The organization sign-in's hand-off: once it ran, only the IdP's state completes.
    expected = expected_state
    handed_off = False
    handoff_redirect = ""
    # The login_option of the leg that was handed off, and the choice a replay must repeat.
    handoff_option = ""
    handoff_choice: tuple[str, ...] = ()
    # The hand-off running for a hit, stopped with the listener (Cancel or the deadline).
    handing: asyncio.Future[tuple[str, str]] | None = None
    # Serialises the callback decision: the hand-off awaits discovery, and a second
    # hit must not read the state or the hand-off while the first is still deciding.
    serial = asyncio.Lock()

    def _after_failure() -> str:
        # A code is offered only for the sign-in the person started: a Google code
        # does not finish an AWS account picked on the Kiro page.
        return _RETRY if on_idp_handoff is not None or handed_off else _USE_THE_CODE

    async def _exchange_page(exchange: asyncio.Future[_T]) -> web.Response:
        after_failure = _after_failure()
        try:
            await asyncio.shield(exchange)
        except asyncio.CancelledError:
            if not exchange.cancelled():
                raise
            text = f"{_EXCHANGE_FAILED} {after_failure}"
        except AccountRefusedError:
            text = _REFUSED_PAGE
        except OrganizationBlockedError:
            text = NOT_SIGNED_IN_PAGE
        except Exception:  # noqa: BLE001 - the caller reports the error itself
            text = f"{_EXCHANGE_FAILED} {after_failure}"
        else:
            chosen = signed_in_page(exchange.result()) if signed_in_page else ""
            text = chosen or _SIGNED_IN_PAGE
        return _page(text)

    def _matches(state: str, wanted: str) -> bool:
        return hmac.compare_digest(state.encode(), wanted.encode())

    async def _decide(request: web.Request) -> web.Response | None:
        """Settle *result* for one hit, or answer it without settling (a page or a 302).

        None means *result* was settled here and the caller answers from it.
        """
        nonlocal reason, expected, handed_off, handoff_redirect, handoff_option
        # First terminal outcome wins; a later hit (a refresh, a second tab) is told so.
        if result.done():
            return _page(_FINISHED_PAGE)
        query = request.query
        raw_state = query.get("state", "")
        # The portal's state may end in the device ID suffix; only the part before
        # it is compared with the state this sign-in sent.
        portal_state, device_id = split_callback_state(raw_state)
        if (
            handed_off
            and portal_state
            and _matches(portal_state, expected_state)
            and not query.get("code")
            and _choice_of(query) == handoff_choice
        ):
            raise web.HTTPFound(handoff_redirect)
        # After the hand-off only the IdP's own state completes, and it is matched
        # whole: the suffix is the portal's, and the IdP never adds one.
        state = raw_state if handed_off else portal_state
        if not state:
            # Not proven to be this sign-in's: a refusal is only said in the tab.
            told = _PORTAL_ERROR_REASONS.get(query.get("error", ""), "")
            return _failed_page(told) if query.get("error") else _stray()
        if not _matches(state, expected):
            # An older sign-in's tab, back on this reused port: its code is never
            # exchanged, and this sign-in keeps waiting for its own tab.
            return _page(_REPLACED_PAGE)
        error = query.get("error")
        option = query.get("login_option", "")
        if error:
            reason = _PORTAL_ERROR_REASONS.get(error, "")
            result.set_exception(PortalAuthError(f"portal returned error: {error[:200]}"))
        elif (
            on_aws_choice is not None
            and not handed_off
            and not query.get("code")
            and option in AWS_LOGIN_OPTIONS
        ):
            # The AWS side's own words already say what failed.
            return await _hand_off(on_aws_choice, query, option, "")
        elif on_idp_handoff is not None and not handed_off:
            if query.get("code") or option != EXTERNAL_IDP_LOGIN_OPTION:
                result.set_exception(
                    PortalAuthError("portal callback was not the organization sign-in hand-off")
                )
                return None
            return await _hand_off(
                on_idp_handoff, query, option, "organization sign-in hand-off failed: "
            )
        elif not query.get("code"):
            result.set_exception(PortalAuthError("portal callback carried no code"))
        else:
            callback = {
                "login_option": handoff_option if handed_off else option,
                "code": query["code"],
                "state": state,
                "path": IDP_CALLBACK_PATH if handed_off else request.path,
                # Held in memory for the caller only: never logged or persisted here.
                "amplitude_device_id": None if handed_off else device_id,
            }
            result.set_result(asyncio.ensure_future(finish(callback)))
        return None

    async def _hand_off(
        handler: IdpHandoff, query: Mapping[str, str], option: str, prefix: str
    ) -> web.Response | None:
        """Send the tab on to the page *handler* names; from then on only its state finishes."""
        nonlocal expected, handed_off, handoff_redirect, handoff_option, handoff_choice, handing
        handing = asyncio.ensure_future(handler(query))
        try:
            redirect_url, next_state = await handing
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if not handing.cancelled() or (task is not None and task.cancelling()):
                raise
            return _page(_FINISHED_PAGE)
        except Exception as err:  # noqa: BLE001 - every hand-off failure ends the login
            handoff_error: Exception | None = err
        else:
            handoff_error = None
        if result.done():
            # The listener timed out or was cancelled while the hand-off ran.
            return _page(_FINISHED_PAGE)
        if isinstance(handoff_error, OrganizationBlockedError):
            # Kept as it is, so the dashboard says the organization's rule refused it.
            result.set_exception(handoff_error)
            return _page(NOT_SIGNED_IN_PAGE)
        if handoff_error is not None:
            result.set_exception(PortalAuthError(f"{prefix}{handoff_error}"))
            return None
        handed_off = True
        expected = next_state
        handoff_redirect = redirect_url
        handoff_option = option
        handoff_choice = _choice_of(query)
        raise web.HTTPFound(redirect_url)

    async def _handle(request: web.Request) -> web.Response:
        async with serial:
            page = await _decide(request)
        if page is not None:
            return page
        if result.exception() is None:
            return await _exchange_page(result.result())
        return _failed_page(reason)

    async def _unexpected_path(request: web.Request) -> web.Response:
        # The token exchange must echo the exact redirect path, so a near-miss
        # (trailing slash, letter case) cannot be accepted. When the hit carries
        # this sign-in's state it is the portal's redirect, so fail now instead of
        # leaving the dashboard to wait out the timeout. Stray hits without the
        # state (favicon, a port probe) only get the page and change nothing.
        state, _ = split_callback_state(request.query.get("state", ""))
        if not hmac.compare_digest(state.encode(), expected_state.encode()):
            return _stray()
        if not result.done():
            result.set_exception(
                PortalAddressError(
                    f"the sign-in page sent the browser back to {request.path!r}, "
                    "which is not a callback address this computer listens on"
                )
            )
        return _page(
            "Sign-in could not finish here: the browser came back to an address this "
            f"computer does not handle. {_after_failure()}",
            status=404,
        )

    app = web.Application()
    app.router.add_get("/oauth/callback", _handle)
    app.router.add_get("/signin/callback", _handle)
    if reach is not None:
        app.router.add_get(REACH_PATH, reach.handle)
    app.router.add_get("/{tail:.*}", _unexpected_path)
    # No access log: a callback's query carries the code, the state and the
    # portal's device ID, none of which may reach a log file.
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.SockSite(runner, sock)
    await site.start()
    logger.debug("waiting for portal callback on loopback port %d", port)
    exchange: asyncio.Future[_T] | None = None
    signed_in = False
    try:
        try:
            exchange = await asyncio.wait_for(asyncio.shield(result), timeout=timeout_secs)
        except asyncio.TimeoutError:
            raise PortalTimeoutError(
                f"timed out after {timeout_secs:.0f}s waiting for the portal callback"
            ) from None
        finished = await exchange
        signed_in = True
        return finished
    finally:
        if not result.done():
            # A callback landing during shutdown then starts no exchange.
            result.cancel()
        elif exchange is None and not result.cancelled() and result.exception() is None:
            exchange = result.result()
        if exchange is not None:
            # A sign-in abandoned mid-exchange stops it; a no-op once it finished.
            exchange.cancel()
        if handing is not None:
            # Nor does an abandoned hand-off go on to register a client; the tab is told.
            handing.cancel()
        if signed_in:
            _close_later(runner, deadline - loop.time())
        else:
            # Waits for the in-flight tab reply, so the page the exchange chose goes out.
            await runner.cleanup()


def _close_later(runner: web.AppRunner, delay: float) -> None:
    """Close a signed-in listener ``delay`` seconds from now, off the caller's path."""

    async def _close() -> None:
        try:
            await asyncio.sleep(delay)
        finally:
            await runner.cleanup()

    # Eager: it is inside its ``try`` before anyone can cancel it, so the close runs.
    task = asyncio.eager_task_factory(asyncio.get_running_loop(), _close())
    _CLOSING.add(task)
    task.add_done_callback(_CLOSING.discard)


async def close_finished_listeners() -> None:
    """Close every signed-in listener still answering late tabs, and wait until closed."""
    tasks = list(_CLOSING)
    for task in tasks:
        # A second cancel would interrupt the cleanup a first one started.
        if not task.cancelling():
            task.cancel()
    if tasks:
        await asyncio.wait(tasks)
