"""Extracted responsibility with stable compatibility entry points."""
from __future__ import annotations

import itertools
import threading
import time
from typing import Any, Callable
from ..session.session_state import Session
from .acp_session_state import PendingClientRequest
from .acp_wire_output import OutboundTransportError
from ..errors import ClientRequestError

class ClientRequestBroker:
    """Own request IDs and pending responses; transport and cancellation are ports."""

    def __init__(self) -> None:
        self._client_request_ids = itertools.count(1)
        self._pending_lock = threading.Lock()
        self._pending_client_requests: dict[str, PendingClientRequest] = {}

    def _resolve_client_response(self, msg: dict[str, Any]) -> bool:
        """Route a client response to the worker that issued the server request."""
        req_id = msg.get("id")
        if req_id is None or msg.get("method") is not None:
            return False
        key = str(req_id)
        with self._pending_lock:
            pending = self._pending_client_requests.get(key)
            if pending is None:
                return False
            # A second response cannot replace the original permission result.
            if not pending.event.is_set():
                pending.response = msg
                pending.event.set()
            return True


    def _request_client(
        self,
        method: str,
        params: dict[str, Any],
        *,
        send: Callable[[dict[str, Any]], None],
        transport_failed: Callable[[], bool],
        transport_error: Callable[[], BaseException | None],
        host_disconnected: Callable[[], bool],
        timeout: float = 300.0,
        cancel_event: threading.Event | None = None,
        should_interrupt: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Send an agent→client JSON-RPC request without stealing stdin.

        ``run()`` remains the sole stdin reader.  It resolves responses into this
        registry, while the prompt worker blocks on an Event.  This is the key
        full-duplex primitive needed by ``session/request_permission``.
        """
        def check_live() -> None:
            if transport_failed():
                raise OutboundTransportError("ACP stdout has failed") from transport_error()
            if host_disconnected():
                raise ClientRequestError(f"client transport unavailable: {method}")
            if should_interrupt is not None and should_interrupt():
                raise ClientRequestError(f"client request interrupted: {method}")
            if cancel_event is not None and cancel_event.is_set():
                raise ClientRequestError(f"client request cancelled: {method}")

        check_live()
        req_id = f"kiro-byo-client-{next(self._client_request_ids)}"
        pending = PendingClientRequest()
        with self._pending_lock:
            self._pending_client_requests[req_id] = pending
        deadline = time.monotonic() + timeout
        try:
            # A failed/overloaded outbound transport raises synchronously.
            # Keep send inside try so the pending request is always removed.
            check_live()
            send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            while True:
                check_live()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ClientRequestError(f"client request timed out: {method}")
                if pending.event.wait(timeout=min(0.1, remaining)):
                    break
            # Cancellation or transport loss wins even if a response raced it.
            check_live()
            response = pending.response or {}
            error = response.get("error")
            if isinstance(error, dict):
                raise ClientRequestError(str(error.get("message") or error))
            result = response.get("result")
            return result if isinstance(result, dict) else {}
        finally:
            with self._pending_lock:
                self._pending_client_requests.pop(req_id, None)


def _unwrap_steer_message(message: str) -> str:
    text = str(message or "").strip()
    prefix = "<user_message>"
    suffix = "</user_message>"
    if text.startswith(prefix) and text.endswith(suffix):
        text = text[len(prefix) : -len(suffix)].strip()
    return text


def _emit_steer_info(
    self, session: Session, kind: str, text: str = "", message_id: str = "",
    *, message_ids: tuple[str, ...] = (),
) -> None:
    kiro: dict[str, Any] = {"kind": kind}
    if text:
        kiro["content"] = text
    if message_id:
        kiro["messageId"] = message_id
    if kind in {"steering_cleared", "AgentExecutionUserMessageCleared"}:
        kiro["messageIds"] = list(message_ids or ((message_id,) if message_id else ()))
    self.notify(
        "session/update",
        {
            "sessionId": session.session_id,
            "update": {
                "sessionUpdate": ("steering_consumed" if kind == "steering_injected" else kind),
                **({"content": text} if text else {}),
                "_meta": {"kiro": kiro},
            },
        },
    )


def _queue_steer(self, session: Session, message: str, message_id: str, *, origin: str = "user") -> tuple[bool, str]:
    from ..session.steering import queue_steer
    return queue_steer(session, message, message_id, unwrap=self._unwrap_steer_message,
                       emit=self._emit_steer_info, origin=origin)


def _clear_steers(self, session: Session, *, notify: bool = True) -> bool:
    from ..session.steering import clear_steers
    return clear_steers(session, emit=self._emit_steer_info, notify=notify)


def _emit_steer_consumed(
    self, session: Session, text: str, message_id: str = ""
) -> None:
    # The receipt follows insertion into the provider-facing transcript.
    # It is not proof that a model finished executing the correction.
    self._emit_steer_info(session, "steering_injected", text, message_id)


def _interrupt_requested(session: Session) -> bool:
    return session.cancel_event.is_set() or session.steer_event.is_set()
