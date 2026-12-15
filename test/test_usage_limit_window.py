"""A spent Kiro limit names its window, behind the ``usage_limit_windows`` preview.

Pinned here:

* preview off: every Kiro limit frame, in today's KAS shape and in the assumed new
  one, raises exactly the error main raises (message, tags, row meta);
* preview on: a 5-hour frame in the assumed new shape carries ``five_hour`` and its
  reset on the error and the row; today's shape takes the window from its sentence;
  the two Kiro sentences the shared pattern misses become limits;
* the window is Kiro's only: a Claude or Codex limit, or a Kiro frame that is not
  a limit, carries none;
* a KAS model-gateway error is untouched.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from kiro_crew.acp import usage_limit_window
from kiro_crew.acp.client import AcpError, _raise_acp_error
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
)
from kiro_crew.testing.clock import ManualClock
from kiro_crew.usage_limit_contract import LIMIT_REASON_KEY, LIMIT_RESET_KEY, UsageWindow

_REQ = "8182dc3a-700a-4832-bd91-563bf5875626"
# An hour after the manual clock's start (``ManualClock``'s default wall time).
_RESET_AT = ManualClock().time() + 3600
_RESET_ISO = datetime.fromtimestamp(_RESET_AT, tz=timezone.utc).isoformat()


def _kas(message: str, **extra: object) -> dict:
    """A KAS 402 frame: today's ``data``, plus any assumed new field."""
    data: dict[str, object] = {
        "errorType": "UsageLimitReachedError",
        "retryErrorType": "CLIENT_ERROR",
        "requestId": _REQ,
        "actions": ["enableOverages", "upgradePlan"],
    }
    data.update(extra)
    return {"code": -32000, "message": f"{message} (Request ID: {_REQ})", "data": data}


def _raised(frame: dict, backend: str = ACP_BACKEND_KAS) -> AcpError:
    with pytest.raises(AcpError) as caught:
        _raise_acp_error(frame, None, backend=backend)
    return caught.value


def _meta(exc: AcpError) -> dict | None:
    from kiro_crew.dashboard.chat_runner import _terminal_error_meta

    return _terminal_error_meta(exc)


@pytest.fixture
def preview(monkeypatch):
    """Set the preview (the module reads it through one name), on a manual clock."""
    ManualClock().install(monkeypatch, usage_limit_window)

    def _set(on: bool) -> None:
        monkeypatch.setattr(usage_limit_window, "usage_limit_windows_on", lambda: on)

    return _set


_LIMIT_TAIL = (
    " Retrying will not help until the limit resets. Check your plan's usage "
    "allowance, or switch to a model or account tier with remaining capacity."
    f" (request_id: {_REQ})"
)

# Today's KAS sentences and what main raises for each, word for word.
_TODAY = {
    "monthly": (
        "You've reached your monthly usage limit.",
        "You've reached your monthly usage limit." + _LIMIT_TAIL,
        True,
    ),
    "weekly": (
        "You've reached your weekly usage limit.",
        "You've reached your weekly usage limit." + _LIMIT_TAIL,
        True,
    ),
    "generic": (
        "You've reached your usage limit for now.",
        "You've reached your usage limit for now." + _LIMIT_TAIL,
        True,
    ),
    # The shared pattern misses these two: main shows the frame's text, not a limit.
    "hourly": (
        "You've reached your hourly usage limit.",
        f"You've reached your hourly usage limit. (Request ID: {_REQ}): "
        f"You've reached your hourly usage limit. (request_id: {_REQ})",
        False,
    ),
    "five_hour": (
        "You've reached your 5-hour usage limit.",
        f"You've reached your 5-hour usage limit. (Request ID: {_REQ}): "
        f"You've reached your 5-hour usage limit. (request_id: {_REQ})",
        False,
    ),
}


class TestPreviewOff:
    @pytest.mark.parametrize("name", sorted(_TODAY))
    @pytest.mark.parametrize("new_fields", [False, True])
    def test_kas_frames_raise_what_main_raises(self, preview, name, new_fields):
        preview(False)
        sentence, shown, is_limit = _TODAY[name]
        extra = {LIMIT_REASON_KEY: "FIVE_HOUR", LIMIT_RESET_KEY: _RESET_ISO} if new_fields else {}
        exc = _raised(_kas(sentence, **extra))
        assert str(exc) == shown
        assert exc.usage_limit is is_limit
        assert exc.usage_limit_reset_at is None
        assert exc.usage_limit_window is None
        assert exc.transient is False
        if is_limit:
            assert _meta(exc) == {"kind": "usage_limit"}

    def test_the_reset_clause_is_still_read(self, preview):
        preview(False)
        exc = _raised(_kas("You've hit your session limit \u00b7 resets in 2 hours"))
        assert exc.usage_limit is True
        assert exc.usage_limit_reset_at is not None
        assert exc.usage_limit_window is None
        assert set(_meta(exc) or {}) == {"kind", "reset_at"}


class TestPreviewOn:
    def test_a_new_shape_five_hour_frame_names_its_window_and_reset(self, preview):
        preview(True)
        exc = _raised(
            _kas(
                "You've reached your usage limit.",
                **{LIMIT_REASON_KEY: "FIVE_HOUR", LIMIT_RESET_KEY: _RESET_ISO},
            )
        )
        assert exc.usage_limit is True
        assert exc.usage_limit_window is UsageWindow.FIVE_HOUR
        assert exc.usage_limit_reset_at == _RESET_AT
        assert exc.transient is False
        assert _meta(exc) == {"kind": "usage_limit", "reset_at": _RESET_ISO, "window": "five_hour"}

    @pytest.mark.parametrize(
        ("name", "window"),
        [
            ("monthly", UsageWindow.MONTHLY),
            ("weekly", UsageWindow.WEEKLY),
            ("generic", UsageWindow.UNKNOWN),
            ("five_hour", UsageWindow.FIVE_HOUR),
            ("hourly", UsageWindow.UNKNOWN),
        ],
    )
    def test_todays_shape_takes_the_window_from_its_sentence(self, preview, name, window):
        preview(True)
        sentence = _TODAY[name][0]
        exc = _raised(_kas(sentence))
        assert exc.usage_limit is True
        assert exc.usage_limit_window is window
        assert exc.usage_limit_reset_at is None
        assert str(exc) == sentence + _LIMIT_TAIL
        expected = {"kind": "usage_limit"}
        if window is not UsageWindow.UNKNOWN:
            expected["window"] = window.value
        assert _meta(exc) == expected

    def test_the_structured_reason_outranks_the_sentence(self, preview):
        preview(True)
        exc = _raised(_kas("You've reached your monthly usage limit.", reason="weekly"))
        assert exc.usage_limit_window is UsageWindow.WEEKLY

    def test_an_unreadable_structured_reset_falls_back_to_the_clause(self, preview):
        preview(True)
        exc = _raised(
            _kas("You've hit your weekly usage limit \u00b7 resets in 2 hours", resetAt="soon")
        )
        assert exc.usage_limit_window is UsageWindow.WEEKLY
        assert exc.usage_limit_reset_at is not None

    def test_the_older_kiro_cli_shape_reads_too(self, preview):
        preview(True)
        frame = {
            "code": -32603,
            "message": "Internal error",
            "data": f"MonthlyLimitError: The monthly usage limit has been reached (request_id: {_REQ})",
        }
        exc = _raised(frame, backend=ACP_BACKEND_KIRO)
        assert exc.usage_limit_window is UsageWindow.MONTHLY

    def test_an_empty_backend_is_the_kiro_id(self, preview):
        preview(True)
        exc = _raised(_kas("You've reached your 5-hour usage limit."), backend="")
        assert exc.usage_limit_window is UsageWindow.FIVE_HOUR

    @pytest.mark.parametrize(
        ("backend", "frame"),
        [
            # Anthropic's 5-hour window is not Kiro's.
            (
                ACP_BACKEND_CLAUDE,
                {
                    "code": -32603,
                    "message": "Internal error",
                    "data": "5-hour limit reached - resets 5:50pm",
                },
            ),
            (
                ACP_BACKEND_CLAUDE,
                {
                    "code": -32603,
                    "message": "Internal error",
                    "data": "You've hit your weekly limit",
                },
            ),
            (
                ACP_BACKEND_CODEX,
                {
                    "code": -32603,
                    "message": "Internal error",
                    "data": "You've hit your usage limit.",
                },
            ),
            # The KAS shape itself, relayed by another harness, is not read either.
            (
                ACP_BACKEND_CLAUDE,
                _kas("You've reached your 5-hour usage limit.", reason="FIVE_HOUR"),
            ),
        ],
    )
    def test_other_harnesses_get_no_kiro_window(self, preview, backend, frame):
        preview(True)
        on = _raised(frame, backend=backend)
        preview(False)
        off = _raised(frame, backend=backend)
        assert on.usage_limit_window is None
        assert (str(on), on.usage_limit, on.usage_limit_reset_at, on.transient) == (
            str(off),
            off.usage_limit,
            off.usage_limit_reset_at,
            off.transient,
        )

    @pytest.mark.parametrize(
        "frame",
        [
            {"code": -32603, "message": "Internal error", "data": "hit your rate limit, try again"},
            {"code": -32000, "message": "Throttled", "data": {"errorType": "ThrottlingError"}},
            {"code": -32000, "message": "Hourly report ready", "data": {"errorType": ["x"]}},
        ],
    )
    def test_a_kiro_frame_that_is_no_limit_is_left_alone(self, preview, frame):
        preview(True)
        assert usage_limit_window.kiro_window_limit(frame, ACP_BACKEND_KAS) is None
        assert _raised(frame).usage_limit is False

    def test_a_gateway_error_keeps_its_own_path(self, preview):
        preview(True)
        frame = {
            "code": -32000,
            "message": "The model gateway refused the request: monthly usage limit",
            "data": {"errorType": "GatewayError"},
        }
        exc = _raised(frame)
        assert exc.kas_gateway_error == "GatewayError"
        assert exc.usage_limit is False


def test_the_preview_is_read_only_for_a_kiro_limit_frame(monkeypatch):
    reads: list[bool] = []

    def _read() -> bool:
        reads.append(True)
        return True

    monkeypatch.setattr(usage_limit_window, "usage_limit_windows_on", _read)
    usage_limit_window.kiro_window_limit({"code": -1, "message": "boom"}, ACP_BACKEND_KAS)
    usage_limit_window.kiro_window_limit(_kas("monthly usage limit"), ACP_BACKEND_CLAUDE)
    assert reads == []
    usage_limit_window.kiro_window_limit(_kas("monthly usage limit"), ACP_BACKEND_KAS)
    assert reads == [True]
