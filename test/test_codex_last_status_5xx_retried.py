"""Codex's "exceeded retry limit, last status: 502 Bad Gateway" is a retryable 5xx.

The shared 5xx status pattern (``_RE_5XX_STATUS`` in
``transport_errors_classification``) reads a code after ``HTTP``, ``status`` and
``API Error:``. Codex ends its own stream retries with ``exceeded retry limit, last
status: <code> <reason>``, with a colon after ``status``. For 500 and 503 the reason
phrase ("Internal Server Error", "Service Unavailable") is a named 5xx token, but for
502 ("Bad Gateway") and 504 ("Gateway Timeout") the code is the frame's only 5xx
signal, so it must be read through the colon too. The task queue's ACP adapter reads
the same frame as ``dependency_unavailable``, and both readers must agree.

The controls pin what stays as it was: the other 5xx spellings, a 4xx after
``status:`` (final) and the claude adapter's ``API Error: NNN Input is too long``
size refusal (final).
"""

from __future__ import annotations

import pytest
import test_dashboard_chat_transient_throttle as _base

from kiro_crew.acp.client import (
    PROVIDER_ERROR_AUTH,
    PROVIDER_ERROR_HTTP_5XX,
    PROVIDER_ERROR_UNKNOWN,
    _is_transient_raw_error,
    classify_provider_error,
)
from kiro_crew.agent_sdk.drivers.acp import provider_data_text
from kiro_crew.taskq.adapters import acp_provider


def _frame(data: object, message: str = "Internal error") -> dict:
    return {"code": -32603, "message": message, "data": data}


def _codex(status: str) -> dict:
    return _frame(f"exceeded retry limit, last status: {status}")


FRAMES = {
    "502": _codex("502 Bad Gateway"),
    "504": _codex("504 Gateway Timeout"),
}
# 5xx spellings that were already retried, kept as controls.
CONTROLS = {
    "500": _codex("500 Internal Server Error"),
    "503": _codex("503 Service Unavailable"),
    "unexpected-status-502": _frame("unexpected status 502 Bad Gateway: <html>"),
    "http-503": _frame("HTTP 503 Service Unavailable"),
}
# Final errors near the same spelling: they stay final.
FINAL = {
    "last-status-400": (_codex("400 Bad Request"), PROVIDER_ERROR_UNKNOWN),
    "status-401": (_frame("status: 401 Unauthorized"), PROVIDER_ERROR_UNKNOWN),
    "input-too-long": (
        _frame({"errorKind": "unknown"}, "Internal error: API Error: 400 Input is too long."),
        PROVIDER_ERROR_UNKNOWN,
    ),
    # A frame naming a non-429 4xx beside a colon-spelled 5xx is the 4xx's refusal.
    "401-then-502": (_frame("status: 401 then upstream status: 502"), PROVIDER_ERROR_UNKNOWN),
    "403-prior-503": (
        _frame("http status: 403 (prior attempt status: 503)"),
        PROVIDER_ERROR_UNKNOWN,
    ),
    "400-earlier-502": (
        _codex("400 Bad Request; earlier status: 502"),
        PROVIDER_ERROR_UNKNOWN,
    ),
    "json-403-then-502": (_frame('{"status": 403} last status: 502'), PROVIDER_ERROR_UNKNOWN),
    "http11-400-then-502": (_frame("HTTP/1.1 400; last status: 502"), PROVIDER_ERROR_UNKNOWN),
    "http11-409-then-502": (
        _frame("HTTP/1.1 409 Conflict; last status: 502"),
        PROVIDER_ERROR_UNKNOWN,
    ),
    # A stray 4xx number that is no status still turns the colon reading off.
    "502-attempt-of-400": (
        _codex("502 Bad Gateway (attempt 1 of 400)"),
        PROVIDER_ERROR_UNKNOWN,
    ),
    "502-tokens-400": (_codex("502 Bad Gateway; tokens 400-"), PROVIDER_ERROR_UNKNOWN),
    "auth": (
        _frame("AccessDeniedException: last status: 503 Service Unavailable"),
        PROVIDER_ERROR_AUTH,
    ),
}


def _kind(frame: dict) -> str:
    data = provider_data_text(frame)
    return classify_provider_error(f"{data} {frame['message']}", data=data).kind


@pytest.mark.parametrize(
    "frame", [*FRAMES.values(), *CONTROLS.values()], ids=[*FRAMES.keys(), *CONTROLS.keys()]
)
def test_a_5xx_frame_is_a_retryable_server_error(frame):
    assert _is_transient_raw_error(frame) is True
    exc = _base._error(frame)
    assert exc.transient is True, str(exc)
    assert exc.server_error is True, str(exc)
    assert _kind(frame) == PROVIDER_ERROR_HTTP_5XX


@pytest.mark.parametrize("frame,kind", FINAL.values(), ids=FINAL.keys())
def test_a_final_error_stays_final(frame, kind):
    assert _is_transient_raw_error(frame) is False
    exc = _base._error(frame)
    assert exc.transient is False, str(exc)
    assert _kind(frame) == kind


@pytest.mark.parametrize("frame", FRAMES.values(), ids=FRAMES.keys())
def test_both_readers_agree(frame):
    signal = acp_provider.classify_raw_error(frame)
    assert signal is not None and signal.kind == "dependency_unavailable"
    assert _base._error(frame).transient is True, "the chat path and the task queue disagree"


# The throttle suite's real ``_run_chat`` harness, used without re-collecting its tests.
_HARNESS = _base.TestThrottledTurnRetry()


@pytest.mark.asyncio
@pytest.mark.parametrize("frame", FRAMES.values(), ids=FRAMES.keys())
async def test_one_5xx_then_success_lands_the_answer(tmp_path, monkeypatch, frame):
    kas = _base._KasHistory(failures=1, frame=frame)
    waits: list[float] = []
    _state, slot, _client, outcomes = await _HARNESS._run(tmp_path, monkeypatch, kas, waits=waits)
    assert kas.calls == 2, f"prompts sent: {kas.calls} (the 5xx was not retried)"
    assert any("ok-result" in t for t in _HARNESS._assistant_texts(slot))
    # The existing 5xx ladder, with its own 2 s first wait.
    assert len(waits) == 1 and 2.0 <= waits[0] <= 2.5, waits
    outcomes.assert_called_once_with("transient_5xx", "recovered", 1)
