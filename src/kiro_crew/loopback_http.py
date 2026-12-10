"""Loopback HTTP requests with proxies and redirects disabled.

Every request Kiro Crew makes to its own gateway carries ``X-Internal-Secret``,
which authorises write endpoints on the local dashboard. ``urlopen`` builds its
opener from ``getproxies()``, and urllib has **no implicit loopback exemption**:
``proxy_bypass_environment`` returns ``False`` when ``no_proxy`` is unset, and
``ProxyHandler.proxy_open`` bypasses only the hosts ``no_proxy`` names outright.
So with ``HTTP_PROXY`` set -- routine in corporate and containerised
environments -- a request to ``http://127.0.0.1:5476`` is sent to the proxy in
absolute form, secret header included, in cleartext.

Two things that look like fixes and are not:

* Spelling the host ``127.0.0.1`` instead of ``localhost``. That addresses
  ``localhost`` resolving to ``::1`` past a v4-only listener -- a real problem,
  a different one. Both spellings proxy identically.
* Setting ``no_proxy=localhost``. ``no_proxy`` matches the host **string**, not
  what it resolves to, so a request to the literal IP still proxies. That
  spelling is the common corporate default, which makes it the more dangerous
  of the two: it looks like coverage.

Redirects are refused for the same reason the external bearer-token path in
``dashboard/handlers/kiro_usage_api.py`` refuses them -- a 3xx from the gateway
would replay the secret to whatever host ``Location`` names.

This module is a **stdlib-only leaf** and must stay one: it imports only
standard-library modules (``urllib.request``, ``http.client``, ``json``,
``os``, ``socket``, ``ipaddress``) and nothing from ``kiro_crew``. That is what lets the cheapest
callers use it -- ``cron_trigger`` imports nothing from ``kiro_crew`` at all,
and the MCP stdio proxies deliberately avoid importing the gateway, since
reaching ``parse_dashboard_url`` through ``dashboard.origin`` costs ~605 ms and
1124 modules (see the ``dashboard/urls.py`` docstring). Adding an import here
that pulls aiohttp in behind it would defeat the point.
"""

import http.client
import ipaddress
import json
import os
import socket
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import TYPE_CHECKING

__all__ = [
    "build_loopback_opener",
    "deadline_expired",
    "http_error_reason",
    "loopback_urlopen",
    "stale_socket_refused",
    "unix_socket_urlopen",
]
# tcp_verified_urlopen is intentionally NOT exported: it has one in-tree caller
# (cli_server._owner_verified_secret_urlopen), which imports it by name. Keeping
# it off __all__ avoids advertising a secret-bearing TCP sender as public API
# until a second caller justifies the surface.


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Turn a 3xx into an ``HTTPError`` instead of following it.

    Returning ``None`` from ``redirect_request`` is urllib's documented way to
    refuse a redirect, so the secret is never replayed to a redirected host.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


def _is_loopback_host(host: "str | None") -> bool:
    """Whether *host* (a URL's hostname, brackets stripped) names this machine."""
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


if TYPE_CHECKING or hasattr(urllib.request, "HTTPSHandler"):
    _HttpsSlot = urllib.request.HTTPSHandler
else:  # no OpenSSL (kiro_crew.mcp_no_openssl): no default HTTPSHandler to displace
    _HttpsSlot = urllib.request.AbstractHTTPHandler


class _LoopbackOnly(_HttpsSlot):
    """Refuse an ``https://`` URL or a non-loopback ``http://`` host before any connect.

    Subclasses ``HTTPSHandler`` so ``build_opener`` drops its default one. That
    default builds an SSL context in ``__init__`` (it loads the CA store: about
    1.7 MB RSS on Python 3.12), and a plain-http loopback call never uses it.
    Without it an ``https://`` URL would fall to ``UnknownHandler``; refusing it
    here instead keeps the error explicit. The host check runs as an
    ``http_request`` pre-processor, so a refused request never reaches a socket.
    """

    def __init__(self) -> None:  # noqa: D107 -- skip HTTPSHandler's SSL context
        urllib.request.AbstractHTTPHandler.__init__(self)

    def http_request(self, req):  # noqa: D102 -- contract inherited
        host = urllib.parse.urlsplit(req.full_url).hostname
        if not _is_loopback_host(host):
            raise urllib.error.URLError(f"loopback opener refuses non-loopback host {host!r}")
        return req

    def https_request(self, req):  # noqa: D102 -- contract inherited
        raise urllib.error.URLError("loopback opener speaks plain http only; refusing https://")

    https_open = https_request


def build_loopback_opener() -> urllib.request.OpenerDirector:
    """Build an opener that ignores proxy environment variables entirely.

    ``ProxyHandler({})`` has to be passed **explicitly**. ``build_opener``
    displaces one of its default handlers only when a supplied handler
    *subclasses* that default, and an empty ``ProxyHandler`` registers no
    ``<scheme>_open`` method at all -- so omitting it leaves the env-derived
    proxy live. This is exactly why ``kiro_usage_api._build_opener`` still
    proxies (correctly, for its external target) despite looking similar.
    ``_LoopbackOnly`` displaces the default ``HTTPSHandler`` the same way.
    """
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirect(), _LoopbackOnly()
    )


class _UnixHTTPConnection(http.client.HTTPConnection):
    """``HTTPConnection`` whose transport is an ``AF_UNIX`` stream socket.

    The ``host`` from the request URL is kept (so the ``Host`` header the
    gateway's host-validation middleware sees is identical to the TCP path);
    only ``connect()`` is rerouted onto the unix socket.
    """

    def __init__(
        self,
        socket_path: str,
        host: str,
        timeout=None,
        verify_peer: "Callable[[socket.socket], None] | None" = None,
    ) -> None:
        if timeout is None:
            super().__init__(host)
        else:
            super().__init__(host, timeout=timeout)
        self._socket_path = socket_path
        self._verify_peer = verify_peer

    def connect(self) -> None:  # noqa: D102 -- contract inherited
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if self.timeout is not None:
            sock.settimeout(self.timeout)
        try:
            sock.connect(self._socket_path)
            if self._verify_peer is not None:
                # Between connect() and the first send: a peer that fails
                # verification must never see the request line, let alone the
                # credential headers behind it. The callback raising is the
                # refusal; BaseException so even an interrupt cannot leak the
                # connected fd.
                self._verify_peer(sock)
        except BaseException:
            sock.close()
            raise
        self.sock = sock


class _UnixHTTPHandler(urllib.request.HTTPHandler):
    """Route ``http://`` requests over a fixed ``AF_UNIX`` socket path.

    Subclasses ``HTTPHandler`` so ``build_opener`` displaces the default TCP
    handler (same displacement rule ``build_loopback_opener`` documents).
    """

    def __init__(
        self,
        socket_path: str,
        verify_peer: "Callable[[socket.socket], None] | None" = None,
    ) -> None:
        super().__init__()
        self._socket_path = socket_path
        self._verify_peer = verify_peer

    def http_open(self, req):  # noqa: D102 -- contract inherited
        def _factory(host, timeout=None, **_kwargs):
            return _UnixHTTPConnection(
                self._socket_path, host, timeout=timeout, verify_peer=self._verify_peer
            )

        return self.do_open(_factory, req)


def _build_unix_opener(
    socket_path: str,
    verify_peer: "Callable[[socket.socket], None] | None" = None,
) -> urllib.request.OpenerDirector:
    """Opener twin of :func:`build_loopback_opener` bound to a unix socket."""
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirect(),
        _LoopbackOnly(),
        _UnixHTTPHandler(socket_path, verify_peer),
    )


class _TCPVerifyHTTPConnection(http.client.HTTPConnection):
    """A TCP ``HTTPConnection`` that verifies the peer before the first send.

    The TCP twin of :class:`_UnixHTTPConnection`'s ``verify_peer`` hook: the
    socket is connected normally, then *verify_peer* is called with the
    connected socket BEFORE any HTTP byte is written. Raising refuses the send,
    and the connected fd is closed, so a peer that fails verification never sees
    the request line or the credential headers behind it.

    This exists for the platform where a credential-bearing loopback send has no
    unix socket to prefer -- native Windows, which has no ``AF_UNIX``. There the
    verifier binds the ownership proof to the actual connection the secret rides,
    closing the verify-then-reconnect TOCTOU on the only transport available.
    """

    def __init__(
        self,
        host: str,
        timeout=None,
        verify_peer: "Callable[[socket.socket], None] | None" = None,
    ) -> None:
        if timeout is None:
            super().__init__(host)
        else:
            super().__init__(host, timeout=timeout)
        self._verify_peer = verify_peer

    def connect(self) -> None:  # noqa: D102 -- contract inherited
        super().connect()
        if self._verify_peer is not None:
            try:
                # Between connect() and the first send: a peer that fails
                # verification must never see the request line, let alone the
                # credential headers. BaseException so even an interrupt cannot
                # leak the connected fd.
                self._verify_peer(self.sock)
            except BaseException:
                self.close()
                raise


class _TCPVerifyHTTPHandler(urllib.request.HTTPHandler):
    """Route ``http://`` over a TCP connection that verifies the peer first."""

    def __init__(
        self,
        verify_peer: "Callable[[socket.socket], None] | None" = None,
    ) -> None:
        super().__init__()
        self._verify_peer = verify_peer

    def http_open(self, req):  # noqa: D102 -- contract inherited
        def _factory(host, timeout=None, **_kwargs):
            return _TCPVerifyHTTPConnection(host, timeout=timeout, verify_peer=self._verify_peer)

        return self.do_open(_factory, req)


def tcp_verified_urlopen(
    req: urllib.request.Request | str,
    timeout: float,
    *,
    verify_peer: "Callable[[socket.socket], None] | None" = None,
):
    """Open ``req`` over TCP, verifying the peer on the connected socket first.

    The TCP twin of :func:`unix_socket_urlopen` for a credential-bearing send on
    a platform with no unix socket. Proxies are disabled and redirects refused
    exactly as :func:`build_loopback_opener`; *verify_peer* runs on the connected
    socket before any byte is written and raises to refuse. There is no silent
    retry. The hook runs inside ``connect()`` during ``do_open``, which catches
    ``OSError`` and re-raises it as ``URLError`` -- so a hook that must keep its
    own error type legible to the caller (to tell a refused-but-live gateway
    apart from an unreachable one) MUST raise a NON-``OSError`` exception, which
    propagates unwrapped. A hook that raises an ``OSError`` reaches the caller as
    ``URLError``.
    """
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirect(),
        _LoopbackOnly(),
        _TCPVerifyHTTPHandler(verify_peer),
    )
    return opener.open(req, timeout=timeout)


def unix_socket_urlopen(
    req: urllib.request.Request | str,
    timeout: float,
    *,
    socket_path: "str | os.PathLike[str]",
    verify_peer: "Callable[[socket.socket], None] | None" = None,
):
    """Open ``req`` over *socket_path* and **only** over *socket_path*.

    The transport twin of :func:`loopback_urlopen` for callers whose request
    carries a credential that a different process must never receive. There is
    no TCP handler in this opener at all, so "no fallback" is structural rather
    than a flag someone can invert: a socket that is missing, stale, or refusing
    raises ``URLError`` and the request is not sent anywhere else.

    That distinction is the whole point. ``loopback_urlopen`` retries over TCP
    when nobody answers the socket, which is right for its callers -- they are
    reaching a gateway whose port they already trust, and a socket file left by a
    dead gateway should not break them. It is wrong for ``pod api``: a pod's port
    is ordinary loopback that any local user can bind the moment the pod
    releases it, so a TCP retry can hand the pod's minted token to whatever
    answered. A unix socket cannot be answered by another user, because it lives
    inside the pod's owner-only home.

    *socket_path* is trusted (derived, never caller-supplied); the URL's host is
    preserved, so the gateway's Host validation sees exactly what it would on
    TCP.

    *verify_peer*, when given, is called with the **connected** socket before
    any HTTP bytes are written. It is the caller's identity policy: raise to
    refuse (the socket is closed), return to proceed. The hook runs inside
    ``connect()`` during ``do_open``, which catches ``OSError`` and re-raises it
    as ``URLError``; a caller that needs its own error type to survive urllib
    (to distinguish a refused-but-live gateway from an unreachable one) MUST
    raise a NON-``OSError`` exception, which propagates unwrapped, while an
    ``OSError`` the hook raises reaches the caller as ``URLError``. A unix socket
    proves which *user* answers by where the file lives, but not which
    *process*: the path sits in a directory its owner can always rewrite, so a
    same-UID process can unlink it and bind its own listener. Kernel peer
    credentials on the connected socket (``SO_PEERCRED`` / ``LOCAL_PEERPID``)
    are the one channel that survives that swap, and they are only readable
    once connected -- which is why the hook lives here and not at the call
    site.
    """
    if not hasattr(socket, "AF_UNIX"):
        # Windows. Raised as OSError so callers' existing transport handling
        # catches it instead of an AttributeError escaping from connect().
        raise OSError("AF_UNIX sockets are not available on this platform")
    return _build_unix_opener(os.fspath(socket_path), verify_peer).open(req, timeout=timeout)


def loopback_urlopen(
    req: urllib.request.Request | str,
    timeout: float,
    *,
    unix_socket_path: "str | os.PathLike[str] | None" = None,
):
    """Open ``req`` against the local gateway, ignoring any configured proxy.

    Drop-in for ``urllib.request.urlopen`` at loopback call sites, with one
    deliberate difference: ``timeout`` is **required**. A request to our own
    gateway that can hang forever is never what a call site wants, and making
    it explicit costs nothing -- every existing loopback site already passes
    one.

    When *unix_socket_path* is given and the file exists, the request is sent
    over that ``AF_UNIX`` socket instead of TCP (the URL -- and therefore the
    ``Host`` header -- is unchanged). This lets the gateway kernel-verify the
    caller's identity via ``SO_PEERCRED``; see ``dashboard/token_auth_callers``. The
    TCP fallback triggers ONLY when nobody answers on the socket at connect
    time (``FileNotFoundError`` / ``ConnectionRefusedError``, i.e. a stale
    file left by a dead gateway): those cases provably never delivered the
    request, so retrying over TCP cannot double-send. Any later failure --
    an HTTP error status, a read timeout, a reset mid-response -- propagates
    exactly as it would on TCP, keeping every caller's error shape unchanged.

    A caller that must NOT fall back -- because its request carries a credential
    another process could capture on the port -- wants
    :func:`unix_socket_urlopen` instead. Do not add a "require unix" flag here:
    the guarantee then depends on a conditional every future edit can invert,
    and the callers below all want the fallback.

    The opener is rebuilt per call rather than cached at module scope. Both
    handlers are stateless, so a cache would be safe for the FIXED code -- but
    it would capture ``getproxies()`` at import time, making the module's
    behaviour depend on when it was first imported and silently defeating any
    test that sets a proxy variable afterwards. That is not hypothetical: with a
    cached opener the regression tests pass even with ``ProxyHandler({})``
    deleted. Constructing a few stateless
    handlers is far cheaper than the loopback round trip that follows.

    Use this for the local gateway ONLY. External requests must keep the
    default opener, because they genuinely need the corporate proxy to leave
    the host.
    """
    if unix_socket_path is not None and hasattr(socket, "AF_UNIX"):
        sock_path = os.fspath(unix_socket_path)
        if os.path.exists(sock_path):
            try:
                return unix_socket_urlopen(req, timeout, socket_path=sock_path)
            except urllib.error.HTTPError:
                # The gateway answered (4xx/5xx) -- a real response, never a
                # transport failure. HTTPError subclasses URLError, so this
                # re-raise must precede the URLError arm below.
                raise
            except urllib.error.URLError as exc:
                if not stale_socket_refused(exc):
                    raise
                # Stale socket file (gateway died / restarted TCP-only):
                # connect never delivered anything, so TCP retry is safe.
    return build_loopback_opener().open(req, timeout=timeout)


def stale_socket_refused(exc: BaseException) -> bool:
    """Whether a unix-socket send failed at ``connect()``, so nothing was sent.

    A socket file a dead gateway left behind refuses (``ConnectionRefusedError``)
    or has vanished (``FileNotFoundError``) at connect time, before any byte of
    the request is written. urllib wraps either in ``URLError.reason``; a bare
    ``OSError`` of either type counts too. Any later failure -- an HTTP status,
    a timeout, a reset mid-response -- is not this case.
    """
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    return isinstance(reason, (FileNotFoundError, ConnectionRefusedError))


def deadline_expired(exc: BaseException) -> bool:
    """Whether a failed gateway request ended on OUR read deadline, not the peer.

    ``urllib`` surfaces a read timeout as ``TimeoutError`` (``socket.timeout``)
    and a connect timeout wrapped in ``URLError.reason``; either means a gateway
    is listening and may still be working, so a CLI must report it busy, not as
    "not running". A refused connection (no ``TimeoutError`` in play) is the
    only shape that means nothing is listening. This is the one supported
    classifier for the ``except (urllib.error.URLError, OSError)`` arms at every
    loopback call site -- it lives here, beside ``loopback_urlopen``, so no
    caller re-derives it.
    """
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    return isinstance(reason, TimeoutError)


# An error body is a small JSON object; reading more than this is never needed.
_ERROR_BODY_READ_BYTES = 4096
# Longest server reason shown to the user; longer text is cut with an ellipsis.
_ERROR_REASON_MAX_CHARS = 200


def http_error_reason(err: urllib.error.HTTPError) -> str:
    """Return the gateway's own reason from an error response, or ``""``.

    The ``except urllib.error.HTTPError`` arms at the loopback call sites use
    this to say WHY the gateway refused, not only its status. Only the JSON
    ``error`` string (or, without one, the ``code`` string) is used, so an HTML
    or other non-JSON body is never shown. At most ``_ERROR_BODY_READ_BYTES`` of
    the body are read, control characters are dropped and the text is capped at
    ``_ERROR_REASON_MAX_CHARS`` (ASCII ellipsis, so any console encoding can
    print it).
    """
    try:
        raw = err.read(_ERROR_BODY_READ_BYTES)
        body = json.loads(raw)
    except (OSError, ValueError, TypeError, http.client.HTTPException):
        return ""
    if not isinstance(body, dict):
        return ""
    reason = body.get("error")
    if not isinstance(reason, str) or not reason.strip():
        reason = body.get("code")
    if not isinstance(reason, str):
        return ""
    reason = " ".join("".join(ch if ch.isprintable() else " " for ch in reason).split())
    if len(reason) > _ERROR_REASON_MAX_CHARS:
        reason = reason[: _ERROR_REASON_MAX_CHARS - 3].rstrip() + "..."
    return reason
