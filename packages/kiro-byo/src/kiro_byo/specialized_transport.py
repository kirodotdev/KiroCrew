"""Shared, bounded endpoint construction for opt-in specialist tools.

This is only a transport URL/redirect guard, not a universal media Adapter.
Each specialist retains its own request schema, response validation, and limits.
"""
from __future__ import annotations

from . import secure_http

import http.client
import json
import math
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable
from contextlib import contextmanager, nullcontext, ExitStack
from contextvars import ContextVar

from .resource_contracts import ProviderSpec
from .cardinal.media_contracts import valid_media_resource
from .models.connection_health import connection_health, specialist_health_scope, specialist_request_scope
from .providers.base import ProviderError, ProviderTimeoutError, ProviderTransportError
from .providers.http_sse import provider_http_failure, safe_request_url, _close_response, open_observed_specialist_request
from .providers.admission import provider_admission, LocalAdmissionError, LocalAdmissionInterrupted
from .provider_products import (
    COMMERCIAL_SCOPE_ENFORCED,
    commercial_execution_rejection,
    interactive_plan_endpoint,
)


# Crew control-plane fence scoped to one authorized tool invocation. No
# cross-session state, no permission grant, no cancellation of already-sent POSTs.
specialist_interrupt_scope: ContextVar[Callable[[], bool] | None] = ContextVar(
    "byo_specialist_interrupt", default=None,
)


def _strict_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject ambiguous provider fields before any native result is trusted."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON response field")
        result[key] = value
    return result


def _strict_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("out-of-range provider JSON number")
    return value


def _strict_constant(raw: str) -> None:
    raise ValueError("non-finite provider JSON constant")


def specialist_endpoint(provider: ProviderSpec, resource: str, *, cohere_v2: bool = False) -> str:
    """Derive a specialist endpoint under the configured API prefix, never from model IDs."""
    if resource not in {"embeddings", "rerank", "images/generations", "images/edits", "byo/media", "audio/transcriptions", "audio/speech", "videos"}:
        raise ProviderError("unsupported specialist endpoint resource", failover_allowed=False)
    return _resource_endpoint(provider, resource, cohere_v2=cohere_v2)


def declared_media_endpoint(provider: ProviderSpec, resource: str) -> str:
    if not valid_media_resource(resource):
        raise ProviderError("invalid declared media resource", failover_allowed=False)
    return _resource_endpoint(provider, resource)


def _resource_endpoint(provider: ProviderSpec, resource: str, *, cohere_v2: bool = False) -> str:
    base = provider.base_url.rstrip("/")
    parsed = urllib.parse.urlsplit(base)
    if (parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment):
        raise ProviderError("invalid configured specialist endpoint", failover_allowed=False)
    path = provider.chat_completions_path.split("?", 1)[0]
    path = urllib.parse.urlsplit(path).path if path.startswith(("http://", "https://")) else path
    prefix = path[:-len("/chat/completions")] if path.endswith("/chat/completions") else ""
    if prefix and not base.endswith(prefix.rstrip("/")):
        base += "/" + prefix.strip("/")
    if cohere_v2 and not base.endswith("/v2"):
        base += "/v2"
    return safe_request_url(base + "/" + resource)


def _record_specialist_error(provider: ProviderSpec | None, exc: BaseException) -> None:
    """Observe transport availability only; never retry or replay paid requests."""
    if provider is None:
        if isinstance(exc, urllib.error.HTTPError):
            _close_response(exc)
        return
    if isinstance(exc, urllib.error.HTTPError):
        failure = provider_http_failure(exc, ProviderError)
    elif isinstance(exc, (TimeoutError, socket.timeout)) or (
            isinstance(exc, urllib.error.URLError)
            and isinstance(exc.reason, (TimeoutError, socket.timeout))):
        failure = ProviderTimeoutError("specialist upstream timed out")
    else:
        failure = ProviderTransportError("specialist upstream transport failed")
    (specialist_health_scope.get() or connection_health).failure(
        provider, failure, request_id=specialist_request_scope.get(),
    )


def _check_response_length(response: Any, max_bytes: int, label: str,
                           error_type: type[RuntimeError]) -> None:
    # Advisory only: still enforce the actual byte bound for missing, malformed
    # or underreported Content-Length. Never allocate based on remote metadata.
    headers = getattr(response, "headers", None)
    length = headers.get("Content-Length") if headers is not None else None
    if isinstance(length, str) and length.isascii() and length.isdecimal():
        digits = length.lstrip("0") or "0"
        ceiling = str(max_bytes)
        if len(digits) > len(ceiling) or (len(digits) == len(ceiling) and digits > ceiling):
            raise error_type(f"{label} response exceeds {max_bytes} bytes")


@contextmanager
def _specialist_admission(provider: ProviderSpec | None, *, request: urllib.request.Request, label: str,
                          error_type: type[RuntimeError],
                          should_interrupt: Callable[[], bool] | None):
    """Direct HTTP requests share the existing provider quota, not a second pool.

    No host-proven background classification here. Local refusals are not
    upstream failures and must not cool credentials or retry a paid request.
    """
    if request.get_method() not in {"GET", "HEAD"}:
        refusal = (commercial_execution_rejection(provider, "unspecified", request_url=request.full_url)
                   if provider is not None
                   else (interactive_plan_endpoint(request.full_url) if COMMERCIAL_SCOPE_ENFORCED else ""))
        if refusal:
            raise error_type(f"{label} commercial execution not authorized for an unclassified specialist request")
    scoped_interrupt = specialist_interrupt_scope.get()
    def interrupt() -> bool:
        return bool((scoped_interrupt and scoped_interrupt()) or
                    (should_interrupt and should_interrupt()))
    with ExitStack() as stack:
        try:
            lease = (provider_admission(provider, utility=False, interrupt=interrupt)
                     if provider is not None else nullcontext())
            stack.enter_context(lease)
            if interrupt():
                raise LocalAdmissionInterrupted(0.0)
        except LocalAdmissionInterrupted as exc:
            raise error_type(f"{label} interrupted before dispatch") from exc
        except LocalAdmissionError as exc:
            raise error_type(f"{label} local admission refused; request not sent: {exc}") from exc
        # Only errors raised before yielding are proof of no dispatch.
        yield


def read_json_response(request: urllib.request.Request, *, timeout: float, max_bytes: int,
                       label: str, error_type: type[RuntimeError],
                       opener: Callable[..., Any] | None = None,
                       health_provider: ProviderSpec | None = None,
                       allow_null_error: bool = False, allow_task_error: bool = False,
                       should_interrupt: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Read bounded specialist JSON with no credential-forwarding redirects."""
    open_fn = opener or secure_http.open_request
    with _specialist_admission(health_provider, request=request, label=label, error_type=error_type,
                               should_interrupt=should_interrupt):
        try:
            with open_observed_specialist_request(open_fn, request, timeout=timeout) as response:
                _check_response_length(response, max_bytes, label, error_type)
                raw = response.read(max_bytes + 1)
        except urllib.error.HTTPError as exc:
            _record_specialist_error(health_provider, exc)
            raise error_type(f"{label} endpoint returned HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, http.client.IncompleteRead) as exc:
            _record_specialist_error(health_provider, exc)
            raise error_type(f"{label} request failed ({type(exc).__name__})") from exc
    if len(raw) > max_bytes:
        raise error_type(f"{label} response exceeds {max_bytes // 1024} KiB" if max_bytes < 1024 * 1024
                         else f"{label} response exceeds {max_bytes // (1024 * 1024)} MiB")
    try:
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=_strict_pairs,
                            parse_float=_strict_float, parse_constant=_strict_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise error_type(f"invalid {label} JSON response") from exc
    if not isinstance(result, dict) or ("error" in result and
                                          (not allow_task_error and (not allow_null_error or result["error"] is not None))):
        raise error_type(f"{label} endpoint rejected the request")
    if health_provider is not None:
        (specialist_health_scope.get() or connection_health).success(health_provider)
    return result


def read_binary_response(request: urllib.request.Request, *, timeout: float, max_bytes: int,
                         label: str, error_type: type[RuntimeError],
                         opener: Callable[..., Any] | None = None,
                         health_provider: ProviderSpec | None = None,
                         should_interrupt: Callable[[], bool] | None = None) -> bytes:
    """Bounded binary media reply with no cross-origin credential redirects."""
    open_fn = opener or secure_http.open_request
    with _specialist_admission(health_provider, request=request, label=label, error_type=error_type,
                               should_interrupt=should_interrupt):
        try:
            with open_observed_specialist_request(open_fn, request, timeout=timeout) as response:
                _check_response_length(response, max_bytes, label, error_type)
                data = response.read(max_bytes + 1)
        except urllib.error.HTTPError as exc:
            _record_specialist_error(health_provider, exc)
            raise error_type(f"{label} endpoint returned HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, http.client.IncompleteRead) as exc:
            _record_specialist_error(health_provider, exc)
            raise error_type(f"{label} request failed ({type(exc).__name__})") from exc
    if not data or len(data) > max_bytes:
        raise error_type(f"{label} response empty or exceeds {max_bytes // (1024 * 1024)} MiB")
    if health_provider is not None:
        (specialist_health_scope.get() or connection_health).success(health_provider)
    return data


def iter_binary_response(request: urllib.request.Request, *, timeout: float, max_bytes: int,
                         label: str, error_type: type[RuntimeError],
                         opener: Callable[..., Any] | None = None,
                         health_provider: ProviderSpec | None = None,
                         should_interrupt: Callable[[], bool] | None = None):
    """Yield at most 64 KiB at a time; caller closes on sink failure."""
    open_fn = opener or secure_http.open_request
    total = 0
    with _specialist_admission(health_provider, request=request, label=label, error_type=error_type,
                               should_interrupt=should_interrupt):
        try:
            with open_observed_specialist_request(open_fn, request, timeout=timeout) as response:
                _check_response_length(response, max_bytes, label, error_type)
                headers = getattr(response, "headers", None)
                length = headers.get("Content-Length") if headers is not None else None
                expected = int(length.lstrip("0") or "0") if isinstance(length, str) and length.isascii() and length.isdecimal() else None
                while True:
                    block = response.read(min(65536, max_bytes - total + 1))
                    if not block:
                        break
                    total += len(block)
                    if total > max_bytes:
                        raise error_type(f"{label} response exceeds {max_bytes} bytes")
                    yield block
                if not total or (expected is not None and total != expected):
                    raise error_type(f"{label} response empty or incomplete")
        except urllib.error.HTTPError as exc:
            _record_specialist_error(health_provider, exc)
            raise error_type(f"{label} endpoint returned HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, http.client.IncompleteRead) as exc:
            _record_specialist_error(health_provider, exc)
            raise error_type(f"{label} request failed ({type(exc).__name__})") from exc
    if health_provider is not None:
        (specialist_health_scope.get() or connection_health).success(health_provider)
