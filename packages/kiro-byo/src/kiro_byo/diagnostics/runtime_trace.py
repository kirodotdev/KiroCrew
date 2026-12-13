"""Structured runtime event ledger for Kiro BYO.

TurnTelemetry remains the small, content-free performance ledger.  This module
adds a separate bounded event stream for users who need to inspect the harness
from ACP ingress through provider rounds and tool execution.

Trace mode is controlled by the ``KIRO_BYO_RUNTIME_TRACE`` environment variable:

``metadata`` (default)
    Record event names, routing/runtime metadata and payload shapes/counts.
``full``
    Additionally retain prompt/message/tool/result payloads after recursive
    credential redaction.  This may contain workspace/user content and is meant
    for local debugging only.
``off``
    Disable the runtime ledger.

Writing is delegated to a :class:`~kiro_byo.diagnostics.trace_sink.TraceSink`.
``KIRO_BYO_TRACE_SINK=async`` (default) keeps ``record()`` on the fast path with
a bounded queue and one batched writer thread; ``sync`` restores the previous
synchronous append as a rollback switch.  Both sinks keep the existing bounded
retention, redaction and rotation behaviour.
"""
from __future__ import annotations

import json
import os
import re
from urllib.parse import unquote_plus
import threading
import time
from pathlib import Path
from typing import Any, Mapping

from ..credential_store import SENSITIVE_HEADER_NAMES, is_sensitive_header
from ..paths import app_home
from ..state_io import _diagnostic_tail, _clear_jsonl, _clear_unprotected_jsonl, _file_transaction_lock
from .secret_registry import redact_registered, register_secret
from .trace_sink import TraceSink, get_trace_sink, shared_path_lock

_TRACE_ENV = "KIRO_BYO_RUNTIME_TRACE"
_TRACE_SINK_ENV = "KIRO_BYO_TRACE_SINK"
_VALID_MODES = frozenset({"off", "metadata", "full"})
_VALID_SINKS = frozenset({"async", "sync"})
# Reads flush queued rows first, but stay well inside Crew's 10 s getState
# budget. On timeout the persisted prefix is returned instead of blocking.
_READ_FLUSH_TIMEOUT_SECONDS = 2.0
# Clear is an explicit destructive action: give queued rows more time to land
# so a late writer cannot resurrect events the caller just removed.
_CLEAR_FLUSH_TIMEOUT_SECONDS = 15.0
_SECRET_KEYS = frozenset({
    "api_key", "apikey", "authorization", "proxy-authorization", "x-api-key",
    "token", "access_token", "refresh_token", "password", "secret", "client_secret",
    "credential", "credentials", "cookie", "set-cookie", "private_key",
    *SENSITIVE_HEADER_NAMES,
})
_SECRET_QUERY_KEYS = _SECRET_KEYS | {"key", "access_key", "signature", "auth"}
_QUERY_PARAM_RE = re.compile(r"([?&])([^\s=?&#]+)=([^\s&#]*)")
_URL_USERINFO_RE = re.compile(r"(https?://)[^/\s@]+@", re.IGNORECASE)
_HEADER_FRAGMENT_RE = re.compile(
    r"(?i)\b(authorization|proxy-authorization|x-api-key|x-auth-token|x-goog-api-key)"
    r"(\s*[:=]\s*)([^\s,;]+(?:\s+[^\s,;]+)?)"
)


def _redact_text(value: str) -> str:
    """Mask URL credentials and known auth fragments, including encoded query keys."""
    def mask_query(match: re.Match[str]) -> str:
        key = unquote_plus(match.group(2)).strip().lower()
        if key not in _SECRET_QUERY_KEYS:
            return match.group(0)
        return f"{match.group(1)}{match.group(2)}=<redacted>"

    # Resolved credential literals first: they may appear under unexpected
    # keys or inside exception text, where field-name rules cannot see them.
    value = redact_registered(value)
    value = _URL_USERINFO_RE.sub(r"\1<redacted>@", value)
    value = _QUERY_PARAM_RE.sub(mask_query, value)
    return _HEADER_FRAGMENT_RE.sub(r"\1\2<redacted>", value)



def trace_mode() -> str:
    raw = os.environ.get(_TRACE_ENV, "metadata").strip().lower()
    return raw if raw in _VALID_MODES else "metadata"


def trace_sink_kind() -> str:
    """Return ``async`` (default) or the ``sync`` rollback write path."""
    raw = os.environ.get(_TRACE_SINK_ENV, "async").strip().lower()
    return raw if raw in _VALID_SINKS else "async"


def provider_error_detail(exc: BaseException, provider: Any) -> str:
    message = str(exc)
    secrets = {str(getattr(provider, "api_key", "") or "")}
    for name, value in (getattr(provider, "headers", {}) or {}).items():
        if is_sensitive_header(name) and isinstance(value, str):
            secrets.add(value)
            if " " in value:
                secrets.add(value.split(" ", 1)[1])
    for secret in sorted(secrets - {""}, key=len, reverse=True):
        register_secret(secret)
        message = message.replace(secret, "[REDACTED]")
    return _redact_text(message)[:600]


def _redact(value: Any, *, key: str = "") -> Any:
    if key.strip().lower() in _SECRET_KEYS:
        return "<redacted>"
    if isinstance(value, Mapping):
        return {str(k): _redact(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    if isinstance(value, str):
        return _redact_text(value)
    return value


def _shape(value: Any) -> Any:
    """Return a content-free structural summary suitable for metadata mode."""
    if isinstance(value, Mapping):
        return {str(k): _shape(v) for k, v in value.items()}
    if isinstance(value, list):
        return {"type": "list", "length": len(value)}
    if isinstance(value, tuple):
        return {"type": "tuple", "length": len(value)}
    if isinstance(value, str):
        return {"type": "str", "chars": len(value)}
    if value is None:
        return None
    return {"type": type(value).__name__}


class RuntimeTraceStore:
    """Bounded, thread-safe JSONL runtime event stream."""

    DEFAULT_MAX_RECORDS = 2_000

    def __init__(self, path: Path | None = None, *, max_records: int = DEFAULT_MAX_RECORDS) -> None:
        self.path = path or (app_home() / "data" / "runtime_trace" / "events.jsonl")
        self.max_records = max(100, min(int(max_records), 20_000))
        # Shared with the sink's writer thread so reads never observe a batch
        # mid-append, and with other stores targeting the same file.
        self._lock = shared_path_lock(self.path)
        self._sinks: dict[str, TraceSink] = {}
        self._sinks_lock = threading.Lock()

    @property
    def mode(self) -> str:
        return trace_mode()

    def _sink(self) -> TraceSink:
        """Resolve the currently configured sink, cached per kind."""
        kind = trace_sink_kind()
        sink = self._sinks.get(kind)
        if sink is None:
            with self._sinks_lock:
                sink = self._sinks.get(kind)
                if sink is None:
                    sink = get_trace_sink(
                        self.path, kind=kind, max_records=self.max_records,
                    )
                    self._sinks[kind] = sink
        return sink

    @property
    def dropped(self) -> int:
        """Rows rejected by the sink, never silently discarded without count."""
        with self._sinks_lock:
            return sum(sink.dropped for sink in self._sinks.values())

    def flush(self, timeout: float | None = None) -> bool:
        """Wait for accepted records to reach disk; ``False`` on timeout."""
        return self._sink().flush(timeout)

    def _flush_best_effort(self, timeout: float = _READ_FLUSH_TIMEOUT_SECONDS) -> None:
        try:
            self.flush(timeout)
        except Exception:
            pass

    def record(
        self,
        event: str,
        *,
        session_id: str = "",
        turn_id: str = "",
        run_id: str = "",
        step_id: str = "",
        attempt_id: str = "",
        data: Mapping[str, Any] | None = None,
        content: Mapping[str, Any] | None = None,
    ) -> None:
        mode = self.mode
        if mode == "off":
            return
        payload: dict[str, Any] = {
            "timestamp": time.time(),
            "event": str(event),
            "session_id": str(session_id or ""),
            "turn_id": str(turn_id or ""),
            "run_id": str(run_id or ""),
            "step_id": str(step_id or ""),
            "attempt_id": str(attempt_id or ""),
            "mode": mode,
            "data": _redact(dict(data or {})),
        }
        if content:
            payload["content"] = _redact(dict(content)) if mode == "full" else _shape(content)
        self._sink().emit(payload)

    def recent(self, limit: int = 100, *, session_id: str = "", turn_id: str = "", run_id: str = "", event: str = "") -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        self._flush_best_effort()
        if not self.path.exists():
            return []
        # Sparse events for a long Run may be separated by hundreds of other
        # sessions' events. Filter over the *entire retained bounded stream*,
        # not just limit*8, or an older correlation silently disappears.
        scan_limit = self.max_records if (session_id or turn_id or run_id or event) else limit
        with self._lock:
            try:
                with self.path.open("rb") as handle:
                    raw_lines = _diagnostic_tail(handle, scan_limit)
            except OSError:
                return []
        out: list[dict[str, Any]] = []
        for line in raw_lines:
            try:
                item = json.loads(line.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeError):
                continue
            if not isinstance(item, dict):
                continue
            if session_id and str(item.get("session_id") or "") != session_id:
                continue
            if turn_id and str(item.get("turn_id") or "") != turn_id:
                continue
            if run_id and str(item.get("run_id") or "") != run_id:
                continue
            if event and str(item.get("event") or "") != event:
                continue
            out.append(item)
        return out[-limit:]

    def retained_snapshot(self) -> list[dict[str, Any]]:
        """Internal bounded read for cross-ledger Records aggregation.

        Unlike the interactive recent() endpoint (capped at 500), this returns
        the complete *retained* trace window, at most max_records entries.
        """
        self._flush_best_effort()
        if not self.path.exists():
            return []
        with self._lock:
            try:
                with self.path.open("rb") as handle:
                    lines = _diagnostic_tail(handle, self.max_records)
            except OSError:
                return []
        result = []
        for line in lines:
            try:
                row = json.loads(line.decode("utf-8"))
            except (TypeError, json.JSONDecodeError, UnicodeError):
                continue
            if isinstance(row, dict):
                result.append(row)
        return result

    def clear(self) -> int:
        self._flush_best_effort(_CLEAR_FLUSH_TIMEOUT_SECONDS)
        with self._lock, _file_transaction_lock(self.path):
            return _clear_jsonl(self.path)

    def clear_unprotected(self, *, run_ids: set[str], session_ids: set[str]) -> int:
        """Clear only history not linked to any protected recovery Run."""
        self._flush_best_effort(_CLEAR_FLUSH_TIMEOUT_SECONDS)
        with self._lock, _file_transaction_lock(self.path):
            return _clear_unprotected_jsonl(self.path, run_ids=run_ids, session_ids=session_ids)

    def status(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "sink": trace_sink_kind(),
            "dropped": self.dropped,
            "retention_limit": self.max_records,
            "path": str(self.path),
            "full_content_warning": self.mode == "full",
            "env": _TRACE_ENV,
            "sink_env": _TRACE_SINK_ENV,
        }
