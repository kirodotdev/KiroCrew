"""Stable ACP JSON-RPC error classification and sanitised error sites.

The wire ``code`` values stay compatible with the existing ACP contract.  The
new ``reason_code`` and ``error_site`` fields are additive diagnostics: the
first gives hosts a stable machine-readable cause, the second names where the
failure originated without exposing paths, prompts, tool payloads or keys.
"""
from __future__ import annotations

import traceback
from dataclasses import dataclass

from ..errors import SessionBusyError
from ..resource_contracts import ConfigError
from .acp_wire_output import OutboundTransportError


@dataclass(frozen=True)
class AcpErrorSpec:
    """JSON-RPC error code plus the stable reason exposed in ``error.data``."""

    code: int
    reason_code: str


SESSION_BUSY = AcpErrorSpec(-32002, "session_busy")
TRANSPORT_UNAVAILABLE = AcpErrorSpec(-32002, "transport_unavailable")
SESSION_NOT_FOUND = AcpErrorSpec(-32004, "session_not_found")
INVALID_PARAMS = AcpErrorSpec(-32602, "invalid_params")
INTERNAL_ERROR = AcpErrorSpec(-32603, "internal_error")


def classify_exception(exc: BaseException, *, session_id: str | None = None) -> AcpErrorSpec:
    """Map an exception to its stable code/reason pair.

    ``session_id`` supplies request context for :class:`KeyError`.  A KeyError
    that names the request's session is a missing-session signal; any other
    KeyError is a programming fault and must stay an internal error.
    """
    if isinstance(exc, OutboundTransportError):
        return TRANSPORT_UNAVAILABLE
    if isinstance(exc, SessionBusyError):
        return SESSION_BUSY
    if isinstance(exc, KeyError):
        if session_id is not None and _key_names_session(exc, session_id):
            return SESSION_NOT_FOUND
        return INTERNAL_ERROR
    if isinstance(exc, (ConfigError, ValueError)):
        return INVALID_PARAMS
    return INTERNAL_ERROR


def _key_names_session(exc: KeyError, session_id: str) -> bool:
    return bool(exc.args) and str(exc.args[0]) == session_id


def sanitized_error_site(exc: BaseException) -> str:
    """Return ``file:line:function`` for the innermost frame, path stripped."""
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames:
        return "unknown"
    last = frames[-1]
    filename = last.filename.replace("\\", "/").rsplit("/", 1)[-1]
    return f"{filename}:{last.lineno}:{last.name}"


def error_message(exc: BaseException, spec: AcpErrorSpec) -> str:
    """Build the client-facing message without changing the existing style."""
    if spec.reason_code == "internal_error":
        return f"internal error: {type(exc).__name__}"
    if spec.reason_code == "session_not_found":
        key = exc.args[0] if exc.args else ""
        return f"session not found: {key}" if key else "session not found"
    if spec.reason_code == "transport_unavailable":
        detail = str(exc).strip()
        return f"transport unavailable: {detail}" if detail else "transport unavailable"
    detail = str(exc).strip()
    return detail or spec.reason_code.replace("_", " ")
