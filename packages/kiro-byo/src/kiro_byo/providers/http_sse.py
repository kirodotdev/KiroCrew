"""Provider-neutral stdlib HTTP/SSE transport helpers.

This module owns mechanics that are independent of any model vendor: request
opening, HTTP error normalization, cooperative interruption, response reads and
SSE line iteration. Provider adapters keep only their wire-format semantics.
"""
from __future__ import annotations

from .. import secure_http

import http.client
import io
import json
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from .base import ProviderError, ProviderInterrupted, ProviderTimeoutError, ProviderTransportError
from .. import __version__
from ..resource_contracts import ProviderSpec


# Request-local observation; independent threads/calls never share a receipt.
_inference_pending: ContextVar[list[bool] | None] = ContextVar("inference_pending", default=None)


def mark_unknown(error: ProviderError) -> ProviderError:
    error.outcome_unknown = True
    error.retryable = False
    error.failover_allowed = False
    error.credential_failover_allowed = False
    return error


@contextmanager
def inference_observation():
    pending = [False]
    token = _inference_pending.set(pending)
    try:
        yield
    except ProviderError as exc:
        if pending[0]:
            mark_unknown(exc)
        raise
    finally:
        _inference_pending.reset(token)


# HTTP statuses that definitively reject the inference request: the endpoint
# answered *instead of* accepting the completion, so no upstream execution can
# be ambiguous. 413/414/415/431 are request-shape rejections (an oversized
# long conversation lands here); 402 is a billing refusal. A 3xx that surfaced
# as an error was not followed, so it never reached a completion either.
# Overload statuses such as 529 stay outside this set: a server-side overload
# response does not prove the request produced no execution.
_DEFINITE_REJECTION_STATUSES = frozenset({
    400, 401, 402, 403, 404, 409, 410, 413, 414, 415, 422, 429, 431,
})


def _known_rejection(status: int) -> bool:
    """True when the endpoint rejected the request without starting work."""
    return 300 <= status < 400 or status in _DEFINITE_REJECTION_STATUSES


# An authorized specialist operation may use multiple paid requests. Keep a
# monotone, request-local observation so a later error or artifact-write failure
# cannot erase an earlier possible charge. This is not billing evidence.
_paid_effects: ContextVar[list[bool] | None] = ContextVar("paid_effects", default=None)


@contextmanager
def observe_paid_requests():
    observed = [False]
    token = _paid_effects.set(observed)
    try:
        yield observed
    finally:
        _paid_effects.reset(token)


def _open_inference(opener, *args, **kwargs):
    pending = _inference_pending.get()
    effects = _paid_effects.get()
    if pending is not None:
        pending[0] = True
    possible = True
    try:
        return opener(*args, **kwargs)
    except urllib.error.HTTPError as exc:
        if _known_rejection(exc.code):
            possible = False
            if pending is not None:
                pending[0] = False
        raise
    except (urllib.error.URLError, OSError) as exc:
        cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        if isinstance(exc, secure_http.UnsafeEndpoint) or isinstance(cause, (socket.gaierror, ConnectionRefusedError)):
            possible = False
            if pending is not None:
                pending[0] = False
        raise
    finally:
        if possible and effects is not None:
            effects[0] = True


def open_observed_specialist_request(opener, request, **kwargs):
    """Observe possible paid effects of direct non-read specialist HTTP calls."""
    if request.get_method() in {"GET", "HEAD"}:
        return opener(request, **kwargs)
    return _open_inference(opener, request, **kwargs)


def merge_headers(base: Mapping[str, str], overrides: Mapping[str, str]) -> dict[str, str]:
    """HTTP names are case-insensitive; send only one value per field."""
    out: dict[str, str] = {}
    names: dict[str, str] = {}
    for source in (base, overrides):
        for key, value in source.items():
            folded = key.lower()
            canonical = names.setdefault(folded, key)
            out[canonical] = value
    return out


def default_header(headers: dict[str, str], name: str, value: str) -> None:
    if not any(k.lower() == name.lower() for k in headers):
        headers[name] = value


def standard_json_headers(
    provider: ProviderSpec, *, key_header: str = "Authorization", key_prefix: str = "Bearer "
) -> dict[str, str]:
    """Shared JSON/SSE defaults; caller-controlled headers have final precedence."""
    out = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream" if provider.stream else "application/json",
        "User-Agent": f"Kiro-BYO/{__version__}",
    }
    if provider.api_key:
        out[key_header] = f"{key_prefix}{provider.api_key}"
    return merge_headers(out, provider.headers)


def safe_request_url(url: str) -> str:
    """Encode Unicode endpoint paths/queries for the ASCII HTTP request line.

    Request JSON remains UTF-8. Existing percent escapes are preserved so
    already-encoded/signed endpoint paths are not double-escaped.
    """
    try:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise ValueError("model endpoint must be an HTTP(S) URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("model endpoint must not include URL credentials")
        host = parsed.hostname.encode("idna").decode("ascii")
        if ":" in host:
            host = f"[{host}]"  # IPv6 literal
        netloc = host + (f":{parsed.port}" if parsed.port is not None else "")
        path = urllib.parse.quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
        query = urllib.parse.quote(parsed.query, safe="=&%+/:?@!$'()*+,;~-._[]")
        return urllib.parse.urlunsplit((parsed.scheme, netloc, path, query, ""))
    except (ValueError, UnicodeError) as exc:
        raise ProviderError(f"invalid model endpoint URL: {exc}", failover_allowed=False) from exc


class InterruptibleResponse:
    """Close a live urllib response when the host asks the turn to yield."""

    def __init__(self, response: Any, should_interrupt: Callable[[], bool] | None) -> None:
        self.response = response
        self.should_interrupt = should_interrupt
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None

    def __enter__(self) -> Any:
        if self.should_interrupt is not None:
            def _watch() -> None:
                while not self.stop.wait(0.05):
                    try:
                        interrupted = bool(self.should_interrupt and self.should_interrupt())
                    except Exception:
                        interrupted = False
                    if not interrupted:
                        continue
                    # HTTPResponse.close() may wait on the BufferedReader lock
                    # held by the thread blocked in readline(). Wake that read
                    # first; the owning thread will close the response in __exit__.
                    if self.stop.is_set():
                        return
                    fp = getattr(self.response, "fp", None)
                    raw = getattr(fp, "raw", None)
                    sock = getattr(raw, "_sock", None)
                    if isinstance(sock, socket.socket):
                        try:
                            sock.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass  # already closed or disconnected
                    else:
                        _close_response(self.response)
                    return

            self.thread = threading.Thread(
                target=_watch,
                name="kiro-byo-http-interrupt",
                daemon=True,
            )
            self.thread.start()
        return self.response

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop.set()
        try:
            _close_response(self.response)
        finally:
            if self.thread is not None and self.thread is not threading.current_thread():
                self.thread.join(timeout=0.2)


def _close_response(response: Any) -> None:
    """Cleanup must not replace an original failure or a completed result."""
    try:
        response.close()
    except (OSError, ValueError, http.client.HTTPException):
        pass


def payload_error_message(payload: Any) -> str:
    """Read provider error objects uniformly, including string-shaped errors."""
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error")
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        return error["message"]
    return error if isinstance(error, str) else ""


def http_error_message(exc: urllib.error.HTTPError) -> str:
    detail = ""
    try:
        raw = exc.read(8192).decode("utf-8", errors="replace")
        if raw:
            try:
                payload = json.loads(raw)
                if isinstance(payload, dict):
                    detail = payload_error_message(payload)
                    if not detail and isinstance(payload.get("message"), str):
                        detail = payload["message"]
                if not detail:
                    detail = raw[:600]
            except json.JSONDecodeError:
                detail = raw[:600]
    except Exception:
        detail = ""
    base = f"HTTP {exc.code} {exc.reason}"
    return f"{base}: {detail[:600]}" if detail else base


def _retry_after(value: str) -> float | None:
    try:
        if value.isascii() and value.isdigit():
            return float(value)
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return None


def provider_http_failure(exc: urllib.error.HTTPError, error_type: type[ProviderError]) -> ProviderError:
    """Normalize HTTP rejection across adapters without altering error identity."""
    try:
        failure = error_type(f"HTTP {exc.code}: configured endpoint redirect rejected" if 300 <= exc.code < 400 else http_error_message(exc))
    finally:
        _close_response(exc)
    failure.http_status = exc.code
    failure.transport_phase = "http_response"
    if 300 <= exc.code < 400:
        failure.category = "request_rejected"
        failure.failover_allowed = False
    elif exc.code in {401, 403}:
        failure.category = "auth"
        failure.failover_allowed = False
        failure.credential_failover_allowed = exc.code == 401
    elif exc.code in {400, 402, 404, 409, 410, 413, 414, 415, 422, 431}:
        failure.category = "request_rejected"
        failure.failover_allowed = False
    elif exc.code in {408, 429, 500, 502, 503, 504, 529}:
        failure.category = "rate_limit" if exc.code == 429 else "timeout" if exc.code in {408, 504} else "overloaded"
        failure.retryable = True
        header = exc.headers.get("Retry-After", "") if exc.headers else ""
        failure.retry_after_seconds = _retry_after(str(header).strip()) if header else None
    if not _known_rejection(exc.code):
        mark_unknown(failure)
    return failure



def parse_sse_json_object(data: str) -> dict[str, Any]:
    """Validate the shared SSE JSON envelope; adapters own event semantics."""
    try:
        event = json.loads(data)
    except json.JSONDecodeError as exc:
        raise ProviderTransportError("upstream SSE event was not valid JSON") from exc
    if not isinstance(event, dict):
        raise ProviderTransportError("upstream SSE event was not a JSON object")
    return event


def _read_failure(exc: BaseException, phase: str, *, lines: int = 0, size: int = 0) -> ProviderTransportError:
    detail = _transport_failure_detail(exc)
    label = "streaming response" if phase == "stream_read" else "response body"
    kind = ProviderTimeoutError if isinstance(exc, TimeoutError) else ProviderTransportError
    failure = kind(f"upstream {label} ended before completion: {detail}")
    failure.transport_phase = phase
    failure.response_read_failed = True
    if phase == "stream_read":
        # Counts refer to complete lines delivered by the reader, not the
        # total response or token count. Do not log any model content.
        failure.stream_lines_received = lines
        failure.stream_bytes_received = size
    return mark_unknown(failure)


MAX_RESPONSE_BODY_BYTES = 16 * 1024 * 1024

def _body_limit_error() -> ProviderError:
    failure = ProviderError("upstream response body exceeded size limit", failover_allowed=False)
    failure.transport_phase = "body_read"
    return failure


def read_response_bytes(
    response: Any,
    should_interrupt: Callable[[], bool] | None,
    *,
    interrupted_type: type[ProviderInterrupted] | None = None,
) -> bytes:
    """Read one non-streaming body without leaking another adapter's exception."""
    if should_interrupt is not None and should_interrupt():
        raise (interrupted_type or ProviderInterrupted)("")
    # urllib's HTTPResponse.read(n) can return a short body instead of raising
    # IncompleteRead. Preserve the previous completeness check while bounding
    # the allocation, including chunked or lengthless responses.
    expected = response.length if isinstance(response, http.client.HTTPResponse) else None
    if expected is not None and expected > MAX_RESPONSE_BODY_BYTES:
        raise _body_limit_error()
    try:
        result = response.read(MAX_RESPONSE_BODY_BYTES + 1)
        if expected is not None and len(result) < expected:
            raise http.client.IncompleteRead(result, expected - len(result))
    except (OSError, ValueError, http.client.HTTPException) as exc:
        if should_interrupt is not None and should_interrupt():
            raise (interrupted_type or ProviderInterrupted)("") from exc
        raise _read_failure(exc, "body_read") from exc
    if should_interrupt is not None and should_interrupt():
        raise (interrupted_type or ProviderInterrupted)("")
    if len(result) > MAX_RESPONSE_BODY_BYTES:
        raise _body_limit_error()
    return result


MAX_STREAM_BYTES = 64 * 1024 * 1024
MAX_STREAM_LINES = 131_072


def _stream_limit_error(kind: str, lines: int, size: int) -> ProviderError:
    failure = ProviderError(f"upstream SSE stream exceeded {kind} limit", failover_allowed=False)
    failure.transport_phase = "stream_read"
    failure.stream_lines_received = lines
    failure.stream_bytes_received = size
    return failure


def iter_response_lines(response: Any, should_interrupt: Callable[[], bool] | None):
    """Yield lines, normalize reads, and let the adapter own completion semantics."""
    lines = size = 0
    try:
        # HTTPResponse iteration reads an entire line with no size bound.
        # Bound actual file/socket reads before allocation; iterable test or
        # compatibility adapters still receive the same per-line validation.
        limit = 1024 * 1024 + 2
        iterator = (iter(lambda: response.readline(min(limit, MAX_STREAM_BYTES - size + 1)), b"")
                    if isinstance(response, (http.client.HTTPResponse, io.IOBase))
                    else iter(response))
    except (OSError, ValueError, http.client.HTTPException) as exc:
        if should_interrupt is not None and should_interrupt():
            return
        raise _read_failure(exc, "stream_read") from exc
    while True:
        if should_interrupt is not None and should_interrupt():
            return
        try:
            raw = next(iterator)
        except StopIteration:
            return
        except (OSError, ValueError, http.client.HTTPException) as exc:
            if should_interrupt is not None and should_interrupt():
                return
            raise _read_failure(exc, "stream_read", lines=lines, size=size) from exc
        if should_interrupt is not None and should_interrupt():
            return
        if size + len(raw) > MAX_STREAM_BYTES:
            raise _stream_limit_error("byte", lines, size)
        if lines >= MAX_STREAM_LINES:
            raise _stream_limit_error("line", lines, size)
        if len(raw) >= limit:
            failure = ProviderTransportError("upstream SSE line exceeded size limit")
            failure.transport_phase = "stream_read"
            failure.stream_lines_received = lines
            failure.stream_bytes_received = size
            raise failure
        lines += 1
        size += len(raw)
        yield raw


def iter_sse_events(response: Any, should_interrupt: Callable[[], bool] | None):
    """Yield (event name, data) from SSE frames without splitting JSON payloads.

    Normal SSE frames end at a blank line and may have multiple ``data:`` lines.
    A few compatible gateways omit blank separators and send one complete JSON
    object per line; accept that legacy form without merging two JSON objects.
    Never turn an oversized or malformed event into an apparently successful turn.
    """
    event_name = ""
    data_parts: list[str] = []
    length = 0
    limit = 1024 * 1024

    def complete() -> bool:
        if not data_parts:
            return False
        value = "\n".join(data_parts)
        if value == "[DONE]":
            return True
        try:
            json.loads(value)
            return True
        except json.JSONDecodeError:
            return False

    for raw in iter_response_lines(response, should_interrupt):
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            if data_parts:
                yield event_name, "\n".join(data_parts)
            event_name, data_parts, length = "", [], 0
            continue
        if line.startswith(":"):
            continue
        field, sep, value = line.partition(":")
        if not sep:
            value = ""
        elif value.startswith(" "):
            value = value[1:]
        if field == "event":
            # Tolerate unframed gateways that begin a new event name directly.
            if data_parts:
                yield event_name, "\n".join(data_parts)
                data_parts, length = [], 0
            event_name = value
        elif field == "data":
            if len(data_parts) >= 256:
                raise ProviderTransportError("upstream SSE event exceeded line limit")
            if complete():
                yield event_name, "\n".join(data_parts)
                event_name, data_parts, length = "", [], 0
            length += len(value.encode("utf-8")) + 1
            if length > limit:
                raise ProviderTransportError("upstream SSE event exceeded size limit")
            data_parts.append(value)
    if data_parts and not (should_interrupt is not None and should_interrupt()):
        yield event_name, "\n".join(data_parts)


def _transport_failure_detail(exc: BaseException) -> str:
    """Return a concise content-free description for transport diagnostics."""

    if isinstance(exc, http.client.IncompleteRead):
        partial = getattr(exc, "partial", b"")
        expected = getattr(exc, "expected", None)
        partial_len = len(partial) if isinstance(partial, (bytes, bytearray)) else 0
        if isinstance(expected, int):
            return f"incomplete read ({partial_len} bytes received, {expected} more expected)"
        return f"incomplete read ({partial_len} bytes received)"
    # Malformed HTTP status lines and other arbitrary protocol fragments can
    # contain response content. Only report the class (and numeric errno).
    errno = getattr(exc, "errno", None)
    return f"{type(exc).__name__} (errno {errno})" if isinstance(errno, int) else type(exc).__name__


def _open_failure(exc: BaseException, timeout_seconds: float) -> ProviderError:
    if isinstance(exc, secure_http.UnsafeEndpoint):
        failure = ProviderError("configured HTTP endpoint rejected by transport policy", failover_allowed=False)
        failure.category = "request_rejected"
        failure.transport_phase = "open"
        return failure
    cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(cause, TimeoutError):
        failure = ProviderTimeoutError(f"request timed out after {timeout_seconds:g}s")
    else:
        failure = ProviderTransportError(f"connection failed while opening request: {_transport_failure_detail(cause)}")
    failure.transport_phase = "open"
    if not isinstance(cause, (socket.gaierror, ConnectionRefusedError)):
        mark_unknown(failure)
    return failure


def post_json(
    *,
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    timeout_seconds: float,
    error_type: type[ProviderError],
    opener: Callable[..., Any] = secure_http.open_request,
) -> Any:
    """Open a JSON POST and normalize only transport-level failures."""

    request = urllib.request.Request(
        safe_request_url(url),
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        return _open_inference(opener, request, timeout=timeout_seconds)
    except urllib.error.HTTPError as exc:
        raise provider_http_failure(exc, error_type) from exc
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        raise _open_failure(exc, timeout_seconds) from exc


def open_with_state_fallback(
    body: dict[str, Any], *, open_request: Callable[[dict[str, Any]], Any],
    state_field: str, retry_statuses: frozenset[int] | set[int] | tuple[int, ...],
    make_stateless: Callable[[], dict[str, Any]],
    should_interrupt: Callable[[], bool] | None,
    interrupted_type: type[ProviderInterrupted],
    error_type: type[ProviderError], timeout_seconds: float,
) -> Any:
    """Retry once on documented *expired state*, never on auth or ambiguous errors.

    Both the first and replacement request use the same transport error mapping.
    A cancellation between the stale-state response and retry prevents a new
    call (and its potentially billable or stateful side effects).
    """
    for attempt in range(2):
        if attempt and should_interrupt is not None and should_interrupt():
            raise interrupted_type("")
        try:
            return _open_inference(open_request, body)
        except urllib.error.HTTPError as exc:
            if attempt == 0 and body.get(state_field) and exc.code in retry_statuses:
                _close_response(exc)
                if should_interrupt is not None and should_interrupt():
                    raise interrupted_type("") from exc
                body = make_stateless()
                continue
            raise provider_http_failure(exc, error_type) from exc
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            if should_interrupt is not None and should_interrupt():
                raise interrupted_type("") from exc
            raise _open_failure(exc, timeout_seconds) from exc
    raise AssertionError("unreachable state fallback loop")
