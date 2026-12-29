"""A stdio MCP server that relays to a remote one, adding headers kept local.

On KAS a remote server's ``headers`` never cross the wire
(:func:`kiro_crew.acp.kas_agents._withhold_credential_fields`). Without them a
server that authenticates with a static header (an ``Authorization: Bearer``
token, an API key header) answers the engine 401, the engine starts an OAuth
sign-in the server does not need, and the server is missing from the session. The
launcher (:mod:`kiro_crew.kas_env_shim`) runs this bridge in its place: the engine
talks newline-delimited JSON-RPC to it over stdio, and each message is POSTed to
the recorded url with the recorded headers, following the streamable-HTTP
transport (``Mcp-Session-Id``, ``MCP-Protocol-Version``, a JSON or an event-stream
answer).

A server that refuses ``initialize`` with a 4xx other than 401, 403 or 429 is spoken
to over the older two-endpoint ``sse`` transport instead (a 429 is a limit, reported
with its ``Retry-After`` and the server's own message), the fallback KAS itself
makes: a GET to the url opens an event stream whose ``endpoint`` event names where
each message is POSTed, and the answers arrive on that stream as ``message``
events. A stream that ends is opened again by the next message, which first sends
the engine's ``initialize`` again, so a server that restarted still serves the
engine's session. On streamable HTTP a restarted server answers 404 to the session
id it issued before; the bridge then sends the engine's ``initialize`` once more
without the id, as the transport spec asks, and retries the request once.

What it does not do: open the optional GET stream a streamable-HTTP server may use
for messages that answer no request. Redirects are not followed, and an
``endpoint`` on another origin is refused, so a header is only ever sent to the
recorded url's origin. No header value is ever written to stderr or into an error
the engine sees.

Standard library only, plus the standard-library leaf
:mod:`kiro_crew.mcp_structured_text`, until a request fails or a
``headersHelper`` runs (that imports the platform layer, to stop the helper's
whole tree): the engine starts this once per server. A failed request then imports
:mod:`kiro_crew.asset_downloader`, which carries the platform layer, to name its
cause in plain words (``connection refused``). A result whose payload is only in
``structuredContent`` is relayed with that object added as a JSON text block,
since the engine reads only ``content``.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import weakref
from typing import IO, Any, Iterator

from kiro_crew.bounded_read import bounded_read
from kiro_crew.mcp_structured_text import with_structured_text

_SESSION_HEADER = "Mcp-Session-Id"
_PROTOCOL_HEADER = "MCP-Protocol-Version"
#: How long one read from the server may block. A tool call can run for minutes;
#: an event stream sends nothing between events.
_READ_TIMEOUT_SECS = 600.0
#: How long shutdown waits for in-flight requests once the engine closes stdin.
_DRAIN_SECS = 5.0
#: JSON-RPC "server error" range; the bridge's own failures use it.
_BRIDGE_ERROR = -32000
#: Sent unless the entry's own headers name one. urllib's default
#: ``Python-urllib/x.y`` is refused 403 by bot filters (Atlassian Rovo's), which
#: then reads as a bad auth header.
_USER_AGENT = "kirocrew-mcp-bridge/1"
#: The id of the ``initialize`` sent again on a reopened ``sse`` stream; its answer
#: is the bridge's own and never reaches the engine.
_REPEAT_ID = "kirocrew-bridge-reinitialize"
#: How long a reopened ``sse`` stream waits for the answer to that ``initialize``,
#: and each request in a renewed streamable-HTTP session's handshake may wait.
_REPEAT_SECS = 30.0
_STREAM_CLOSED = "stopped answering (its event stream closed)"
#: The env var a ``headersHelper`` is run with: the url its headers will be sent to.
HELPER_TARGET_ENV = "KIROCREW_MCP_TARGET_URL"
#: How long one ``headersHelper`` run may take.
_HELPER_TIMEOUT_SECS = 20.0
#: Most a helper may print; more is a failed run (the holder's limit,
#: ``remote_sign_in.MAX_HELPER_OUTPUT_BYTES``). Its stderr is discarded.
_HELPER_MAX_OUTPUT_BYTES = 16 * 1024
#: How long a stopped helper's tree is waited for.
_HELPER_STOP_SECS = 2.0


#: The characters of an HTTP header name (RFC 9110 ``token``).
_TOKEN_CHARS = frozenset(
    "!#$%&'*+-.^_`|~0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
)


def _sendable_header(name: object, value: object) -> bool:
    """Whether ``http.client`` can put this helper header on the wire as given: a
    token name and a value it encodes (Latin-1) with no line break or control byte.
    Checked before the answer is cached, so a bad one fails the run (and the next
    request asks the helper again) instead of failing every request locally."""
    if not (isinstance(name, str) and name and set(name) <= _TOKEN_CHARS):
        return False
    if not isinstance(value, str):
        return False
    try:
        raw = value.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return not any(b < 0x20 and b != 0x09 or b == 0x7F for b in raw)


def _stop_helper_tree(proc: subprocess.Popen[bytes]) -> None:
    """Kill a late or flooding helper with every process it started, then reap it.

    A supervised helper: closing its control pipe makes the supervisor end the
    helper's group (SIGTERM, then SIGKILL after its grace) and exit. Otherwise, or
    if it did not, *proc*'s own session or tree Job is killed: on Windows the run's
    tree Job ends even when its root already exited. Called before *proc* is
    reaped, so its pid still names it.
    """
    from kiro_crew import platform_compat

    if _release_control(proc):
        from kiro_crew.supervised_tree import STOP_GRACE_SECS

        try:
            proc.wait(STOP_GRACE_SECS + _HELPER_STOP_SECS)
            return
        except subprocess.TimeoutExpired:
            pass  # a supervisor that did not: its own session goes below
    platform_compat.kill_popen_tree(proc)
    try:
        proc.wait(_HELPER_STOP_SECS)
    except subprocess.TimeoutExpired:
        pass


#: A supervised helper's control pipe write end, by its supervisor process.
_CONTROLS: "weakref.WeakKeyDictionary[subprocess.Popen[bytes], int]" = weakref.WeakKeyDictionary()


def _release_control(proc: subprocess.Popen[bytes]) -> bool:
    """Close *proc*'s control pipe, when it is a supervisor; whether it was one."""
    control = _CONTROLS.pop(proc, None)
    if control is None:
        return False
    try:
        os.close(control)
    except OSError:
        pass
    return True


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect, so the headers never follow one to another origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


#: The loopback hosts, as :func:`_normalized_host` spells them.
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _normalized_host(host: str | None) -> str | None:
    """*host* as a WHATWG URL parser spells an IP literal (``127.1`` -> ``127.0.0.1``,
    ``0:0:0:0:0:0:0:1`` -> ``::1``), so the loopback test matches KAS's ``new URL``.

    Owned here, in the standard-library leaf, so the bridge and the projection
    (``kas_env_launch``) read a loopback host the same way."""
    if not host:
        return host
    if ":" in host:
        try:
            return ipaddress.IPv6Address(host).compressed
        except ValueError:
            return host
    candidate = host[:-1] if host.endswith(".") else host
    if candidate and all(c in "0123456789abcdefx." for c in candidate):
        try:
            return socket.inet_ntoa(socket.inet_aton(candidate))
        except OSError:
            return host
    return host


def _opener(url: str = "") -> urllib.request.OpenerDirector:
    """No redirects; and for plain ``http`` to a loopback host no environment proxy.

    ``no_proxy`` matches host spellings literally, so ``127.1`` would otherwise
    reach an ``http_proxy`` in cleartext with the headers. A plain ``http`` url to
    another host keeps the environment proxy, which may be its only route there.
    """
    handlers: list[urllib.request.BaseHandler] = [_NoRedirect()]
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() == "http" and _normalized_host(parts.hostname) in _LOOPBACK_HOSTS:
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _network_cause(exc: BaseException) -> str:
    """:func:`kiro_crew.asset_downloader.network_failure_cause`, imported once a request
    failed: at module scope every server start would pay for the platform layer."""
    from kiro_crew.asset_downloader import network_failure_cause

    return network_failure_cause(exc)


def _request_ids(msg: Any) -> list[Any]:
    """The ids of the requests in one message (a request has a method and an id)."""
    items = msg if isinstance(msg, list) else [msg]
    return [
        m["id"] for m in items if isinstance(m, dict) and "method" in m and m.get("id") is not None
    ]


def _sent_inline(line: bytes) -> bool:
    """Whether *line* is sent before the next one is read: no request but initialize."""
    try:
        msg = json.loads(line)
    except ValueError:
        return True
    items = msg if isinstance(msg, list) else [msg]
    return all(
        not isinstance(m, dict)
        or "method" not in m
        or m.get("id") is None
        or m["method"] == "initialize"
        for m in items
    )


def _sse_events(stream: IO[bytes], *, deadline: float | None = None) -> Iterator[tuple[str, bytes]]:
    """``(event, data)`` of each event in an event stream, ``data`` joined across its
    lines; an event that names no type is a ``message``."""
    event = "message"
    data: list[bytes] = []
    for raw in stream:
        if deadline is not None and time.monotonic() >= deadline:
            return
        line = raw.rstrip(b"\r\n")
        if not line:
            if data:
                yield event, b"\n".join(data)
            event, data = "message", []
        elif line.startswith(b"data:"):
            value = line[5:]
            data.append(value[1:] if value.startswith(b" ") else value)
        elif line.startswith(b"event:"):
            event = line[6:].strip().decode("utf-8", "replace")
    if data:
        yield event, b"\n".join(data)


def _answer_to(
    request_id: Any, resp: Any, *, deadline: float | None = None
) -> dict[str, Any] | None:
    """The ``result`` of the response to *request_id* in *resp*'s body, a JSON
    document or an event stream; ``None`` when it holds none, an error, or passes
    *deadline*."""
    if resp.headers.get_content_type() == "text/event-stream":
        bodies: Iterator[bytes] = (data for _event, data in _sse_events(resp, deadline=deadline))
    else:
        bodies = iter([resp.read()])
    for body in bodies:
        try:
            msg = json.loads(body)
        except ValueError:
            continue
        for item in msg if isinstance(msg, list) else [msg]:
            if isinstance(item, dict) and item.get("id") == request_id and "method" not in item:
                result = item.get("result")
                return result if isinstance(result, dict) else None
    return None


#: The port a url that names none is reached on.
_DEFAULT_PORTS = {"http": 80, "https": 443}


def _same_origin(url: str, other: str) -> bool:
    """Whether *url* has *other*'s scheme, host and port, a port left out being its
    scheme's default (``https://host`` is ``https://host:443``)."""

    def origin(text: str) -> tuple[str, str | None, int | None]:
        parts = urllib.parse.urlsplit(text)
        scheme, port = parts.scheme.lower(), parts.port
        return scheme, parts.hostname, _DEFAULT_PORTS.get(scheme) if port is None else port

    try:
        return origin(url) == origin(other)
    except ValueError:
        return False


def _moves_to_sse(status: int) -> bool:
    """Whether a refused ``initialize`` means the older ``sse`` transport, as KAS reads
    it: any 4xx but a refused credential or a limit (429), which that transport would
    refuse too. A 429 moved to ``sse`` was reported as the GET's answer instead (a
    hosted server answers a session-less GET 400), which hid the limit."""
    return 400 <= status < 500 and status not in (401, 403, 429)


#: How much of a limit answer's body is read, and how long its quoted message may be.
_LIMIT_BODY_MAX = 16 * 1024
_LIMIT_TEXT_MAX = 300


def _without_secrets(text: str, secrets: tuple[str, ...]) -> str:
    """*text* with every value in *secrets* (the header values the bridge sends, and
    the token after a scheme such as ``Bearer``) replaced by ``[REDACTED]``, then
    Crew's credential redaction; ``""`` when that redaction cannot be loaded, so a
    server's words never reach the engine or stderr unredacted."""
    words: set[str] = set()
    for value in secrets:
        for part in (value, *value.split()):
            if len(part) >= 4:
                words.add(part)
    for word in sorted(words, key=len, reverse=True):
        text = text.replace(word, "[REDACTED]")
    try:
        from kiro_crew.external_text import redact_external_text
    except Exception:  # noqa: BLE001 - fail closed: no redaction, no message
        return ""
    return redact_external_text(text)


def _limit_detail(exc: urllib.error.HTTPError, secrets: tuple[str, ...] = ()) -> str:
    """What a 429 answer says about its limit: ``; retry after N s`` from its
    ``Retry-After`` (seconds only), and the server's own ``message`` (a JSON object's
    top-level or JSON-RPC ``error.message``) on one bounded printable line, with
    *secrets* and credentials redacted. ``""`` when it says neither. Never a header
    other than ``Retry-After``."""
    parts: list[str] = []
    wait = (exc.headers.get("Retry-After") or "").strip() if exc.headers else ""
    # ASCII digits only: str.isdigit() also takes a superscript such as "²", which
    # int() refuses, and a raise here would escape the HTTPError handler.
    if wait.isascii() and wait.isdigit() and len(wait) <= 6:
        parts.append(f"retry after {int(wait)} s")
    try:
        body = json.loads(exc.read(_LIMIT_BODY_MAX) or b"null")
    except (ValueError, OSError, AttributeError, RecursionError, http.client.HTTPException):
        body = None
    said = body.get("message") if isinstance(body, dict) else None
    if not isinstance(said, str) and isinstance(body, dict) and isinstance(body.get("error"), dict):
        said = body["error"].get("message")
    if isinstance(said, str):
        said = _without_secrets(said, secrets)
        text = " ".join("".join(c if c.isprintable() else " " for c in said).split())
        text = text.replace('"', "'")[:_LIMIT_TEXT_MAX]
        if text:
            parts.append(f'it said: "{text}"')
    return "; " + "; ".join(parts) if parts else ""


class _NoAnswer(Exception):
    """A request the server did not answer: *reason* in plain words, never a header
    value, and the HTTP *status* when it answered with an error."""

    def __init__(self, reason: str, status: int | None = None) -> None:
        super().__init__(reason)
        self.reason, self.status = reason, status


def _cut_off(exc: BaseException) -> str:
    """Why an answer stopped part way: the class name alone for a malformed one
    (``IncompleteRead``), since its text carries the server's bytes."""
    if isinstance(exc, http.client.HTTPException):
        return f"stopped answering ({type(exc).__name__})"
    return f"stopped answering ({_network_cause(exc) or exc})"


class Bridge:
    """Relay one engine's stdio to one remote server."""

    #: Whether a refused ``initialize`` is tried again over the older ``sse``
    #: transport (:func:`_moves_to_sse`).
    falls_back_to_sse = True
    #: Whether a request the server answered 404 for is sent again once a new
    #: session is started (:meth:`_post`); the session is started either way.
    resends_after_renewal = True
    #: The ``time.monotonic()`` reading at which no request may still be read, for a
    #: caller that stops waiting then; ``None`` leaves each read its own timeout.
    answer_by: float | None = None

    def __init__(
        self,
        url: str,
        headers: dict[str, str],
        *,
        server: str,
        out: IO[bytes],
        err: IO[str],
        opener: urllib.request.OpenerDirector | None = None,
        headers_helper: list[str] | None = None,
    ) -> None:
        self._url = url
        self._static_headers = dict(headers)
        if not any(name.lower() == "user-agent" for name in self._static_headers):
            self._static_headers["User-Agent"] = _USER_AGENT
        self._headers = dict(self._static_headers)
        #: ``headersHelper``: a command whose stdout is a JSON object of headers, run
        #: before the first request and once more after a 401 (:meth:`_refresh_helper`).
        self._helper = list(headers_helper) if headers_helper else None
        self._helper_gen = 0
        self._helper_ok = False
        self._helper_lock = threading.Lock()
        #: The helpers running now, stopped at shutdown; none starts once it began.
        self._running: set[subprocess.Popen[bytes]] = set()
        self._closing = False
        #: The helper generation of the headers this thread last sent, so a 401
        #: refreshes against the headers that were refused.
        self._sent = threading.local()
        self._server = server
        self._out, self._err = out, err
        self._opener = opener or _opener(url)
        self._lock = threading.Lock()
        self._session_id: str | None = None
        self._protocol: str | None = None
        self._initialize_ids: set[Any] = set()
        #: The engine's ``initialize``, sent again when the server forgot the session.
        self._initialize: dict[str, Any] | None = None
        #: Held while a new session is started, so concurrent requests that met the
        #: same forgotten session share one ``initialize``.
        self._renewing = threading.Lock()
        #: The older transport, once a stream it opened named where to POST.
        self._sse: _LegacySse | None = None

    def _run_helper(self) -> dict[str, str] | None:
        """The headers the helper prints now (``{}`` is a valid answer), or ``None`` when
        it failed. Nothing it prints is echoed."""
        assert self._helper is not None
        # Once shutdown began only its own DELETE refresh may run a helper.
        exempt = getattr(self._sent, "shutdown_refresh", False)
        with self._lock:
            if self._closing and not exempt:
                return None
        argv = list(self._helper)
        if os.name == "nt":
            # A bare name must never resolve to the working directory (CreateProcess
            # searches it first): the same PATH-only lookup the launcher uses.
            from kiro_crew.kas_env_shim import windows_child_command

            found = windows_child_command(argv[0], dict(os.environ))
            if found is None:
                print(
                    f"kirocrew: headersHelper for {self._server!r} was not found on PATH",
                    file=self._err,
                    flush=True,
                )
                return None
            argv[0] = found
        # The platform layer only once a helper runs, as the cause naming does on a
        # failed request: it keeps the helper's whole tree stoppable.
        from kiro_crew import platform_compat, supervised_tree

        # The url the headers are sent to, set by the bridge (not the entry), so a
        # helper can refuse to sign in to a server it does not serve.
        env = {**os.environ, HELPER_TARGET_ENV: self._url}
        try:
            if os.name != "nt" and supervised_tree.can_stop_a_tree():
                # The process-group supervisor ends the helper's whole tree when the
                # bridge closes its control pipe (a timeout, shutdown) or is gone
                # however it ended, and once the helper exits it ends what it left.
                program = (
                    argv[0]
                    if os.path.isabs(argv[0])
                    else shutil.which(argv[0], path=env.get("PATH"))
                )
                if not program:
                    self._helper_said("was not found on PATH")
                    return None
                # A relative path (``./bin/tok``, or one a relative PATH entry gave)
                # names the same file from this working directory, where an unsupervised
                # start would find it; the supervisor execs absolute programs only.
                program = os.path.abspath(program)
                proc, control = supervised_tree.spawn_supervised(
                    argv,
                    env=env,
                    pass_fds=(),
                    log=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    exec_path=program,
                )
                _CONTROLS[proc] = control
            else:
                # shortcut: without the supervisor (Windows, or POSIX without pidfd
                # such as macOS) the helper gets a session or tree Job of its own, which
                # a timeout and shutdown stop; there a bridge killed outright leaves a
                # hung helper to its own end, and a background process a successful
                # helper started (stdout redirected away) is not stopped either, since
                # its group is never signalled by a number once the helper is reaped.
                # Give those hosts the supervisor when it can pin members on them.
                # The operator's own entry names the helper, an argv run with no shell
                # (a string helper is the operator's /bin/sh -c).
                proc = subprocess.Popen(  # noqa: S603 - the operator's own helper argv
                    argv,  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args  # noqa: E501
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    # Suspended until it is in its tree Job on Windows; 0 on POSIX.
                    start_new_session=True,
                    creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP
                    | platform_compat.CREATE_SUSPENDED,
                )
                platform_compat.start_in_tree_job(proc)
        except (OSError, ValueError) as exc:
            self._helper_said(f"could not run ({type(exc).__name__})")
            return None
        with self._lock:
            closing = self._closing and not exempt
            if not closing:
                self._running.add(proc)
        if closing:  # shutdown began while it started: it never runs on
            _stop_helper_tree(proc)
            return None
        try:
            return self._collect_helper(proc)
        finally:
            with self._lock:
                self._running.discard(proc)

    def _collect_helper(self, proc: subprocess.Popen[bytes]) -> dict[str, str] | None:
        """The headers a started helper prints, or ``None``; see :meth:`_run_helper`."""
        # Bounded in time and bytes: the deadline covers the read and the exit, and a
        # helper that is late or writes without end is stopped with its whole tree.
        deadline = time.monotonic() + _HELPER_TIMEOUT_SECS
        stdout = proc.stdout
        assert stdout is not None
        got: list[bytes] = []
        reader = threading.Thread(
            target=lambda: got.append(bounded_read(stdout, _HELPER_MAX_OUTPUT_BYTES + 1)),
            daemon=True,
        )
        reader.start()
        reader.join(_HELPER_TIMEOUT_SECS)
        out = got[0] if got else b""
        code: int | None = None
        if not reader.is_alive() and len(out) <= _HELPER_MAX_OUTPUT_BYTES:
            try:
                code = proc.wait(max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
        if code is None:
            _stop_helper_tree(proc)
            reader.join(_HELPER_STOP_SECS)
            if not reader.is_alive():  # else a child outside the tree still holds it
                stdout.close()
            self._helper_said(
                "printed too much" if len(out) > _HELPER_MAX_OUTPUT_BYTES else "timed out"
            )
            return None
        stdout.close()
        _release_control(proc)  # the supervisor has exited; its tree is gone
        try:
            doc = json.loads(out) if code == 0 and out else None
        except (ValueError, RecursionError):  # nesting past the decoder's limit too
            doc = None
        if not isinstance(doc, dict):
            self._helper_said(f"gave no headers (exit {code})")
            return None
        if not all(_sendable_header(k, v) for k, v in doc.items()):
            # One bad member fails the whole answer, so no header is silently dropped.
            self._helper_said("gave a malformed header")
            return None
        return dict(doc)

    def _helper_said(self, what: str) -> None:
        """A value-free line about the helper; nothing it printed is echoed."""
        print(f"kirocrew: headersHelper for {self._server!r} {what}", file=self._err, flush=True)

    def _refresh_helper(self, seen: int) -> bool:
        """Run the helper again unless another request already did since *seen*;
        whether there are helper headers to retry with."""
        if self._helper is None:
            return False
        with self._helper_lock:
            if self._helper_gen == seen:
                fresh = self._run_helper()
                with self._lock:
                    self._headers = {**self._static_headers, **(fresh or {})}
                    self._helper_gen += 1
                    self._helper_ok = fresh is not None
            return self._helper_ok

    def _open_signed(self, build: Any, **kwargs: Any) -> Any:
        """``_open(build(headers))`` with the helper's headers; after a 401 the helper
        runs once more and the request is rebuilt and sent again (legacy ``sse``)."""
        self._ensure_helper()
        try:
            return self._open(build(self._signed_headers()), **kwargs)
        except _NoAnswer as exc:
            if exc.status != 401 or not self._refresh_helper(getattr(self._sent, "gen", -1)):
                raise
        return self._open(build(self._signed_headers()), **kwargs)

    def _signed_headers(self) -> dict[str, str]:
        """A copy of the headers to send, taken under the lock with their helper
        generation (kept for this thread's 401 refresh). With a helper whose last run
        failed (another request's refresh) the request is refused, never sent with
        the static headers alone."""
        with self._lock:
            if self._helper is not None and not self._helper_ok:
                raise _NoAnswer("got no headers from its headersHelper")
            self._sent.gen = self._helper_gen
            return dict(self._headers)

    def _ensure_helper(self) -> None:
        """Run the helper when it has not given headers yet; a failure refuses the
        request (:class:`_NoAnswer`) instead of sending it without credentials."""
        if self._helper is None:
            return
        seen = self._helper_gen
        if (seen == 0 or not self._helper_ok) and not self._refresh_helper(seen):
            raise _NoAnswer("got no headers from its headersHelper")

    def _request_headers(self) -> dict[str, str]:
        headers = self._signed_headers()
        headers["Content-Type"] = "application/json"
        headers["Accept"] = "application/json, text/event-stream"
        with self._lock:
            if self._session_id:
                headers[_SESSION_HEADER] = self._session_id
            if self._protocol:
                headers[_PROTOCOL_HEADER] = self._protocol
        return headers

    def _emit(self, msg: Any) -> Any:
        """Write one message to the engine; return the ids of responses it carried."""
        items = msg if isinstance(msg, list) else [msg]
        answered = []
        with self._lock:
            for item in items:
                if not isinstance(item, dict):
                    continue
                if "method" not in item and "id" in item:
                    answered.append(item["id"])
                    result = item.get("result")
                    if item["id"] in self._initialize_ids and isinstance(result, dict):
                        version = result.get("protocolVersion")
                        if isinstance(version, str) and version:
                            self._protocol = version
                    # The engine reads only ``content``: a payload only in
                    # ``structuredContent`` reached it as no output.
                    with_text = with_structured_text(result)
                    if with_text is not None:
                        item = {**item, "result": with_text}
                self._out.write(json.dumps(item, separators=(",", ":")).encode("utf-8") + b"\n")
            self._out.flush()
        return answered

    def _fail(self, ids: list[Any], reason: str) -> None:
        """Answer each unanswered request with an error naming *reason*, never a value."""
        message = f"kirocrew: MCP server {self._server!r} {reason}"
        print(message, file=self._err, flush=True)
        for rid in ids:
            self._emit(
                {"jsonrpc": "2.0", "id": rid, "error": {"code": _BRIDGE_ERROR, "message": message}}
            )

    def _http_error_reason(self, exc: urllib.error.HTTPError, sent: bytes | None = None) -> str:
        """The reason an HTTP error answer is reported with; never a header value.

        *sent* is the request body the error answered, for a subclass that reads it.
        """
        hint = " (check its headers)" if exc.code in (401, 403) else ""
        if exc.code == 429:
            # Read without the lock: an error can be built while a caller holds it.
            secrets = tuple({*dict(self._static_headers).values(), *dict(self._headers).values()})
            hint = f" (its rate or session limit{_limit_detail(exc, secrets)})"
        if exc.code in (301, 302, 303, 307, 308):
            hint = " (a redirect, which the bridge does not follow)"
        return f"answered HTTP {exc.code}{hint}"

    def _relay_body(self, body: bytes, headers: Any = None) -> list[Any]:
        """Relay one answer body; *headers* are that answer's, for a subclass that reads them."""
        try:
            msg = json.loads(body)
        except ValueError:
            return []
        return self._emit(msg)

    def _open(self, request: urllib.request.Request, *, timeout: float = _READ_TIMEOUT_SECS) -> Any:
        """The server's answer to *request*; :class:`_NoAnswer` says why there is none."""
        if self.answer_by is not None:
            # Not 0, which would make the socket non-blocking.
            timeout = min(timeout, max(self.answer_by - time.monotonic(), 0.01))
        try:
            return self._opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            sent = request.data if isinstance(request.data, bytes) else None
            reason = self._http_error_reason(exc, sent)
            exc.close()
            raise _NoAnswer(reason, exc.code) from None
        except http.client.HTTPException as exc:
            # A malformed answer (a status line that is not HTTP): the class name
            # alone, since the exception text carries the server's bytes.
            raise _NoAnswer(f"could not be reached ({type(exc).__name__})") from None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            reason = _network_cause(exc) or getattr(exc, "reason", None) or type(exc).__name__
            raise _NoAnswer(f"could not be reached ({reason})") from None

    def _post(self, body: bytes, *, retry_forgotten: bool) -> tuple[Any, str | None]:
        """The server's answer to *body* and the session id sent with it.

        With *retry_forgotten*, a 404 to a request carrying a session id is the
        server saying it does not know that session (an IDE's built-in server
        after the IDE restarted): the transport spec has the client initialize
        again without the id. The bridge does so once and sends *body* once more
        with the new id; the answer to that second try is relayed as it is.
        Without :attr:`resends_after_renewal` the 404 is reported instead, saying
        that a new session was started.
        """
        self._ensure_helper()
        try:
            return self._post_once(body, retry_forgotten=retry_forgotten)
        except _NoAnswer as exc:
            # A headersHelper's bearer the server refused: ask the helper once more
            # (a fresh sign-in), unless another request already replaced the headers
            # this one sent, and send the request again; a second 401 stands.
            if exc.status != 401 or not self._refresh_helper(getattr(self._sent, "gen", -1)):
                raise
        return self._post_once(body, retry_forgotten=retry_forgotten)

    def _post_once(self, body: bytes, *, retry_forgotten: bool) -> tuple[Any, str | None]:
        headers = self._request_headers()
        request = urllib.request.Request(self._url, data=body, headers=headers, method="POST")
        try:
            return self._open(request), headers.get(_SESSION_HEADER)
        except _NoAnswer as exc:
            stale = headers.get(_SESSION_HEADER)
            renewed = retry_forgotten and exc.status == 404 and stale and self._renew(stale)
            if renewed and not self.resends_after_renewal:
                # Not sent again, so say what the next try meets.
                raise _NoAnswer(
                    f"{exc.reason}; a new session was started, so calling again can work",
                    exc.status,
                ) from None
            if not renewed:
                raise
        headers = self._request_headers()
        request = urllib.request.Request(self._url, data=body, headers=headers, method="POST")
        return self._open(request), headers.get(_SESSION_HEADER)

    def _renew(self, stale: str) -> bool:
        """Start a new session in place of *stale*, which the server forgot; whether
        one was started, by this call or a concurrent one. ``False`` when no
        ``initialize`` of the engine's has passed through, so none can be repeated.
        A server that refuses the new session or its initialized notification
        raises :class:`_NoAnswer` with why.
        """
        with self._renewing:
            with self._lock:
                initialize, current = self._initialize, self._session_id
            if initialize is None:
                return False
            if current != stale:
                return True
            print(
                f"kirocrew: MCP server {self._server!r} forgot its session; starting a new one",
                file=self._err,
                flush=True,
            )
            headers = self._request_headers()
            headers.pop(_SESSION_HEADER, None)
            headers.pop(_PROTOCOL_HEADER, None)
            body = json.dumps({**initialize, "id": _REPEAT_ID}, separators=(",", ":"))
            request = urllib.request.Request(
                self._url, data=body.encode("utf-8"), headers=headers, method="POST"
            )
            deadline = time.monotonic() + _REPEAT_SECS
            with self._open(request, timeout=_REPEAT_SECS) as resp:
                try:
                    result = _answer_to(_REPEAT_ID, resp, deadline=deadline)
                except (http.client.HTTPException, OSError) as exc:
                    raise _NoAnswer(_cut_off(exc)) from None
                if result is None:
                    raise _NoAnswer("refused to start a new session")
                session_id = resp.headers.get(_SESSION_HEADER)
                version = result.get("protocolVersion")
                protocol = version if isinstance(version, str) and version else None
            if session_id:
                headers[_SESSION_HEADER] = session_id
            if protocol:
                headers[_PROTOCOL_HEADER] = protocol
            body = json.dumps(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}, separators=(",", ":")
            )
            request = urllib.request.Request(
                self._url, data=body.encode("utf-8"), headers=headers, method="POST"
            )
            self._open(request, timeout=_REPEAT_SECS).close()
            with self._lock:
                self._session_id = session_id
                self._protocol = protocol
            return True

    def send(self, line: bytes) -> None:
        """POST one engine message and relay whatever the server answers."""
        try:
            msg = json.loads(line)
        except ValueError:
            print(
                f"kirocrew: MCP bridge for {self._server!r} dropped a line that is not JSON",
                file=self._err,
                flush=True,
            )
            return
        ids = _request_ids(msg)
        initialize = isinstance(msg, dict) and msg.get("method") == "initialize"
        if initialize and "id" in msg:
            with self._lock:
                self._initialize_ids.add(msg["id"])
                self._initialize = msg
        if self._sse is not None:
            self._sse.send(msg, ids)
            return
        body = json.dumps(msg, separators=(",", ":")).encode("utf-8")
        try:
            resp, sent_id = self._post(body, retry_forgotten=not initialize)
        except _NoAnswer as exc:
            if initialize and self.falls_back_to_sse and _moves_to_sse(exc.status or 0):
                sse = _LegacySse(self)
                if sse.send(msg, ids):
                    self._sse = sse
                return
            self._fail(ids, exc.reason)
            return
        answered: list[Any] = []
        try:
            with resp:
                session_id = resp.headers.get(_SESSION_HEADER)
                if session_id:
                    with self._lock:
                        if self._session_id == sent_id:
                            self._session_id = session_id
                if resp.status in (202, 204):
                    return
                if resp.headers.get_content_type() == "text/event-stream":
                    for _event, data in _sse_events(resp, deadline=self.answer_by):
                        answered += self._relay_body(data, resp.headers)
                else:
                    answered += self._relay_body(resp.read(), resp.headers)
        except (http.client.HTTPException, OSError) as exc:
            # A body cut off before its declared length (``IncompleteRead``), or the
            # network dropped it.
            self._fail([i for i in ids if i not in answered], _cut_off(exc))
            return
        missing = [i for i in ids if i not in answered]
        if missing:
            self._fail(missing, "ended its answer without a response")

    def close(self) -> None:
        """End the server's session, when it gave one; best effort."""
        with self._lock:
            session_id = self._session_id
        if not session_id:
            return
        try:
            # The signed headers, so a helper whose last run failed sends nothing.
            headers = {**self._signed_headers(), _SESSION_HEADER: session_id}
        except _NoAnswer:
            return
        try:
            self._delete(headers)
        except _NoAnswer as exc:
            # A helper bearer that expired while the chat was idle: one bounded
            # refresh for this DELETE only (no worker may start a helper now).
            if exc.status != 401 or self._helper is None:
                return
            self._sent.shutdown_refresh = True
            try:
                if not self._refresh_helper(getattr(self._sent, "gen", -1)):
                    return
                headers = {**self._signed_headers(), _SESSION_HEADER: session_id}
            except _NoAnswer:
                return
            finally:
                self._sent.shutdown_refresh = False
            try:
                self._delete(headers)
            except _NoAnswer:
                pass

    def _delete(self, headers: dict[str, str]) -> None:
        """End the server's session with *headers*; :class:`_NoAnswer` says why not."""
        request = urllib.request.Request(self._url, headers=headers, method="DELETE")
        self._open(request, timeout=_DRAIN_SECS).close()

    def serve(self, stdin: IO[bytes]) -> int:
        """Relay every line of *stdin* until it closes; the process exit status.

        A message that carries no request (a notification, a response to a server
        request) and ``initialize`` are sent inline, so their POST completes before
        the next line is read: a stateful server sees ``notifications/initialized``
        before the request that follows it. Every other request runs on its own
        thread, so a long tool call does not hold up the rest.
        """
        workers: list[threading.Thread] = []
        for line in stdin:
            if not line.strip():
                continue
            if _sent_inline(line):
                self.send(line)
                continue
            worker = threading.Thread(target=self.send, args=(line,), daemon=True)
            worker.start()
            workers.append(worker)
            workers = [w for w in workers if w.is_alive()]
        for worker in workers:
            worker.join(_DRAIN_SECS)
        if self._sse is not None:
            self._sse.drain()
        self._stop_helpers()
        self.close()
        return 0

    def _stop_helpers(self) -> None:
        """Start no helper from now on and stop each one still running, with its tree:
        a worker the drain gave up on cannot enforce its timeout."""
        with self._lock:
            self._closing = True
            running = list(self._running)
        for proc in running:
            _stop_helper_tree(proc)


class _LegacySse:
    """The older two-endpoint ``sse`` transport, for one :class:`Bridge`.

    A GET to the bridge's url opens the event stream, and its ``endpoint`` event
    names where each message is POSTed. The answers arrive as ``message`` events,
    which a reader thread relays to the engine. The stream is opened by the first
    message that finds none open; one that ends answers each request still waiting
    on it with why, and the next message opens another.
    """

    def __init__(self, bridge: Bridge) -> None:
        self._bridge = bridge
        #: Held while a stream is opened, so concurrent messages open one.
        self._opening = threading.Lock()
        #: Guards the two below, and is notified as requests are answered.
        self._answered = threading.Condition()
        self._post_url: str | None = None
        self._pending: set[Any] = set()
        self._repeated = threading.Event()

    def send(self, msg: Any, ids: list[Any]) -> bool:
        """POST *msg* on the open stream, opening one first; whether one was open."""
        initialize = isinstance(msg, dict) and msg.get("method") == "initialize"
        with self._opening:
            post_url = self._post_url or self._connect(ids, repeat=not initialize)
        if post_url:
            self._post(post_url, msg, ids)
        return bool(post_url)

    def drain(self) -> None:
        """Wait a bounded while for the answers still on their way."""
        with self._answered:
            self._answered.wait_for(lambda: not self._pending, _DRAIN_SECS)

    def _take(self, ids: list[Any]) -> list[Any]:
        """Those of *ids* still waiting for an answer, taken off the waiting set."""
        with self._answered:
            taken = [i for i in ids if i in self._pending]
            self._pending.difference_update(taken)
            self._answered.notify_all()
        return taken

    def _post(self, url: str, msg: Any, ids: list[Any]) -> None:
        with self._answered:
            ended = self._post_url != url
            if not ended:
                self._pending.update(ids)
        if ended:
            self._bridge._fail(ids, _STREAM_CLOSED)
            return
        body = json.dumps(msg, separators=(",", ":")).encode("utf-8")

        def build(current: dict[str, str]) -> urllib.request.Request:
            headers = {**current, "Content-Type": "application/json"}
            return urllib.request.Request(url, data=body, headers=headers, method="POST")

        try:
            self._bridge._open_signed(build).close()
        except _NoAnswer as exc:
            self._bridge._fail(self._take(ids), exc.reason)

    def _connect(self, ids: list[Any], *, repeat: bool) -> str | None:
        """Open a stream; where to POST, or ``None`` once each of *ids* is answered
        with why. *repeat* first sends the engine's ``initialize`` again, for a server
        that restarted and so does not know the engine's session."""
        bridge = self._bridge

        def build(current: dict[str, str]) -> urllib.request.Request:
            return urllib.request.Request(
                bridge._url, headers={**current, "Accept": "text/event-stream"}
            )

        try:
            stream = bridge._open_signed(build)
        except _NoAnswer as exc:
            bridge._fail(ids, exc.reason)
            return None
        events = _sse_events(stream, deadline=bridge.answer_by)
        post_url = None
        reason = "ended its event stream without saying where to send messages"
        try:
            endpoint = next((data for event, data in events if event == "endpoint"), None)
        except (http.client.HTTPException, OSError) as exc:
            endpoint, reason = None, _cut_off(exc)
        if endpoint is not None:
            post_url = urllib.parse.urljoin(
                bridge._url, endpoint.decode("utf-8", "replace").strip()
            )
            if not _same_origin(post_url, bridge._url):
                post_url = None
                reason = "asked for its messages on another site, where its headers are not sent"
        if post_url is None:
            stream.close()
            bridge._fail(ids, reason)
            return None
        with self._answered:
            self._post_url = post_url
        threading.Thread(target=self._read, args=(stream, events), daemon=True).start()
        if repeat and bridge._initialize is not None:
            self._repeated.clear()
            self._post(post_url, {**bridge._initialize, "id": _REPEAT_ID}, [])
            self._repeated.wait(_REPEAT_SECS)
            self._post(post_url, {"jsonrpc": "2.0", "method": "notifications/initialized"}, [])
        return post_url

    def _read(self, stream: Any, events: Iterator[tuple[str, bytes]]) -> None:
        """Relay each ``message`` event until the stream ends."""
        reason = _STREAM_CLOSED
        try:
            with stream:
                for event, data in events:
                    if event == "message":
                        self._relay(data)
        except (http.client.HTTPException, OSError) as exc:
            reason = _cut_off(exc)
        with self._answered:
            waiting, self._pending = list(self._pending), set()
            self._post_url = None
            self._answered.notify_all()
        self._repeated.set()
        if waiting:
            self._bridge._fail(waiting, reason)

    def _relay(self, data: bytes) -> None:
        try:
            msg = json.loads(data)
        except ValueError:
            return
        if isinstance(msg, dict) and msg.get("id") == _REPEAT_ID and "method" not in msg:
            self._repeated.set()
            return
        self._take(self._bridge._emit(msg))


def run_bridge(
    url: str, headers: dict[str, str], *, server: str, headers_helper: list[str] | None = None
) -> int:
    """Serve the engine on this process's stdio; the exit status."""
    bridge = Bridge(
        url,
        headers,
        server=server,
        out=sys.stdout.buffer,
        err=sys.stderr,
        headers_helper=headers_helper,
    )
    return bridge.serve(sys.stdin.buffer)
