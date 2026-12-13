"""ACP stdout framing and terminal response sequencing.

Owns ordered writer activation, bounded queue, failure handling and
terminal replies buffered until session locks are released.

Queue-full handling is opt-in: ``KIRO_BYO_OUTBOUND_BACKPRESSURE=1`` waits up to
``KIRO_BYO_OUTBOUND_BACKPRESSURE_TIMEOUT`` seconds (default 5) for the host to
drain before failing. A timeout is terminal because the dropped frame cannot be
recovered. The default stays the legacy immediate failure because existing
bounded-queue conformance tests require that contract.
"""
from __future__ import annotations

import json
import math
import os
import queue
import sys
import threading
import time
from typing import Any

from ..host.crew_session_options import options_for

_OUTBOUND_QUEUE_SIZE = 2048
_BACKPRESSURE_ENV = "KIRO_BYO_OUTBOUND_BACKPRESSURE"
_BACKPRESSURE_TIMEOUT_ENV = "KIRO_BYO_OUTBOUND_BACKPRESSURE_TIMEOUT"
_DEFAULT_BACKPRESSURE_TIMEOUT_S = 5.0
# Bound the individual put() slices so a transport failure is observed
# promptly instead of being masked by one long wait.
_BACKPRESSURE_POLL_S = 0.1


class OutboundTransportError(RuntimeError):
    """The ACP stdout transport is no longer able to deliver frames."""


def _env_flag(name: str, *, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"", "0", "false", "off", "no"}


def _env_seconds(name: str, *, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    # ``inf`` would defeat the bounded wait and ``nan`` compares false against
    # every bound, so only finite non-negative values are meaningful here.
    return value if math.isfinite(value) and value >= 0.0 else default


class AcpWireOutputMixin:
    def _initialize_wire_output(self) -> None:
        """Install outbound framing state without starting the writer thread."""
        self._send_lock = threading.Lock()
        # Nonblocking, bounded FIFO: producers may hold session locks.
        self._outbound: "queue.Queue[str | None]" = queue.Queue(maxsize=_OUTBOUND_QUEUE_SIZE)
        self._writer_thread = threading.Thread(
            target=self._outbound_writer_loop,
            name="kiro-byo-acp-writer",
            daemon=True,
        )
        self._writer_started = False
        self._outbound_failure: BaseException | None = None
        self._outbound_failed = threading.Event()
        # Legacy immediate-failure semantics stay the default so existing
        # bounded-queue contracts are unchanged; opt in with the environment.
        self._outbound_backpressure = _env_flag(_BACKPRESSURE_ENV, default=False)
        self._outbound_backpressure_timeout = _env_seconds(
            _BACKPRESSURE_TIMEOUT_ENV, default=_DEFAULT_BACKPRESSURE_TIMEOUT_S
        )
        self._outbound_backpressure_timeouts = 0
        # The send lock fences pre-run inline writes from writer activation.
        # Terminal responses wait for session locks to be released; thread-local
        # storage avoids cross-session false-busy races.
        self._prompt_response_local = threading.local()
        self._wire_request_local = threading.local()

    def _trace_acp_frame(self, event: str, payload: dict[str, Any], session: Any) -> None:
        # Anonymous/global frames can contain results for more than one
        # session and startup frames precede Crew's privacy negotiation.
        if (session is None or getattr(session, "host_options_pending", False)
                or not options_for(session).allows_learning
                or getattr(session, "retired", False)
                or getattr(session, "replacing", False)):
            return
        try:
            self.runtime_trace.record(
                event, session_id=session.session_id,
                data={"method": payload.get("method", ""), "has_result": "result" in payload,
                      "has_error": "error" in payload, "is_response": "method" not in payload},
                content={"payload": payload} if options_for(session).allows_memory else None,
            )
        except OSError as exc:
            self.trace(f"runtime trace write skipped: {type(exc).__name__}")

    def send(self, payload: dict[str, Any]) -> None:
        params = payload.get("params")
        if isinstance(params, dict) and params.get("sessionId"):
            session = self._get_session(str(params["sessionId"]))
        else:
            session = getattr(self._wire_request_local, "session", None)
        self._trace_acp_frame("acp.outbound", payload, session)
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        # One linearization point for ordering and writer activation.
        with self._send_lock:
            if self._outbound_failed.is_set():
                raise OutboundTransportError("ACP stdout has failed") from self._outbound_failure
            if not self._writer_started:
                # Inline compatibility for pre-run requests only.
                self.stdout.write(line)
                self.stdout.flush()
                return
            self._enqueue_outbound(line)

    def _enqueue_outbound(self, line: str) -> None:
        """Enqueue one frame, optionally waiting for a slow host to drain.

        Called with ``_send_lock`` held, which preserves frame order and the
        single-writer contract even while a producer is waiting.
        """
        try:
            self._outbound.put_nowait(line)
            return
        except queue.Full as exc:
            if not self._outbound_backpressure:
                failure = OutboundTransportError(
                    f"ACP outbound queue exceeded {_OUTBOUND_QUEUE_SIZE} frames; "
                    "peer is not draining"
                )
                self._outbound_failure = failure
                self._outbound_failed.set()
                raise failure from exc
        self._wait_for_outbound_capacity(line)

    def _wait_for_outbound_capacity(self, line: str) -> None:
        """Wait a bounded time for queue capacity, then fail with a reason."""
        timeout = self._outbound_backpressure_timeout
        deadline = time.monotonic() + timeout
        while True:
            if self._outbound_failed.is_set():
                raise OutboundTransportError("ACP stdout has failed") from self._outbound_failure
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                self._outbound_backpressure_timeouts += 1
                failure = OutboundTransportError(
                    f"ACP outbound queue exceeded capacity after waiting {timeout:.1f}s; "
                    "peer is not draining"
                )
                # The frame cannot be recovered once the bounded wait expires.
                # Dropping it silently would leave the host waiting for a
                # JSON-RPC response that can never arrive, so a timeout is
                # terminal exactly like the fast-fail path: surface the failure
                # and reject subsequent sends instead of losing frames quietly.
                self._outbound_failure = failure
                self._outbound_failed.set()
                # Depth and count correlate the failure with the host's read
                # behaviour without logging any frame content.
                self.trace(
                    "ACP outbound backpressure timeout "
                    f"depth={self._outbound.qsize()} count={self._outbound_backpressure_timeouts}"
                )
                raise failure
            try:
                self._outbound.put(line, timeout=min(remaining, _BACKPRESSURE_POLL_S))
                return
            except queue.Full:
                continue

    def _start_outbound_writer(self) -> None:
        with self._send_lock:
            if self._writer_started:
                return
            # Mark the transition only after the thread successfully starts.
            self._writer_thread.start()
            self._writer_started = True

    def _outbound_writer_loop(self) -> None:
        """Single stdout owner. A failed stream is terminal, not best-effort."""
        while True:
            line = self._outbound.get()
            if line is None or self._outbound_failed.is_set():
                return
            try:
                # Only the writer ever touches stdout after activation.
                self.stdout.write(line)
                self.stdout.flush()
            except (OSError, ValueError) as exc:
                self._outbound_failure = exc
                self._outbound_failed.set()
                self.trace(f"ACP outbound transport unavailable: {type(exc).__name__}: {exc}")
                return

    @staticmethod
    def trace(message: str) -> None:
        # Never print diagnostics on the ACP JSON-RPC channel.
        print(f"[kiro-byo timing] {message}", file=sys.stderr, flush=True)

    def _begin_prompt_response_buffer(self, req_id: Any) -> None:
        self._prompt_response_local.context = {"req_id": req_id, "payload": None}

    def _take_prompt_response_buffer(self, req_id: Any) -> dict[str, Any] | None:
        context = getattr(self._prompt_response_local, "context", None)
        if not isinstance(context, dict) or context.get("req_id") != req_id:
            return None
        try:
            payload = context.get("payload")
            return payload if isinstance(payload, dict) else None
        finally:
            try:
                del self._prompt_response_local.context
            except AttributeError:
                pass

    def _send_or_buffer_response(self, req_id: Any, payload: dict[str, Any]) -> None:
        context = getattr(self._prompt_response_local, "context", None)
        if isinstance(context, dict) and context.get("req_id") == req_id:
            # A JSON-RPC request must have one terminal response. Keep the first
            # one so a later accidental response cannot mask the actual outcome.
            if context.get("payload") is None:
                context["payload"] = payload
            return
        self.send(payload)

    def result(self, req_id: Any, value: dict[str, Any]) -> None:
        self._send_or_buffer_response(req_id, {"jsonrpc": "2.0", "id": req_id, "result": value})

    def error(
        self, req_id: Any, code: int, message: str, data: dict[str, Any] | None = None
    ) -> None:
        error: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        self._send_or_buffer_response(req_id, {"jsonrpc": "2.0", "id": req_id, "error": error})

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

