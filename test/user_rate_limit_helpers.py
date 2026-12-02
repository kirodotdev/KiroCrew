"""Start Kiro's per-user rate-limit minute in a test, the way a live turn does.

The minute starts from a real per-user frame through ``_raise_acp_error`` on KAS, with
``user_rate_limit_errors``' own clock frozen, so a test can end it without
sleeping. The conftest guard ``_reset_user_rate_limit_pause`` clears it after.
"""

from __future__ import annotations

_USER_RATE_FRAME = {
    "code": -32603,
    "message": "You're sending requests faster than your rate limit allows.",
    "data": {
        "errorType": "ClientThrottleError",
        "throttleReason": "USER_REQUEST_RATE_EXCEEDED",
        "retryErrorType": "THROTTLING",
    },
}


def _start_rate_limit_minute(monkeypatch) -> list[float]:
    """Answer one request with Kiro's per-user rate limit on KAS, on a frozen clock."""
    from kiro_crew.acp import user_rate_limit_errors as urle
    from kiro_crew.acp.transport_errors import AcpError, _raise_acp_error

    now = [1000.0]
    monkeypatch.setattr(urle, "monotonic", lambda: now[0], raising=False)
    try:
        _raise_acp_error(_USER_RATE_FRAME, backend="kas")
    except AcpError:
        pass
    return now
