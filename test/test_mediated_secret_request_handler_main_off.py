"""Main's own tests for ``test_mediated_secret_request_handler.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew import mediated_request_capability, platform_compat
from kiro_crew.dashboard.handlers import mediated_secrets as sessions_mod
from kiro_crew.testing.clock import ManualClock

SESSION = "dashboard:reviewer-slot"


def _attach_body(request: MagicMock, payload: Any) -> None:
    """Serve ``payload`` through the bounded-body read path the handlers use.

    The handlers read the body through ``read_bounded_json`` (chunked, bounded at
    the 1 MiB mediated-request cap) BEFORE JSON-decoding, so a faithful mock must
    expose ``request.content.iter_chunked``, Content-Length and a JSON content type.
    """
    encoded = payload if isinstance(payload, (bytes, bytearray)) else json.dumps(payload).encode()
    request.content_length = len(encoded)

    async def _chunks(size: int):
        data = bytes(encoded)
        for start in range(0, len(data), size):
            yield data[start : start + size]

    request.content = MagicMock()
    request.content.iter_chunked = _chunks
    request.can_read_body = bool(encoded)
    request.content_type = "application/json"
    request.charset = None


def _request(
    payload: dict[str, Any],
    *,
    session: str = SESSION,
    internal_auth: bool = True,
    approved_capability: bool = True,
) -> MagicMock:
    request = MagicMock()
    request.headers = {"X-Session-Key": session} if session else {}
    if session and approved_capability:
        call_id = f"test-call-{id(payload)}"
        mediated_request_capability.mint_for_approved_call(
            session_key=session,
            tool_call_id=call_id,
            mcp_server_name="kirocrew-secrets",
            tool_name="call_api_with_secret",
            tool_args=payload,
            identity_trusted=True,
            args_trusted=True,
        )
        capability = mediated_request_capability.claim(session, call_id, payload)
        request.headers["X-Mediated-Secret-Capability"] = capability

    async def _json() -> Any:
        return payload

    request.json = _json
    _attach_body(request, payload)
    request.app = {"state": MagicMock()}
    request.get = lambda key, default=None: internal_auth if key == "internal_auth" else default
    return request


def _body(response: Any) -> Any:
    return json.loads(response.body.decode("utf-8"))


def _patch_common(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sessions_mod, "_sel", lambda: MagicMock())
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: "/nonexistent-config-dir")
    # By default the caller presents a VERIFIED member scope for its own session
    # (the approved-invocation path). member_request_scope is the gate the handler
    # now uses in place of the removed proof token: a MemberScope with
    # verified=True, the same session, and a non-empty store is a genuine member
    # session. Tests that exercise an unverified/non-member scope override this.
    from kiro_crew.dashboard.handlers import _shared as _shared_mod

    async def _verified_scope(request: Any) -> Any:
        session = request.headers.get("X-Session-Key", "")
        return _shared_mod.MemberScope(session, True, "member:%s" % session)

    monkeypatch.setattr(sessions_mod, "member_request_scope", _verified_scope)
    monkeypatch.setattr(_shared_mod, "member_request_scope", _verified_scope)


class _RecordingSel:
    """A ``_sel()`` stand-in that records every ``log_api_access`` call."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


def _capability_request(
    payload: dict[str, Any],
    *,
    session: str = SESSION,
    internal_auth: bool = True,
) -> MagicMock:
    request = MagicMock()
    request.headers = {"X-Session-Key": session} if session else {}

    async def _json() -> Any:
        return payload

    request.json = _json
    _attach_body(request, payload)
    request.app = {"state": MagicMock()}
    request.get = lambda key, default=None: internal_auth if key == "internal_auth" else default
    return request


def _reset_capability_registries() -> None:
    with mediated_request_capability._lock:
        mediated_request_capability._pending.clear()
        mediated_request_capability._active.clear()
        mediated_request_capability._overflow_refusals = 0
        mediated_request_capability._overflow_last_logged_at = float("-inf")
        mediated_request_capability._overflow_suppressed = 0


def _mint(session_key: str, call_id: str) -> str:
    return mediated_request_capability.mint_for_approved_call(
        session_key=session_key,
        tool_call_id=call_id,
        mcp_server_name="kirocrew-secrets",
        tool_name="call_api_with_secret",
        tool_args={"secret_name": "K", "method": "POST", "url": "https://api.example.com"},
        identity_trusted=True,
        args_trusted=True,
    )


def _oversize_payload() -> bytes:
    """Valid JSON whose encoded size exceeds the 1 MiB mediated-request cap.

    Valid JSON on purpose: the only reason the handler may reject it is the size
    bound BEFORE decoding — a parse failure would be the wrong signal.
    """
    cap = mediated_request_capability.MAX_REQUEST_PAYLOAD_BYTES
    big = {
        "secret_name": "K",
        "method": "POST",
        "url": "https://api.example.com",
        "pad": "x" * (cap + 4096),
    }
    body = json.dumps(big).encode("utf-8")
    assert len(body) > cap
    json.loads(body)  # it IS parseable; the cap, not a parse error, must reject it
    return body


#: The arguments ``_mint`` approves.
_QUEUED_ARGS = {"secret_name": "K", "method": "POST", "url": "https://api.example.com"}


def test_pending_grant_outlives_a_full_queue_of_slow_calls(monkeypatch):
    """An approval queued behind PENDING_CALLS_MAX slow calls is still claimable.

    The approval mints before the call runs, and the server runs one call at a
    time. A grant that expired after 30 s refused the second of two back-to-back
    60 s calls; the pending lifetime has to cover the whole queue instead.
    """
    from kiro_crew import mcp_secrets
    from kiro_crew.mcp_shared_calls import PENDING_CALLS_MAX

    cap = mediated_request_capability
    assert cap._QUEUE_DEPTH == PENDING_CALLS_MAX + 1
    assert cap._QUEUED_CALL_BUDGET_SECONDS >= (
        mcp_secrets.CLAIM_TIMEOUT_S + mcp_secrets.REQUEST_TIMEOUT_S
    )

    clock = ManualClock()
    monkeypatch.setattr(platform_compat, "deadline_now", clock.monotonic)
    _reset_capability_registries()
    try:
        token = _mint(SESSION, "tc-queued")
        assert token
        # Wait out every call ahead of it, minus a hair.
        clock.advance(cap._PENDING_TTL_SECONDS - 1.0)
        assert cap.claim(SESSION, "tc-queued", _QUEUED_ARGS) == token
        assert cap.consume(SESSION, token, _QUEUED_ARGS) is True
    finally:
        _reset_capability_registries()
