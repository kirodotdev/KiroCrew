"""The app backend's client for the gateway's ``_sel`` route (``apps/sel_routes.py``).

A spawned backend holds only its per-app secret (``KIROCREW_PROXY_SECRET``), never
the SEL MAC key. It trades the secret for the app-scoped token at
``POST /api/apps/{app}/token`` and posts each audit row to
``POST /api/apps/{app}/_sel``; the gateway signs and appends the row.

``caller``, ``source`` and ``forwarded`` are accepted so the call sites written for
the gateway's own writer keep working, and are dropped: the gateway sets the actor
from the token, so a backend cannot name one.

Failure: ``critical=True`` is synchronous and raises :class:`SelClientError`, so the
caller refuses the action it could not audit. It does network I/O, so it never runs on a
thread that runs an event loop: there it raises at once, and an async caller moves the
write to a worker thread (``asyncio.to_thread``). Anything else is queued and sent from
one daemon thread, retried twice (every second for the first minute after the client is
built, while the gateway may not serve yet), then dropped with a warning; the backend never falls
back to loading the key.

Three writers exist, as only ``log_api_access`` is on the route's allowlist:
``log_api_access``, ``log_tool_invocation`` (an ``api_access`` row with the
operation ``tool.<name>``, never the gateway's ``tool_invocation`` kind) and ``log``
(a whole event as an ``api_access`` row, operation ``security.<event_type>``). Every
operation goes through :func:`normalize_operation` and the row is kept. Any other ``log_*``
method (``log_sel_rotation`` ...) warns once and writes nothing. ``log_governance_decision``
and ``log_governance_degraded`` are translated into app-attributed ``api_access`` rows
(operation ``governance.decision`` / ``governance.degraded``; no new event kind).
At exit a bounded drain sends what is queued and warns with the count it could not.
``outcome``, ``resources`` and ``error`` go through the writer's own ``_redact_and_clip``
(redact, then clip to 500 characters) before a row is queued or sent, so no field can
push the body past the route's 16 KiB cap and cost the row.
Requests go through ``loopback_urlopen``: no system proxy, no redirect.
shortcut: stdlib ``urllib`` and one thread; upgrade if a backend writes more than a
few rows a second.
"""

from __future__ import annotations

import asyncio
import atexit
import http.client
import json
import logging
import os
import queue
import re
import signal
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import weakref
from collections.abc import Callable
from typing import Any

from kiro_crew.constants import (
    KIROCREW_SEL_ROUTE_ENV,
    KIROCREW_SPAWNED_ENV,
    KIROCREW_SPAWNED_VALUE,
)
from kiro_crew.loopback_http import loopback_urlopen
from kiro_crew.sel import SecurityEvent, _redact_and_clip

logger = logging.getLogger(__name__)

#: An app token's link window is 300 s (``token_auth_tokens.py`` ``LINK_WINDOW_SECS``);
#: renew before that.
_TOKEN_MAX_AGE = 240.0
_RETRY_DELAYS = (0.2, 1.0)
#: A backend can start before the gateway serves HTTP: the boot pass spawns backends first,
#: so startup hooks find theirs running, and the listener accepts after it. For this long
#: after the client is built a queued row that the gateway did not take is retried every
#: ``_BOOT_RETRY_SECS`` instead of dropped after two retries. The window follows the
#: restart's ready wait (60 s, "a boot needs 25-35s, so the default carries margin",
#: ``cli_server_restart._RESTART_READY_TIMEOUT_DEFAULT``). A CRITICAL write is not retried
#: here: it raises at once, so its action is refused until the gateway serves.
_BOOT_WINDOW_SECS = 60.0
_BOOT_RETRY_SECS = 1.0

#: How long the exit drain waits for the queue before it gives up and counts the rest.
_EXIT_DRAIN_SECS = 3.0
#: How long a SIGTERM waits for the queue before the process ends as it would have.
_SIGTERM_DRAIN_SECS = 2.0
_QUEUE_MAX = 1000
_TOOL_NAME_UNSAFE = re.compile(r"[^a-z0-9_.-]")
_OPERATION_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]")
#: An operation before the ``<app>.`` prefix (an app name is at most 64 characters too, so
#: the stored value stays under the shared 500-character clip).
_OPERATION_MAX = 64


def _on_running_loop() -> bool:
    """Whether the calling thread is running an asyncio event loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def normalize_operation(operation: object) -> str:
    """The operation as stored: credentials are redacted first, then every character
    outside ``[A-Za-z0-9_.-]`` becomes ``_``, clipped to 64 characters, ``unnamed`` when
    nothing is left.

    Redaction runs before normalization because the redactor reads delimiters
    (``password=``, ``Bearer <token>``, ``user:pass@host``) that normalization removes.
    The client and the ``_sel`` route both call this, so no credential, newline or
    control character reaches a text view of the log. Neither logs the raw value.
    """
    redacted = _redact_and_clip(str(operation))
    return _OPERATION_UNSAFE.sub("_", redacted)[:_OPERATION_MAX] or "unnamed"


def _platform_redact(text: str) -> str:
    """The active platform policy's redaction, as ``log_governance_decision`` applies it."""
    # Lazy: platform.context imports security, which imports sel (a cycle at load).
    from kiro_crew.platform.context import redact_via_context

    return redact_via_context(text)


class SelClientError(RuntimeError):
    """The gateway did not take the row."""


_clients: dict[tuple[str, str, str], SelClient] = {}
#: Every client built, cached or not, so a test teardown can stop each one's sender.
_live_clients: weakref.WeakSet[SelClient] = weakref.WeakSet()
_clients_lock = threading.Lock()


#: The process id of the backend that owns the route client. The first process that
#: holds the backend variables writes its own id here; a child or a relaunched process
#: inherits the variables and this id, finds a different id than its own, and keeps the
#: real writer. shortcut: the claim is made when this module loads or ``from_env`` first
#: runs, so a child that loads it before its parent has, claims for itself; upgrade if a
#: backend starts such children before it audits anything.
KIROCREW_SEL_CLIENT_PID_ENV = "KIROCREW_SEL_CLIENT_PID"


def _drain_on_sigterm(signum: int, _frame: Any) -> None:
    """End the process as an unhandled SIGTERM does, after a bounded send of what is queued.

    A process that ends on the default SIGTERM runs no ``atexit`` hook, so rows still in a
    queue would vanish without a word: a backend's ordinary stop is that signal.
    """
    deadline = time.monotonic() + _SIGTERM_DRAIN_SECS
    for client in list(_live_clients):
        client.flush_at_exit(max(0.0, deadline - time.monotonic()))
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)


def _drain_queue_on_sigterm() -> None:
    """Install the drain when SIGTERM is at its default; a handler the backend set stays.

    Signal handlers can only be set from the main thread, so a client built on another one
    leaves it to the module load, which runs on the thread that imported it.
    """
    if threading.current_thread() is not threading.main_thread():
        return
    try:
        if signal.getsignal(signal.SIGTERM) is signal.SIG_DFL:
            signal.signal(signal.SIGTERM, _drain_on_sigterm)
    except (ValueError, OSError):  # no signal support here: the exit hook is all there is
        return


def _backend_key() -> tuple[str, str, str] | None:
    """The app name, origin and secret of a spawned backend, or None without all of them.

    The origin and the secret alone do not make a route: the gateway sets
    ``KIROCREW_SEL_ROUTE`` only for an app that also holds the owner-enable marker, and
    without the marker the route would answer 403 to every row.
    """
    env = os.environ
    key = (
        env.get("KIROCREW_APP_NAME", "").strip(),
        env.get("KIROCREW_GATEWAY_ORIGIN", "").strip(),
        env.get("KIROCREW_PROXY_SECRET", ""),
    )
    if (
        env.get(KIROCREW_SPAWNED_ENV) != KIROCREW_SPAWNED_VALUE
        or not env.get(KIROCREW_SEL_ROUTE_ENV)
        or not all(key)
    ):
        return None
    return key


def _owns_client() -> bool:
    """Whether this process is the backend that owns the route client.

    The first process to ask claims it by writing its id; any other process holding the
    same variables reads a different id.
    """
    claimed = os.environ.setdefault(KIROCREW_SEL_CLIENT_PID_ENV, str(os.getpid()))
    return claimed == str(os.getpid())


def _reclaim_after_fork() -> None:
    """In a Python fork of the backend (or of a fork that reclaimed it), claim a fresh client.

    Runs in the child right after ``os.fork``, and only when the process that forked owned
    the client: the claim then names the parent's id. The child takes it for its own id and
    leaves every client the parent built behind with no sender, no queued row and no exit
    hook (a row queued in the parent is the parent's to send, and its locks may have been
    held at the fork). The first ``from_env`` here builds a client of its own: no shared
    token, cookie or queue. A child that is exec'd runs no hook, finds the parent's id and
    keeps the real writer, and so does a fork of such a child.
    """
    global _clients_lock
    if os.environ.get(KIROCREW_SEL_CLIENT_PID_ENV) != str(os.getppid()):
        return
    _clients_lock = threading.Lock()
    for client in list(_live_clients):
        client._leave_after_fork()
    _clients.clear()
    os.environ[KIROCREW_SEL_CLIENT_PID_ENV] = str(os.getpid())


def from_env() -> SelClient | None:
    """The client for this process, or None when it is not a spawned app backend.

    A spawned backend carries the spawn marker, its app name, the gateway origin and
    its secret (``apps/backend.py``). Without all four it is not one, and the caller
    keeps the real writer. A process the backend started inherits all four, so the
    client is also pinned to the process that owns it (:func:`_owns_client`): a child
    keeps the real writer too. One client per process, so the token and the queue are
    shared.
    """
    key = _backend_key()
    if key is None or not _owns_client():
        return None
    with _clients_lock:
        if key not in _clients:
            _clients[key] = SelClient(*key)
        return _clients[key]


class SelClient:
    """Same keyword names as the gateway's ``log_api_access`` writer, minus the actor."""

    def __init__(self, app: str, origin: str, secret: str, *, timeout: float = 5.0) -> None:
        if urllib.parse.urlsplit(origin).scheme not in ("http", "https") or not secret:
            raise ValueError("a gateway origin and the app secret are required")
        self._app, self._secret, self._timeout = app, secret, timeout
        _drain_queue_on_sigterm()
        self._origin = origin.rstrip("/")
        self._token = ""
        self._minted = 0.0
        # The session cookie the gateway sets when it exchanges the link token on the first
        # row: later rows send it and so create no session of their own.
        self._cookie = ""
        self._lock = threading.Lock()
        self._token_lock = threading.Lock()
        self._exchange_lock = threading.Lock()  # one first exchange at a time (``_attempt``)
        self._queue: queue.Queue[dict[str, object]] = queue.Queue(_QUEUE_MAX)
        self._worker: threading.Thread | None = None
        self._unsupported_seen: set[str] = set()
        self._born = time.monotonic()  # the boot window runs from here
        # Rows put on the queue and rows the sender has finished, in step: a critical write
        # waits for the rows accepted before it (``_accepted`` when it asks), not for a
        # queue that traffic arriving after it keeps non-empty.
        self._seq_lock = threading.Lock()
        self._accepted = 0
        self._finished = 0
        _live_clients.add(self)

    def log_api_access(
        self,
        *,
        operation: str,
        outcome: str,
        resources: str = "",
        error: str = "",
        critical: bool = False,
        caller: str = "",
        source: str = "",
        forwarded: bool | None = None,
        app: str = "",
    ) -> None:
        # ``app`` is accepted and ignored: the gateway names the app from its token, so a
        # backend cannot claim another one. Shared code (the AWS consent audit) passes it.
        # An operation the SDK qualified with ``<app>.`` loses that prefix here: the route
        # adds it back, always. Only this entry takes the SDK's names; the writers below
        # (tool, security, governance rows) submit their own category through ``_log_row``.
        self._log_row(
            str(operation).removeprefix(f"{self._app}."), outcome, resources, error, critical
        )

    def _log_row(
        self, operation: str, outcome: str, resources: str, error: str, critical: bool
    ) -> None:
        """One ``api_access`` row, the operation as given (normalized, never stripped)."""
        self._submit(
            "log_api_access",
            {"operation": normalize_operation(operation), "outcome": outcome},
            resources,
            error,
            critical,
        )

    def log_tool_invocation(
        self,
        *,
        tool_name: str,
        outcome: str,
        resources: str = "",
        error: str = "",
        critical: bool = False,
        request_id: str | int = "",
        downstream_service: str = "",
        tool_kind: str = "",
        metadata: dict[str, Any] | None = None,
        **_gateway_only: Any,
    ) -> None:
        """A tool use as an app row: operation ``tool.<name>``, filed as ``<app>.tool.<name>``.

        ``session_key``, ``agent`` and ``source`` are what the gateway's own writer takes; a
        backend cannot set them, so they are accepted and dropped. The request id,
        downstream service, tool kind and metadata items are app-supplied details: they
        lead ``resources`` as ``key=value`` (each redacted), so a pending row and its result
        pair up and a target is not lost. The name is a call site's own label (never user
        text), redacted first (a credential-shaped name must be redacted before it is
        lower-cased or clipped), then folded to the route's charset and length so its
        wording never costs the row.
        """
        redacted = _redact_and_clip(str(tool_name))
        name = _TOOL_NAME_UNSAFE.sub("_", redacted.lower())[:59] or "unnamed"
        details = {
            "request_id": request_id,
            "downstream_service": downstream_service,
            "tool_kind": tool_kind,
        }
        parts = [f"{k}={_redact_and_clip(str(v))}" for k, v in details.items() if v != ""]
        if resources:
            parts.append(str(resources))
        parts += [f"{k}={_redact_and_clip(str(v))}" for k, v in (metadata or {}).items()]
        self._log_row(f"tool.{name}", outcome, " ".join(parts), error, critical)

    def log(self, event: SecurityEvent, *, critical: bool = False, **_gateway_only: Any) -> None:
        """A whole security event as an app row: operation ``security.<event_type>``.

        Still an ``api_access`` row, no new event kind. ``resources`` and the
        ``metadata`` items (as ``key=value``) go through the writer's own redact-then-clip,
        and the event's ``operation`` (the command or tool the event is about) leads the
        row's resources so a grant row names what it granted; the actor, ``agent``,
        ``source`` and ids are what the gateway sets and are dropped.
        A ``deny_exception`` is always critical: the grant waits for the write and the
        caller refuses it when the row is not taken.
        """
        parts = [f"operation={_redact_and_clip(str(event.operation))}"] if event.operation else []
        if event.resources:
            parts.append(str(event.resources))
        parts += [
            f"{key}={_redact_and_clip(str(value))}" for key, value in (event.metadata or {}).items()
        ]
        self._log_row(
            f"security.{event.event_type}",
            event.outcome,
            " ".join(parts),
            event.error,
            critical or event.event_type == "deny_exception",
        )

    def log_governance_decision(
        self,
        *,
        tool_name: str,
        outcome: str,
        scope: str = "",
        item: str = "",
        rule: str = "",
        layer: str = "",
        reason: str = "",
        critical: bool = False,
        redact: Callable[[str], str] | None = None,
        **_gateway_only: Any,
    ) -> None:
        """A governance decision as an app row: operation ``governance.decision``.

        Still an ``api_access`` row, no new event kind. The details go in ``resources``
        (redacted then clipped like every field). The tool name, item and reason pass
        first through the platform redactor (*redact*, or ``redact_via_context``), as the
        gateway's own writer does, so a credential only a loaded companion recognizes is
        not stored. ``session_key`` and ``agent`` are what that writer takes and are dropped.
        """
        _redact = redact or _platform_redact
        self._governance(
            "decision", outcome, critical, tool=_redact(tool_name), scope=scope,
            item=_redact(item) if item else "", rule=rule, layer=layer,
            reason=_redact(reason) if reason else "",
        )  # fmt: skip

    def log_governance_degraded(
        self,
        *,
        chokepoint: str,
        scope: str = "",
        app: str = "",
        reason: str = "",
        failed_closed: bool = False,
        **_gateway_only: Any,
    ) -> None:
        """A chokepoint that degraded, as an app row: operation ``governance.degraded``.

        A fail-closed incident is a critical row, as the gateway's own writer makes it:
        it is sent before this returns, and a row the gateway did not take raises.
        """
        self._governance(
            "degraded", "failed_closed" if failed_closed else "failed_open", failed_closed,
            chokepoint=chokepoint, scope=scope, app=app,
            reason=_platform_redact(reason) if reason else "",
        )  # fmt: skip

    def _governance(self, kind: str, outcome: str, critical: bool, **details: str) -> None:
        resources = " ".join(f"{k}={v}" for k, v in details.items() if v)
        self._log_row(f"governance.{kind}", outcome, resources, "", critical)

    def __getattr__(self, name: str) -> Any:
        """A gateway-only writer (``log_sel_rotation`` ...) warns once, never raises.

        Shared code that runs inside a backend may call one; the route has no such kind,
        so the row is not written and the operator can see why. Anything else that is
        missing is a plain ``AttributeError``.
        """
        if not name.startswith("log_"):
            raise AttributeError(name)

        def _unsupported(*_a: Any, **_kw: Any) -> None:
            with self._lock:
                first = name not in self._unsupported_seen
                self._unsupported_seen.add(name)
            if first:
                logger.warning(
                    "app %s: %s is gateway-only; the row was not written", self._app, name
                )

        return _unsupported

    def _submit(
        self,
        method: str,
        kwargs: dict[str, object],
        resources: str,
        error: str,
        critical: bool,
    ) -> None:
        # The writer's own redact-then-clip (500 characters), applied before the row is
        # queued or sent: an unclipped field can pass the route's 16 KiB body cap, and a 413
        # is a hard failure that drops the row. Redact first, so a key straddling the clip
        # point is replaced whole rather than left as a prefix.
        kwargs["outcome"] = _redact_and_clip(str(kwargs["outcome"]))
        if resources:
            kwargs["resources"] = _redact_and_clip(str(resources))
        if error:
            kwargs["error"] = _redact_and_clip(str(error))
        if critical:
            kwargs["critical"] = True
            body: dict[str, object] = {"method": method, "kwargs": kwargs, "relative": True}
            if _on_running_loop():
                # The write is synchronous network I/O and would stall every task on this
                # loop, so it is refused: the caller denies the action it could not audit.
                # An async caller runs the write with ``asyncio.to_thread``.
                raise SelClientError("a critical audit write must not run on an event loop")
            # Rows queued before this one land first. If they have not by the bound, the
            # critical row is not sent ahead of them: the caller refuses the action it
            # could not audit in order, as it does for any critical write that fails.
            with self._seq_lock:
                earlier = self._accepted
            if not self._wait_for_queue(_EXIT_DRAIN_SECS, upto=earlier):
                raise SelClientError("earlier audit rows are still queued")
            self._send(body)
            return
        # One id per queued row, kept across retries: a retry after a response lost in
        # transit is dropped by the gateway instead of written twice.
        self._enqueue(
            {"method": method, "kwargs": kwargs, "id": uuid.uuid4().hex, "relative": True}
        )

    def _enqueue(self, body: dict[str, object]) -> None:
        # The put and the count are one step under the lock: a critical write that reads the
        # count sees only rows the queue took, and the sender's own count of finished rows
        # (taken under the same lock) cannot run ahead of it.
        with self._seq_lock:
            try:
                self._queue.put_nowait(body)
            except queue.Full:
                logger.warning("app %s: audit row dropped (queue full)", self._app)
                return
            self._accepted += 1
        with self._lock:
            if self._worker is None:
                worker = threading.Thread(target=self._drain, name="sel-client", daemon=True)
                # Kept only once it runs: a start() that fails (no thread left) leaves
                # ``_worker`` unset, so the next row tries again instead of queuing forever.
                worker.start()
                self._worker = worker
                # A daemon sender dies with the process: drain what is queued, bounded.
                atexit.register(self.flush_at_exit)

    def _wait_for_queue(self, budget: float, upto: int | None = None) -> bool:
        """Wait up to *budget* seconds; whether the wait was met.

        By default for the queue to empty. With *upto*, only for the first *upto* rows
        accepted to be finished: rows that arrive after them do not count.
        """
        deadline = time.monotonic() + budget

        def pending() -> bool:
            if upto is None:
                return bool(self._queue.unfinished_tasks)
            with self._seq_lock:
                return self._finished < upto

        while pending() and time.monotonic() < deadline:
            time.sleep(0.05)
        return not pending()

    def flush_at_exit(self, budget: float = _EXIT_DRAIN_SECS) -> None:
        """Wait up to *budget* seconds for the queue to empty, then say what was lost."""
        self._wait_for_queue(budget)
        if left := self._queue.unfinished_tasks:
            logger.warning("app %s: %d audit row(s) not sent at exit", self._app, left)

    def _leave_after_fork(self) -> None:
        """In a forked child: this client belongs to the parent. Stop it from acting here."""
        atexit.unregister(self.flush_at_exit)
        self._queue = queue.Queue(_QUEUE_MAX)
        self._worker = None
        self._seq_lock = threading.Lock()
        self._accepted = self._finished = 0
        self._lock = threading.Lock()
        self._token_lock = threading.Lock()
        self._exchange_lock = threading.Lock()

    def close(self, budget: float = _EXIT_DRAIN_SECS) -> None:
        """Send what is queued (bounded), stop the sender, join it and drop its exit hook.

        A row queued afterwards starts a new sender, which registers the hook again.
        """
        if self._queue.unfinished_tasks:
            self._wait_for_queue(budget)
        with self._lock:
            worker, self._worker = self._worker, None
        if worker is not None:
            try:
                self._queue.put_nowait(None)  # type: ignore[arg-type]  # the stop mark
            except queue.Full:
                pass  # the budget ran out with rows queued: the daemon dies with the process
            else:
                worker.join(budget)
        atexit.unregister(self.flush_at_exit)

    def _drain(self) -> None:
        while True:
            body = self._queue.get()
            if body is None:  # ``close``
                self._queue.task_done()
                return
            try:
                self._send_with_retries(body)
            except Exception:  # noqa: BLE001 - the sender must never die: one bad row, one warning
                logger.warning("app %s: audit row dropped (unexpected error)", self._app)
                logger.debug("sel-client sender error", exc_info=True)
            finally:
                self._queue.task_done()
                with self._seq_lock:
                    self._finished += 1

    def _send_with_retries(self, body: dict[str, object]) -> None:
        delays = iter((*_RETRY_DELAYS, None))
        while True:
            try:
                self._send(body)
                return
            except SelClientError:
                # In the boot window the gateway may not be serving yet: keep trying
                # until it does, then fall back to the ordinary two retries.
                booting = time.monotonic() - self._born < _BOOT_WINDOW_SECS
                delay = _BOOT_RETRY_SECS if booting else next(delays)
                if delay is None:
                    logger.warning("app %s: audit row dropped", self._app)
                    return
                time.sleep(delay)

    def _send(self, body: dict[str, object]) -> None:
        """Post one row. Any refusal raises, so a write is never skipped silently.

        The first row presents the link token, which the gateway exchanges for a session
        cookie; later rows send that cookie first, however old the token is, so a row costs
        the gateway no new session and no mint. A link is minted only when there is no
        cookie, or the gateway refused it: a refusal drops the cookie and the token, and the
        row is sent once more after a new exchange.
        """
        for attempt in (0, 1):
            status, cookie, token, seen = self._attempt(body)
            if status == 204:
                return
            if status not in (401, 403) or attempt:
                break
            # Refused: the token may have expired or the app was restarted. Drop them only
            # if they are still the ones that were refused; another thread may have renewed.
            with self._token_lock:
                if self._cookie == cookie:
                    self._cookie = ""
                if self._token == (token or seen):
                    self._token = ""
        raise SelClientError(f"gateway answered {status}")

    def _attempt(self, body: dict[str, object]) -> tuple[Any, str, str, str]:
        """One post: ``(status, cookie sent, token sent, token held before)``.

        With a cookie the row goes at once, from any number of threads. Without one the
        first exchange runs alone: a writer that waits for it finds the cookie it set and
        sends that, so overlapping first writes make one gateway session, not one each.
        """
        with self._token_lock:
            cookie, seen = self._cookie, self._token
        if cookie:
            return self._post("/_sel", body, {"Cookie": cookie}), cookie, "", seen
        with self._exchange_lock:
            with self._token_lock:
                cookie = self._cookie
            if cookie:  # another writer's exchange ended while this one waited
                return self._post("/_sel", body, {"Cookie": cookie}), cookie, "", seen
            token = self._get_token()
            return self._post(f"/_sel?token={urllib.parse.quote(token)}", body, {}), "", token, seen

    def _get_token(self) -> str:
        # The sender thread and any number of worker threads (an async caller's
        # ``asyncio.to_thread`` critical write) share one token. The lock makes the read,
        # the mint and the store one step, so no thread sees a half-written token, and the
        # value returned is the local one, never a re-read of an attribute another thread
        # may clear. A stale token is refused by the gateway (401/403) and raises.
        with self._token_lock:
            if self._token and time.monotonic() - self._minted < _TOKEN_MAX_AGE:
                return self._token
            raw = self._post("/token", {}, {"X-App-Secret": self._secret}, want_body=True)
            token = raw.get("token") if isinstance(raw, dict) else None
            if not isinstance(token, str) or not token:
                raise SelClientError("token exchange refused")
            self._token, self._minted = token, time.monotonic()
            self._cookie = ""  # a new link token gets a new session on its first row
            return token

    def _keep_session_cookie(self, resp: Any) -> None:
        """Keep the ``mc_token_<port>`` session cookie of a response that set one."""
        headers = getattr(resp, "headers", None)
        get_all = getattr(headers, "get_all", None)
        for line in (get_all("Set-Cookie") if callable(get_all) else None) or []:
            name, _, rest = str(line).partition("=")
            value = rest.split(";", 1)[0]
            if re.fullmatch(r"mc_token_\d+", name) and value:
                with self._token_lock:
                    self._cookie = f"{name}={value}"
                return

    def _post(
        self,
        path: str,
        body: dict[str, object],
        headers: dict[str, str],
        *,
        want_body: bool = False,
    ) -> Any:
        timeout = self._timeout
        # UTF-8, not ``\uXXXX`` escapes: an astral character is 12 escaped bytes but 4 in
        # UTF-8, so three 500-character fields stay under the route's 16 KiB cap. A lone
        # surrogate (a surrogateescape path) becomes ``?`` instead of raising here.
        data = json.dumps(body, ensure_ascii=False).encode("utf-8", "replace")
        req = urllib.request.Request(  # noqa: S310 - scheme checked in __init__
            f"{self._origin}/api/apps/{urllib.parse.quote(self._app)}{path}",
            data=data,
            headers={"Content-Type": "application/json", **headers},
            method="POST",
        )
        try:
            # The gateway's own origin: no system proxy, no redirect (the secret goes only there).
            with loopback_urlopen(req, timeout=timeout) as resp:
                if want_body:
                    return json.loads(resp.read() or b"{}")
                self._keep_session_cookie(resp)
                return resp.status
        except urllib.error.HTTPError as exc:
            if want_body:
                raise SelClientError(f"token exchange answered {exc.code}") from None
            return exc.code
        except (OSError, ValueError, http.client.HTTPException) as exc:
            # HTTPException (``IncompleteRead``, ``RemoteDisconnected`` ...) is not an OSError.
            raise SelClientError(f"gateway unreachable: {type(exc).__name__}") from None


# A backend claims the client when it loads this module, before it can start a child.
if _backend_key() is not None:
    _owns_client()
    _drain_queue_on_sigterm()
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reclaim_after_fork)
