"""The live streams the dashboard holds open, and the gateway's log level.

``GET /api/logs`` (the in-memory ring buffer and its handler), ``GET`` and
``POST /api/logs/level``, and the ``GET /api/stream`` status SSE.

Served through :mod:`kiro_crew.dashboard.handlers.updates`, which callers and tests import
and patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import json
import logging
import sys
import threading

from aiohttp import web

from kiro_crew import shutdown_event
from kiro_crew.config.live import ConfigChange
from kiro_crew.config.loader import coerce_dict_section, update_config_locked
from kiro_crew.dashboard.app_credential_cutoff import app_credential_issued_at
from kiro_crew.dashboard.chat_utils import run_config_write
from kiro_crew.dashboard.handlers.updates_verdict import _display_local_version
from kiro_crew.dashboard.sse_event_scope import (
    _audit_allow_quietly,
    log_reader_refusal,
    log_scope_granted,
    reader_credential_lapsed,
    scope_note_for_app,
    status_frame_for_reader,
    stream_app,
    stream_reader_admission,
    unidentified_reader_refusal,
)
from kiro_crew.dashboard.state import DashboardState, chat_message_frame
from kiro_crew.dashboard.status_counts import cached_status_snapshot
from kiro_crew.dashboard.ws_event_scope import (
    DASHBOARD_USER_AUDITEE,
    audit_owner_only_withheld,
    owner_only_note,
)

logger = logging.getLogger("kiro_crew.dashboard.handlers.updates")


_SSE_INTERVAL_SECS = 5
#: Seconds an idle ``/api/logs`` reader waits before its keepalive.
_LOG_KEEPALIVE_SECS = 30


# ── Logs SSE ──


_LOG_LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
}


def apply_log_level(level_name: str, *, source: str) -> bool:
    """Set the ``kiro_crew`` logger to *level_name*; False when the name is unknown.

    The one place the runtime level changes, shared by the dashboard endpoint
    and the ``agent.log_level`` config applier so a ``kirocrew config set`` or
    an ``$EDITOR`` edit takes effect exactly like the Logs page toggle. The
    logger is the single level gate for every sink, ``gateway.log`` included:
    the file handler and the queue handler ``cli._setup_cli_logging`` installs
    carry no level of their own, so this one change reaches the file too.
    """
    name = str(level_name or "").upper()
    if name not in _LOG_LEVELS:
        return False
    root = logging.getLogger("kiro_crew")
    if root.level == _LOG_LEVELS[name]:
        return True
    root.setLevel(_LOG_LEVELS[name])
    logger.info("Log level changed to %s via %s", name, source)
    return True


def apply_log_level_from_config(change: ConfigChange) -> None:
    """Config applier for ``agent.log_level``: push the written level to the logger.

    Registered by ``server.py`` at boot next to the other appliers that outlive
    a request, so a write from any writer reaches the logger.
    """
    if not change.touched("agent.log_level"):
        return
    level = change.new.agent.log_level
    if not apply_log_level(level, source="config"):
        logger.warning("agent.log_level %r is not a level name; runtime level unchanged", level)


async def api_log_level(request: web.Request) -> web.Response:
    """POST /api/logs/level — change the kiro_crew logger level at runtime.

    Also persists the new level to config so it survives restarts, so a dashboard
    session that is neither the owner nor an admitted teammate is refused first.
    While ``config.local.json`` sets ``agent.log_level`` a change is refused with
    ``409 config_overlay_owned``: neither the level nor the config moves.
    """
    from kiro_crew.dashboard.handlers._shared import (
        body_not_object_error,
        require_owner_for_dashboard_caller,
    )

    denied = await require_owner_for_dashboard_caller(request, "logs.level")
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)

    if (not_object := body_not_object_error(body)) is not None:
        return not_object
    level_name = body.get("level", "")
    if not isinstance(level_name, str):
        return web.json_response(
            {"error": "level must be a string", "code": "invalid_field_type"}, status=400
        )
    level_name = level_name.upper()
    if level_name not in _LOG_LEVELS:
        return web.json_response({"error": f"invalid level: {level_name}"}, status=400)
    # 409, nothing written and the level left as it is, while config.local.json sets
    # the key: it merges over config.json, so the next start would run the overlay's
    # level (the Settings save's answer, ``core_config_patch``).
    from kiro_crew.config.loader import overlay_pins

    if await asyncio.to_thread(overlay_pins, "agent", "log_level"):
        return web.json_response(
            {
                "error": "agent.log_level is set in config.local.json, which overrides "
                "this setting. Change or remove it there.",
                "code": "config_overlay_owned",
                "overlay_override": True,
            },
            status=409,
        )
    apply_log_level(level_name, source="dashboard")

    # Persist to config so the level survives restarts: a DELTA read-modify-
    # write of the one key this endpoint owns, inside a single sidecar-flock
    # hold (update_config_locked), dispatched off the loop with both config
    # locks via run_config_write -- the transaction shape run_config_write's
    # docstring prescribes. A whole-document save() here would publish
    # a snapshot that can revert a concurrent writer's unrelated settings.
    def _set_level(doc: dict) -> dict:
        coerce_dict_section(doc, "agent")["log_level"] = level_name
        return doc

    persisted = False
    try:
        await run_config_write(update_config_locked, mutate=_set_level)
        persisted = True
    except Exception:
        logger.warning("Failed to persist log level to config", exc_info=True)

    return web.json_response({"ok": True, "level": level_name, "persisted": persisted})


async def api_log_level_get(request: web.Request) -> web.Response:
    """GET /api/logs/level — current kiro_crew logger level."""
    root = logging.getLogger("kiro_crew")
    return web.json_response({"level": logging.getLevelName(root.level)})


class _QueueLogHandler(logging.Handler):
    """Logging handler that enqueues formatted log entries for SSE delivery.

    emit() runs on whatever thread logged, under the handler's lock, and an
    ``asyncio.Queue`` is not thread-safe, so a handler given the dashboard's state
    hands every entry to the dashboard's one serving loop
    (``DashboardState.serving_loop``, the loop the stream reads its queue on) with
    ``call_soon_threadsafe``, which also wakes it, in the order the entries were
    logged. At most the queue's ``maxsize`` hand-overs (any number for an unbounded
    queue) wait on the loop at once, so a stalled loop holds at most that many lines
    beside the queue's own; past that a line is dropped, as a full queue drops it. A
    handler with no state, or whose state knows no loop, puts directly.
    """

    #: The record attribute holding the ring's count of entries once it took the record.
    RING_SEQ = "_kiro_crew_ring_seq"

    def __init__(
        self,
        queue: asyncio.Queue,  # type: ignore[type-arg]
        state: DashboardState | None = None,
    ) -> None:
        super().__init__()
        self._queue: asyncio.Queue[str] = queue  # type: ignore[type-arg]
        self._state = state
        self._in_flight = 0  # hand-overs the loop has not run yet
        self._counting = threading.Lock()  # held only to change _in_flight
        #: The ring's entries up to this count are in the stream's replay, so not queued.
        self.replayed_through = 0

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(record, self.RING_SEQ, self.replayed_through + 1) <= self.replayed_through:
            return
        try:
            msg = _stream_safe(self.format(record))
            data = json.dumps({"level": record.levelname, "msg": msg})
            # Resolved per entry, as the ring handler's fan-out does: the entry goes
            # to the dashboard's one serving loop, not to a copy latched here.
            loop = self._state.serving_loop if self._state is not None else None
            if loop is None:
                self._put(data)
            elif not self._queue.maxsize or self._in_flight < self._queue.maxsize:
                loop.call_soon_threadsafe(self._hand_over, data)
                with self._counting:  # counted once scheduled: a refused call takes no room
                    self._in_flight += 1
        except Exception:
            # A log handler must never raise into the code that logged, nor
            # when the reader's loop has closed.
            pass

    def _hand_over(self, data: str) -> None:
        with self._counting:
            self._in_flight -= 1
        self._put(data)

    def _put(self, data: str) -> None:
        try:
            self._queue.put_nowait(data)
        except asyncio.QueueFull:
            pass


#: Set while this thread runs :func:`_stream_safe`: a line the redactor itself logs
#: meanwhile (its fail-closed warning) would otherwise redact again, without end.
_REDACTING = threading.local()


def _stream_safe(msg: str) -> str:
    """*msg* as the live log stream may carry it: redacted, whatever the owner's redaction setting says.

    The stream reaches every dashboard-user socket and ``log``-scoped apps, not only
    the owner, so it is not an output seam. The switch read here would not say how
    the record was built: one made while the seams were off (the record factory then
    skips its shape passes) can reach this handler after they are back on. So every
    line is redacted, in a fresh context so a record logged inside another bypassed
    seam is redacted too; a line the factory already redacted comes out the same. A
    line logged while this thread is already redacting one is replaced whole.
    """
    import contextvars

    from kiro_crew.log_redaction import redact_log_shapes
    from kiro_crew.security import redact
    from kiro_crew.security.redaction import REDACTION_UNAVAILABLE_TAG

    if getattr(_REDACTING, "active", False):
        return REDACTION_UNAVAILABLE_TAG
    _REDACTING.active = True
    try:
        return contextvars.Context().run(lambda: redact(redact_log_shapes(msg)))
    finally:
        _REDACTING.active = False


# ── Persistent log ring buffer ──

_LOG_RING_SIZE = 1000
_log_ring: collections.deque[str] = collections.deque(maxlen=_LOG_RING_SIZE)
_log_ring_handler_installed = False
_log_ring_handler: _RingLogHandler | None = None


async def _safe_ws_send(ws: web.WebSocketResponse, msg: str, state: DashboardState) -> None:
    """Send a log frame to one subscriber, re-checking its scope first.

    Subscription is granted once, in the ``subscribe_logs`` handler, and the
    handler above then fans out straight to ``_ws_log_subscribers`` without
    passing the broadcast chokepoint. Re-check here, through
    ``DashboardState._ws_client_allowed`` itself (rather than a hand-rolled
    scope comparison) so revoking an app's ``log`` scope (a narrowed manifest,
    or ``app disable``) stops the stream on a socket that is already
    subscribed, and so this decision gets the same SEL audit trail as every
    other event instead of a silent, unaudited duplicate of the check.

    This runs on the event loop (the caller hands it to ``create_task`` via
    ``call_soon_threadsafe``), which is what makes the check safe: the scope
    cache must never be consulted from the logging thread, where a cold miss
    would fall back to a synchronous manifest read.
    """
    try:
        # Every socket kind goes through the predicate: for a dashboard user it
        # answers True at once and records the grant under the reserved
        # dashboard-user auditee, so the live stream leaves the same record as
        # the ring replay that ``subscribe_logs`` admitted it to. Skipping the
        # call for that socket kind was the one place the log stream's grant to
        # the owner went unrecorded.
        if not state._ws_client_allowed(ws, "log", {}):
            state._ws_log_subscribers.discard(ws)
            return
        # The hub's stalled-tab limit applies here too, because this stream
        # bypasses its fan-out: a tab over the limit is dropped and aborted.
        if state._drop_if_stalled(ws) is True:
            return
        await ws.send_str(msg)
    except Exception:
        state._ws_log_subscribers.discard(ws)


class _RingLogHandler(logging.Handler):
    """Always-on handler that keeps the last N log entries in a ring buffer.

    Also pushes log events to WebSocket log subscribers.
    """

    def __init__(
        self,
        ring: collections.deque[str],
        max_size: int = _LOG_RING_SIZE,
    ) -> None:
        super().__init__()
        self._ring = ring
        self._max = max_size
        self._state: DashboardState | None = None
        self.appended = 0  # entries appended so far, changed under the handler's lock

    def set_state(self, state: DashboardState) -> None:
        """Attach DashboardState for WS log broadcasting."""
        self._state = state

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = _stream_safe(self.format(record))
            data = json.dumps({"level": record.levelname, "msg": msg})
            self._ring.append(data)
            self.appended += 1
            setattr(record, _QueueLogHandler.RING_SEQ, self.appended)
            # Push to WS log subscribers. emit() runs on ARBITRARY threads (any
            # logger call anywhere), so the send is handed to the dashboard's one
            # serving loop rather than to a copy latched by this handler.
            loop = self._state.serving_loop if self._state else None
            if self._state and loop and self._state._ws_log_subscribers:
                ws_msg = json.dumps(
                    {"type": "log", "data": {"level": record.levelname, "msg": msg}}
                )
                for ws in list(self._state._ws_log_subscribers):
                    try:
                        loop.call_soon_threadsafe(
                            loop.create_task,
                            _safe_ws_send(ws, ws_msg, self._state),
                        )
                    except RuntimeError:
                        pass
        except Exception:
            # A log handler must never raise into the code that logged.
            pass


def install_log_ring_handler() -> _RingLogHandler | None:
    """Install the persistent ring buffer handler (call once at startup)."""
    global _log_ring_handler_installed, _log_ring_handler  # noqa: PLW0603
    if _log_ring_handler_installed:
        return _log_ring_handler
    _log_ring_handler_installed = True
    handler = _RingLogHandler(_log_ring, _LOG_RING_SIZE)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger("kiro_crew").addHandler(handler)
    _log_ring_handler = handler
    return handler


async def api_logs(request: web.Request) -> web.StreamResponse:
    """GET /api/logs — SSE stream of live log entries.

    Query params:
      - ``lines``: max ring-buffer entries to replay on connect (default 200, max 1000).

    On connect, replays the last *lines* log entries from the ring buffer
    so the client sees history even if the Logs page wasn't open. Lines
    logged while it is written follow it once, in order, up to the live queue's 500.

    An app token reads it only with the ``log`` (or ``log:all``) event scope
    declared, checked before the stream starts and again before each replayed and
    live entry,
    as ``subscribe_logs`` and ``_safe_ws_send`` do on the WebSocket; a reader
    marked neither a dashboard user nor an app is refused.
    """
    if (refused := unidentified_reader_refusal(request, "log")) is not None:
        return refused
    log_app = stream_app(request)
    connect_events: frozenset[str] = frozenset()
    if log_app:
        refused, connect_events = await log_reader_refusal(request, log_app)
        if refused is not None:
            return refused
    else:
        # The gateway's log is the owner's: a dashboard session that is neither
        # the owner nor a teammate is refused before the stream opens.
        from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

        denied = await require_owner_for_dashboard_caller(request, "logs.read")
        if denied is not None:
            return denied
        # The replay bypasses every chokepoint, so its grant is recorded here,
        # as ``subscribe_logs`` records it for a dashboard user's socket.
        _audit_allow_quietly(DASHBOARD_USER_AUDITEE, "log")

    # A credential from before the app's last disable or install ends the stream.
    log_credential, log_iat = app_credential_issued_at(
        str(request.get("auth_token", "") or ""), log_app
    )

    def still_granted() -> bool:
        if not log_app:
            return True
        if log_credential and reader_credential_lapsed(log_app, log_iat, "log"):
            return False
        return log_scope_granted(log_app, connect_events)

    try:
        lines_cap = min(max(int(request.query.get("lines", "200")), 1), _LOG_RING_SIZE)
    except (TypeError, ValueError):
        lines_cap = 200
    resp = web.StreamResponse()
    resp.content_type = "text/event-stream"
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    try:
        await resp.prepare(request)
    except ConnectionResetError:
        return resp

    log_queue: asyncio.Queue[str] = asyncio.Queue(maxsize=500)
    state: DashboardState = request.app["state"]
    handler = _QueueLogHandler(log_queue, state)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("kiro_crew")
    # The live tail starts before the ring is copied for the replay, as ``subscribe_logs``
    # subscribes before it copies: a line logged while the replay is written is queued
    # for the tail (up to the queue's 500), not lost. With the ring's writer held, the
    # copy and the tail's cut-off agree, so a line the copy holds is not queued again;
    # the handler is added before that lock is taken, never under it.
    ring_handler = _log_ring_handler
    try:
        # Every entry the ring takes before the copy is in it.
        handler.replayed_through = sys.maxsize
        root.addHandler(handler)
        with ring_handler.lock if ring_handler and ring_handler.lock else contextlib.nullcontext():
            handler.replayed_through = ring_handler.appended if ring_handler else 0
            # Replay buffered history first (capped by ?lines=N)
            ring_snapshot = list(_log_ring)
        for data in ring_snapshot[-lines_cap:]:
            # Re-checked per entry: the scope can be revoked while prepare() or a
            # write yields, and history is as private as a live line.
            if not still_granted():
                return resp
            try:
                await resp.write(f"data: {data}\n\n".encode())
            except ConnectionResetError:
                return resp

        # Only the tail swallows a cancel; a cancel during the replay propagates.
        try:
            while not shutdown_event.is_set():
                # Drain any queued log entries
                while not log_queue.empty():
                    try:
                        data = log_queue.get_nowait()
                        if not still_granted():
                            return resp
                        await resp.write(f"data: {data}\n\n".encode())
                    except asyncio.QueueEmpty:
                        break

                # Wait for new entries or keepalive timeout
                try:
                    data = await asyncio.wait_for(log_queue.get(), timeout=_LOG_KEEPALIVE_SECS)
                    if not still_granted():
                        return resp
                    await resp.write(f"data: {data}\n\n".encode())
                except asyncio.TimeoutError:
                    # Judged on an idle wait too: a lapsed credential ends a reader with no line.
                    if not still_granted():
                        return resp
                    await resp.write(b": keepalive\n\n")
        except (ConnectionResetError, asyncio.CancelledError):
            pass
    finally:
        root.removeHandler(handler)
    return resp


# ── Dashboard SSE ──


def _without_pin_ranks(payload: str) -> str:
    """The SSE slots frame with every row's pinned-order fields removed.

    A rank is a place in the person's whole pinned order, which is the
    person's own; a scoped stream client gets none of it, as on the app
    WebSocket and the slots GET.
    """
    from kiro_crew.dashboard.pinned_session_order import PIN_ORDER_FIELDS

    try:
        rows = json.loads(payload)
    except (TypeError, ValueError):
        return payload
    if not isinstance(rows, list):
        return payload
    return json.dumps(
        [
            (
                {k: v for k, v in row.items() if k not in PIN_ORDER_FIELDS}
                if isinstance(row, dict)
                else row
            )
            for row in rows
        ]
    )


async def api_stream(request: web.Request) -> web.StreamResponse:
    """SSE endpoint — pushes status + notifications to each connected client.

    Each client gets its own notification queue (broadcast pattern) so
    multiple tabs all receive every notification.  Uses a simple sleep
    loop with short intervals to check for notifications — lightweight
    and avoids future leaks from asyncio.wait().
    """
    state: DashboardState = request.app["state"]
    # Neither mark from the auth middleware: refused before the stream starts.
    # ``api_ws`` admits such a socket but its chokepoint grants it nothing; an
    # SSE queue has no chokepoint, so the refusal is made here.
    if (refused := unidentified_reader_refusal(request, "stream")) is not None:
        return refused
    # The stream carries the owner's chat rows, chat list and titles, as the
    # WebSocket does: a dashboard session that is neither the owner nor a teammate
    # is refused before it opens.
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    if (denied := await require_owner_for_dashboard_caller(request, "stream.read")) is not None:
        return denied
    # POSITIVE signal from the auth middleware, read once per connection (the
    # token cannot change mid-stream). Never inferred from the absence of an app
    # name, and defaulting to False keeps this deny-by-default: a refactor that
    # reaches this handler without the middleware withholds `meta` rather than
    # publishing it to an unscoped client. Mirrors `api_ws`'s
    # `ws["_is_dashboard_user"]`. Consumed by the chat_message arm below.
    is_dashboard_user: bool = bool(request.get("is_dashboard_user", False))
    # An app token, named POSITIVELY by the middleware's app claim: every note
    # passes the WebSocket's scope decisions (``sse_event_scope``) before it is
    # written. A dashboard user (relayed teammate included) keeps the full stream.
    scoped_app = "" if is_dashboard_user else str(request.get("app", "") or "")
    connect_events: frozenset[str] | None = frozenset()
    if scoped_app:
        # A disabled app is refused, as ``api_ws`` closes it; unreadable
        # declarations (``None``) admit Tier 0 frames only.
        refused, connect_events = await stream_reader_admission(request, scoped_app)
        if refused is not None:
            return refused
    # A credential from before the app's last disable or install ends the stream, as
    # ``api_ws`` closes such a socket: judged right before each note and status frame.
    stream_credential, stream_iat = app_credential_issued_at(
        str(request.get("auth_token", "") or ""), scoped_app
    )

    def credential_lapsed() -> bool:
        return stream_credential and reader_credential_lapsed(scoped_app, stream_iat, "stream")

    # Owner-only notes (``ws_event_scope.OWNER_ONLY_CHANNELS``) reach the machine
    # owner alone; a Shared Crew teammate passes the owner gate but not this.
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

    host_owner = is_host_owner_dashboard_request(request)
    resp = web.StreamResponse()
    resp.content_type = "text/event-stream"
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    try:
        await resp.prepare(request)
    except ConnectionResetError:
        return resp

    # Whether this reader is the owner alone, decided once: a note was built inside
    # the owner's seam, so any other reader gets each event redacted in full.
    from kiro_crew import redaction_seams
    from kiro_crew.dashboard.redaction_audience import for_reader, request_audience

    owner_reader = redaction_seams.owner_alone(request_audience(request))

    async def send(event: str, payload: str) -> None:
        shown = for_reader(payload, owner=owner_reader)
        if shown is not None:
            await resp.write(f"event: {event}\ndata: {shown}\n\n".encode())

    # Register a per-client notification queue
    client_q = state.register_sse()
    try:
        while not shutdown_event.is_set():
            # Drain this client's notification/slots queue
            while not client_q.empty():
                try:
                    note = client_q.get_nowait()
                    if credential_lapsed():
                        return resp
                    if scoped_app:
                        scoped = scope_note_for_app(
                            note, app=scoped_app, connect_events=connect_events, state=state
                        )
                        if scoped is None:
                            continue
                        note = scoped
                    msg_type = note.get("_type", "")
                    if msg_type == "slots":
                        payload = note["slots"]
                        if not is_dashboard_user:
                            payload = _without_pin_ranks(payload)
                        await send("slots", payload)
                    elif msg_type == "slot_title":
                        payload = json.dumps({"key": note["key"], "title": note["title"]})
                        await send("slot_title", payload)
                    elif msg_type == "refresh":
                        await resp.write(f"event: refresh\ndata: {note['kinds']}\n\n".encode())
                    elif msg_type == "chat_message":
                        # Built by the SHARED serialiser, not by hand: this door
                        # and the WebSocket arm in state_parts/slots_push.py are fed the same
                        # note by `_broadcast()`, and rebuilding the frame here
                        # is how `meta` (the row's `meta.mid` dedup identity)
                        # goes missing on one transport while the other keeps it.
                        #
                        # `include_metadata` is NOT True unconditionally. The
                        # queue itself is unfiltered — `_broadcast()` fans the
                        # raw note to every registered SSE client — and only an
                        # app token's notes pass the slot gate above, so `meta`
                        # (tool_input, a live oauth_url, approval_id) stays on
                        # the dashboard user's frames. The WS
                        # door may pass True because it filters downstream; this
                        # one must decide here.
                        payload = json.dumps(
                            chat_message_frame(note, include_metadata=is_dashboard_user)
                        )
                        await send("chat_message", payload)
                    else:
                        if not host_owner and owner_only_note(note):
                            # Names the machine owner's own accounts: their stream only.
                            audit_owner_only_withheld(msg_type or "notification")
                            continue
                        payload = json.dumps(note)
                        await send("notification", payload)
                except asyncio.QueueEmpty:
                    break

            status = status_frame_for_reader(
                {
                    # The SSE stream is the THIRD status emitter. It routes the
                    # lesson/cron counts through the ONE gateway-wide cache all
                    # three emitters share (status_counts.cached_status_snapshot)
                    # so they never compute inline on the event loop, and that
                    # funnel joins in the update fields from
                    # `status_update_fields()` itself — the one reader — so the
                    # tri-state update fields are not flattened.
                    **await cached_status_snapshot(state),
                    "version": _display_local_version(),
                },
                scoped_app,
            )
            if credential_lapsed():
                return resp
            data = json.dumps(status)
            await resp.write(f"event: dashboard\ndata: {data}\n\n".encode())

            # Sleep in short intervals, wake early if notification arrives
            for _ in range(_SSE_INTERVAL_SECS * 4):
                if shutdown_event.is_set() or not client_q.empty():
                    break
                await asyncio.sleep(0.25)
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        state.unregister_sse(client_q)
    return resp
