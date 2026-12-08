"""The local grant ``kirocrew mcp serve`` signs in with, held in this process's memory.

The server asks for a grant on ``GET /oauth/authorize`` (``routes/local_authorization``)
for :data:`SCOPES` and the Bots named with ``--bot``: PKCE S256, a loopback
``redirect_uri`` it never opens, and ``Accept: application/json``. While the owner has
not answered, the gateway answers ``202`` with the request's id and code, and the tool
answers name the ``kirocrew grants approve`` command that answers it. A thread asks
again every ``interval`` seconds until the gateway redirects, takes the one-time code
from the redirect's ``Location`` without following it, and exchanges it on
``POST /oauth/token``.

The access token lasts 5 minutes. It is refreshed before a request once it is about to
end, and once more after a ``401 invalid_token``. The refresh token rotates on each use,
and a rotated-out one sent again revokes the grant, so one lock makes each refresh, and
a token another request refreshed already is not refreshed again. Only an answer that
says the grant is gone (``invalid_grant``, a 401 or a 403) ends it: after a 5xx, a refused
connection or an unreadable answer, the next call refreshes again. Nothing is kept on
disk: the server gives the grant up at exit (``POST /oauth/revoke``), and its next run
asks for a new one.

Every request goes over loopback TCP to a peer proven to be this install's gateway
(``cli_server_peer.gateway_tcp_urlopen``): the gateway serves the OAuth routes and an app
credential only to a loopback address, so its unix socket is not an option.
"""

from __future__ import annotations

import http.client
import io
import json
import shlex
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Sequence

from kiro_crew import platform_compat
from kiro_crew.auth.login.portal import generate_code_challenge, generate_code_verifier
from kiro_crew.cli_server_peer import _CLI_LOOPBACK, _GatewayPeerRefused, gateway_tcp_urlopen
from kiro_crew.config.paths import CONFIG_DIR_NAME, config_dir
from kiro_crew.kiro_cli_bundle import powershell_single_quoted
from kiro_crew.loopback_http import deadline_expired, http_error_reason

#: What the grant holds: chatting with the Bots it names, running their turns, and
#: reading the conversations it started.
SCOPES: Final = ("bots:chat", "responses:write", "conversations:read")
CLIENT_ID: Final = "kirocrew-mcp-serve"
CLIENT_NAME: Final = "kirocrew mcp serve"
#: Never opened: the code is read from the ``Location`` of the gateway's redirect, which
#: is not followed. ``local_authorization`` takes only a loopback address with a port.
REDIRECT_URI: Final = "http://127.0.0.1:1/kirocrew-mcp-serve"
#: The socket timeout of an OAuth request: the gateway answers each one at once.
REQUEST_TIMEOUT_SECS: Final = 60.0
#: Shutdown gives an in-flight code exchange and its revoke request a short bounded turn.
SHUTDOWN_TIMEOUT_SECS: Final = 1.0
#: How long the thread asks again: past the 10 minutes a request waits for the owner
#: (``local_authorization.REQUEST_TTL_SECS``), after which the gateway refuses it.
ASK_FOR_SECS: Final = 660.0
#: An access token this close to its end is refreshed before a request, so that it does
#: not end on the way.
REFRESH_EARLY_SECS: Final = 30.0
#: The audit operation of the peer proof.
_OPERATION: Final = "mcp_serve_grant"
_REDIRECTS: Final = frozenset({301, 302, 303, 307, 308})
#: A refusal body is a short JSON object; more than this is not read.
_REFUSAL_BYTES: Final = 16 * 1024
#: The statuses that end a grant or a request whatever the error code says.
_GONE_STATUSES: Final = frozenset({401, 403})
#: aiohttp's default HTTP request-line limit. Polling adds a request id, so the initial
#: authorize request reserves 64 characters for its value before sending anything.
_MAX_REQUEST_LINE_BYTES: Final = 8_190
_POLL_REQUEST_ID_CHARS: Final = 64


class Refused(Exception):
    """A request the gateway refused or could not take; the text says why.

    *code* is the gateway's error code, for example ``slow_down``. It is empty when no
    answer came: Kiro Crew is not running, or the connection was lost. *gone* is true
    only for an answer that says the grant or the request is gone; after any other
    failure the caller asks again.
    """

    def __init__(self, text: str, code: str = "", *, gone: bool = False) -> None:
        super().__init__(text)
        self.code = code
        self.gone = gone


class Waiting(Refused):
    """The owner has not answered this server's grant request; the text says how to.

    *asked_now* is true for the call that sent the request.
    """

    def __init__(self, text: str, *, asked_now: bool) -> None:
        super().__init__(text)
        self.asked_now = asked_now


def lost(exc: BaseException) -> str:
    """What to say when the connection broke while an answer was being read."""
    return f"the connection to Kiro Crew was lost ({type(exc).__name__})"


def open_on_gateway(req: urllib.request.Request, port: int, timeout: float, operation: str) -> Any:
    """Open *req* over loopback TCP, written only to a peer proven to be this install's
    gateway.

    An ``HTTPError`` (a refusal, or a redirect, which is not followed) is raised as it
    is. Any other failure is a :class:`Refused` that says what happened.
    """
    try:
        return gateway_tcp_urlopen(req, port, timeout, operation=operation)
    except urllib.error.HTTPError:
        raise
    except _GatewayPeerRefused as exc:
        raise Refused(
            f"the process on port {port} could not be proven to be Kiro Crew: {exc}"
        ) from None
    except (urllib.error.URLError, OSError) as exc:
        if deadline_expired(exc):
            raise Refused(
                f"Kiro Crew on port {port} did not answer within {timeout:g} s. "
                "Try again in a moment."
            ) from None
        raise Refused(
            f"Kiro Crew is not running on port {port}. Start it with `kirocrew gateway`, "
            "then try again."
        ) from None


def read_refusal(exc: urllib.error.HTTPError) -> tuple[str, str]:
    """The error code of the refusal *exc* and the gateway's reason; *exc* is closed.

    A Crew API refusal nests both (``error.code`` and ``error.message``), as
    ``http_error_reason`` reads it. An OAuth refusal is flat: ``error`` is the code and
    ``error_description`` the reason (RFC 6749 section 5.2).
    """
    try:
        raw = exc.read(_REFUSAL_BYTES)
    except (OSError, http.client.HTTPException):
        raw = b""
    finally:
        exc.close()
    code = ""
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    if isinstance(body, dict):
        error = body.get("error")
        found = error.get("code") if isinstance(error, dict) else error
        code = found if isinstance(found, str) else ""
        if isinstance(body.get("error_description"), str):
            raw = json.dumps({"error": body["error_description"]}).encode()
    again = urllib.error.HTTPError(exc.url, exc.code, exc.msg, exc.headers, io.BytesIO(raw))
    try:
        return code, http_error_reason(again) or f"HTTP {exc.code}"
    finally:
        again.close()


def _refusal(exc: urllib.error.HTTPError, gone_code: str) -> Refused:
    """The refusal *exc* as a :class:`Refused`, which says the grant or the request is
    gone only for a 401, a 403 or the OAuth error *gone_code*. A 5xx or any other
    answer may pass, so the caller asks again."""
    code, reason = read_refusal(exc)
    gone = exc.code in _GONE_STATUSES or code == gone_code
    return Refused(reason, code or "refused", gone=gone)


@dataclass(frozen=True)
class _Request:
    """A grant request the owner has not answered yet."""

    request_id: str
    user_code: str
    #: The seconds the gateway asks a client to wait between two asks.
    interval: float
    #: The query the request was sent with: asking again repeats it.
    query: str
    verifier: str
    state: str


class LocalGrant:
    """The grant of one server process: asked for at its first call, held in memory."""

    def __init__(self, port: int, bots: Sequence[str]) -> None:
        self._port = port
        self._bots = tuple(bots)
        self._lock = threading.Lock()
        self._request: _Request | None = None
        self._poller: threading.Thread | None = None
        #: Why no grant comes: the owner denied it, or it ended. A new run asks again.
        self._ended = ""
        self._access = ""
        self._refresh = ""
        self._access_ends = 0.0
        self._stop = threading.Event()

    @property
    def granted(self) -> bool:
        """Whether the owner approved this server and its grant has not ended."""
        with self._lock:
            return bool(self._access)

    def bearer(self) -> str:
        """An access token to send now.

        Raises :class:`Waiting` while the owner has not answered, after sending the
        request when none waits, and :class:`Refused` when no grant comes.
        """
        with self._lock:
            if self._access:
                if time.monotonic() < self._access_ends - REFRESH_EARLY_SECS:
                    return self._access
                return self._refresh_now()
            if self._ended:
                raise Refused(self._ended)
            asked_now = self._request is None
            if self._request is None:
                self._request = self._ask()
                self._poller = threading.Thread(
                    target=self._wait_for_answer,
                    args=(self._request,),
                    name="mcp-serve-grant",
                    daemon=True,
                )
                self._poller.start()
            raise Waiting(self._how_to_approve(self._request), asked_now=asked_now)

    def refreshed(self, stale: str) -> str:
        """A new access token after the gateway refused *stale* as ``invalid_token``.

        A token another request refreshed already is given as it is: the refresh token
        it replaced would revoke the grant if it were sent again.
        """
        with self._lock:
            if not self._access:
                raise Refused(self._ended or "this server holds no grant")
            if self._access != stale:
                return self._access
            return self._refresh_now()

    def revoke(self) -> None:
        """Give the grant up and stop asking for one: the server is exiting."""
        self._stop.set()
        poller = self._poller
        if poller is not None and poller is not threading.current_thread():
            # A code exchange in flight gets this long to bring its tokens here. One
            # that ends later gives its refresh token back in _answered, as long as
            # the process still runs.
            poller.join(SHUTDOWN_TIMEOUT_SECS)
        with self._lock:
            token, self._access, self._refresh = self._refresh, "", ""
            self._ended = "this server has stopped"
        if token:
            self._revoke_token(token)

    def _revoke_token(self, token: str) -> None:
        """Give *token* back within the shutdown request bound."""
        try:
            with self._post(
                "/oauth/revoke",
                {"token": token, "client_id": CLIENT_ID},
                SHUTDOWN_TIMEOUT_SECS,
            ):
                pass
        except urllib.error.HTTPError as exc:
            exc.close()
        except (Refused, OSError, http.client.HTTPException):
            # shortcut: a grant not given up here ends once its refresh token goes unused
            # for 24 h (local_authorization.REFRESH_IDLE_SECS); until then the owner
            # revokes it with `kirocrew grants revoke`.
            pass

    def _how_to_approve(self, request: _Request) -> str:
        """How the owner approves *request*, in words a client can show the person.

        On Windows the words are for PowerShell, the shell docs/guides/windows-install.md
        uses: it quotes its own way and takes no inline assignment.
        """
        windows = platform_compat.IS_WINDOWS
        quote = powershell_single_quoted if windows else shlex.quote
        command = " ".join(
            [
                f"kirocrew grants --port {self._port} approve {request.request_id}",
                *(f"--scope {scope}" for scope in SCOPES),
                *(quote(f"--bot={bot}") for bot in self._bots),
            ]
        )
        home = config_dir()
        if home.resolve() != (Path.home() / CONFIG_DIR_NAME).resolve():
            # `kirocrew grants` reads the gateway's secret from its own data home, so in
            # a plain terminal it would look in the default one.
            if windows:
                command = f"$env:KIROCREW_HOME = {quote(str(home))}\n{command}"
            else:
                command = f"KIROCREW_HOME={quote(str(home))} {command}"
        shell = "PowerShell" if windows else "a terminal"
        return (
            "the owner of this Kiro Crew has not approved this server yet, so nothing was "
            f"sent to a Bot. To approve it, run this in {shell} on this computer and type "
            f"the code {request.user_code} when it asks:\n\n{command}\n\n"
            "Then call the tool again. The request waits 10 minutes."
        )

    def _ask(self) -> _Request:
        """Send a new grant request; the caller holds the lock."""
        verifier, state = generate_code_verifier(), generate_code_verifier()
        query = urllib.parse.urlencode(
            [
                ("response_type", "code"),
                ("client_id", CLIENT_ID),
                ("client_name", CLIENT_NAME),
                ("redirect_uri", REDIRECT_URI),
                ("scope", " ".join(SCOPES)),
                ("state", state),
                ("code_challenge", generate_code_challenge(verifier)),
                ("code_challenge_method", "S256"),
                *(("bots", bot) for bot in self._bots),
            ]
        )
        poll_query = f"{query}&request_id={'x' * _POLL_REQUEST_ID_CHARS}"
        request_line = f"GET /oauth/authorize?{poll_query} HTTP/1.1\r\n"
        if len(request_line.encode("ascii")) > _MAX_REQUEST_LINE_BYTES:
            raise Refused(
                "the grant request is too large. Name fewer Bots, or Bots with shorter "
                "names, with --bot, then restart the MCP client"
            )
        answer = self._authorize(query)
        if isinstance(answer, str):
            # A redirect at once refuses the request, for example as invalid_scope.
            error = _redirect_query(answer).get("error", "")
            raise Refused(f"Kiro Crew refused this server's grant request: {error or 'no reason'}")
        request_id, user_code = answer.get("request_id"), answer.get("user_code")
        if not (isinstance(request_id, str) and request_id and isinstance(user_code, str)):
            raise Refused("Kiro Crew answered the grant request with no request id")
        interval = answer.get("interval")
        wait = float(interval) if isinstance(interval, (int, float)) and interval >= 0 else 2.0
        return _Request(request_id, user_code, wait, query, verifier, state)

    def _authorize(self, query: str) -> "dict[str, Any] | str":
        """``GET /oauth/authorize``: the ``202`` body while the request waits, or the
        ``Location`` the gateway redirects to once it does not."""
        req = urllib.request.Request(
            f"http://{_CLI_LOOPBACK}:{self._port}/oauth/authorize?{query}",
            headers={"Accept": "application/json"},
        )
        try:
            with open_on_gateway(req, self._port, REQUEST_TIMEOUT_SECS, _OPERATION) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            if exc.code in _REDIRECTS:
                location = exc.headers.get("Location") or ""
                exc.close()
                return location
            raise _refusal(exc, "invalid_request") from None
        except ValueError:
            raise Refused(
                "Kiro Crew answered the grant request with something unreadable", "unreadable"
            ) from None
        except (OSError, http.client.HTTPException) as exc:
            raise Refused(lost(exc)) from None
        return data if isinstance(data, dict) else {}

    def _wait_for_answer(self, request: _Request) -> None:
        """Ask again every ``interval`` seconds until the owner answers: a thread's body."""
        give_up = time.monotonic() + ASK_FOR_SECS
        again = f"{request.query}&{urllib.parse.urlencode({'request_id': request.request_id})}"
        while not self._stop.wait(request.interval):
            if time.monotonic() >= give_up:
                self._forget(request)
                return
            try:
                answer = self._authorize(again)
            except Refused as exc:
                if not exc.gone:
                    # Kiro Crew restarting, a lost connection, a 5xx, an unreadable answer
                    # or asked too soon: the request may still wait, so ask again.
                    continue
                # The request ended unanswered, or the gateway refuses it now.
                self._forget(request)
                return
            if isinstance(answer, str):
                self._answered(request, answer)
                return

    def _answered(self, request: _Request, location: str) -> None:
        """Take the owner's answer to *request* from the redirect to *location*."""
        params = _redirect_query(location)
        if params.get("state") != request.state:
            self._end(request, "Kiro Crew answered with a code for another grant request")
            return
        code, error = params.get("code", ""), params.get("error", "")
        if error or not code:
            self._end(
                request,
                (
                    "the owner denied this server's grant request"
                    if error == "access_denied"
                    else f"Kiro Crew refused this server's grant request: {error or 'no code given'}"
                ),
            )
            return
        form = {
            "grant_type": "authorization_code",
            "client_id": CLIENT_ID,
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "code_verifier": request.verifier,
        }
        try:
            tokens = self._token(form)
        except Refused as exc:
            if exc.gone:
                self._end(request, f"Kiro Crew refused this server's grant: {exc}")
            else:
                # A 5xx, a lost connection or an unreadable answer: the next call asks again.
                self._forget(request)
            return
        revoke = ""
        with self._lock:
            if self._stop.is_set():
                revoke = tokens[1]
                if self._request is request:
                    self._request = None
            elif self._request is request:
                self._keep(*tokens)
                self._request = None
        if revoke:
            self._revoke_token(revoke)

    def _refresh_now(self) -> str:
        """A refreshed access token; the caller holds the lock."""
        form = {
            "grant_type": "refresh_token",
            "client_id": CLIENT_ID,
            "refresh_token": self._refresh,
        }
        try:
            tokens = self._token(form)
        except Refused as exc:
            if not exc.gone:
                # A 5xx, a refused connection or an unreadable answer: the grant may
                # still hold, so the next call refreshes again.
                raise
            self._access = self._refresh = ""
            self._ended = (
                f"this server's grant ended: {exc}. Restart the MCP client to ask the owner "
                "for a new one"
            )
            raise Refused(self._ended) from None
        self._keep(*tokens)
        return self._access

    def _token(self, form: dict[str, str]) -> tuple[str, str, float]:
        """``POST /oauth/token``: the access token, the refresh token, and the seconds the
        access token lasts."""
        try:
            with self._post("/oauth/token", form) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            raise _refusal(exc, "invalid_grant") from None
        except ValueError:
            raise Refused("Kiro Crew answered with something unreadable", "unreadable") from None
        except (OSError, http.client.HTTPException) as exc:
            raise Refused(lost(exc)) from None
        data = data if isinstance(data, dict) else {}
        access, refresh, life = (
            data.get(k) for k in ("access_token", "refresh_token", "expires_in")
        )
        if not (isinstance(access, str) and access and isinstance(refresh, str) and refresh):
            raise Refused("Kiro Crew answered with no token", "no_token")
        return access, refresh, float(life) if isinstance(life, (int, float)) else 0.0

    def _keep(self, access: str, refresh: str, life: float) -> None:
        """Hold the tokens; the caller holds the lock."""
        self._access, self._refresh = access, refresh
        self._access_ends = time.monotonic() + life

    def _post(self, path: str, form: dict[str, str], timeout: float = REQUEST_TIMEOUT_SECS) -> Any:
        req = urllib.request.Request(
            f"http://{_CLI_LOOPBACK}:{self._port}{path}",
            data=urllib.parse.urlencode(form).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        return open_on_gateway(req, self._port, timeout, _OPERATION)

    def _forget(self, request: _Request) -> None:
        """Drop *request*, which ended unanswered: the next call asks again."""
        with self._lock:
            if self._request is request:
                self._request = None

    def _end(self, request: _Request, why: str) -> None:
        """No grant comes for *request*, for the reason *why*, until a new run."""
        with self._lock:
            if self._request is request:
                self._request = None
                self._ended = f"{why}. Restart the MCP client to ask again"


def _redirect_query(location: str) -> dict[str, str]:
    """The query of a redirect's *location*, one value per name."""
    query = urllib.parse.urlsplit(location).query
    return {name: values[0] for name, values in urllib.parse.parse_qs(query).items()}
