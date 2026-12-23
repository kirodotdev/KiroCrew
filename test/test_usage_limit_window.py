"""A spent Kiro limit (``acp/usage_limit_window.py``) and what the raise path does with it.

Pinned here:

* :func:`is_kiro_limit` reads the KAS 402 type, the shared limit pattern and the two
  Kiro sentences that pattern misses, for the Kiro family only;
* a Kiro limit raises a terminal ``usage_limit`` error tagged ``kiro_usage_limit``,
  whose reset is the text clause's alone (the 402 names none), and asks for a usage
  refresh; the service's ``WINDOW_LIMIT_EXCEEDED`` reason changes nothing;
* the row carries no window;
* another harness's limit, a frame that is no limit, and a KAS gateway error ask for
  no refresh and carry no Kiro tag.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from usage_limit_fakes import REQUEST_ID, kas_402_error, window_402_error

from kiro_crew import usage_limit_pause
from kiro_crew.acp.client import AcpError, _raise_acp_error
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
)
from kiro_crew.acp.usage_limit_window import KIRO_LIMIT_BACKENDS, is_kiro_limit

_REQ = "8182dc3a-700a-4832-bd91-563bf5875626"

_LIMIT_TAIL = (
    " Retrying will not help until the limit resets. Check your plan's usage "
    "allowance, or switch to a model or account tier with remaining capacity."
    f" (request_id: {REQUEST_ID})"
)

_SENTENCES = [
    "You've reached your monthly usage limit.",
    "You've reached your weekly usage limit.",
    "You've reached your usage limit for now.",
    "You've reached your hourly usage limit.",
    "You've reached your 5-hour usage limit.",
]


@pytest.fixture(autouse=True)
def _fresh_pause_state():
    usage_limit_pause.reset_state()
    yield
    usage_limit_pause.reset_state()


def _raised(frame: dict, backend: str = ACP_BACKEND_KAS) -> AcpError:
    with pytest.raises(AcpError) as caught:
        _raise_acp_error(frame, None, backend=backend)
    return caught.value


def _meta(exc: AcpError) -> dict | None:
    from kiro_crew.dashboard.chat_runner import _terminal_error_meta

    return _terminal_error_meta(exc)


class TestIsKiroLimit:
    @pytest.mark.parametrize("backend", sorted(KIRO_LIMIT_BACKENDS))
    def test_the_kas_402_type_is_a_limit_whatever_its_sentence(self, backend):
        assert is_kiro_limit(kas_402_error("Something odd happened."), backend)

    def test_the_older_kiro_cli_type_is_a_limit(self):
        frame = {"code": -32000, "message": "x", "data": {"errorType": "MonthlyLimitError"}}
        assert is_kiro_limit(frame, ACP_BACKEND_KIRO)

    @pytest.mark.parametrize(
        "text",
        [
            "You've reached your hourly usage limit.",
            "You've reached your 5-hour usage limit.",
            "You've reached your five hour usage limit.",
            "The monthly usage limit has been reached",
        ],
    )
    def test_a_limit_sentence_with_no_type_is_a_limit(self, text):
        assert is_kiro_limit({"code": -32603, "message": "Internal error", "data": text}, "")

    @pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, "other"])
    def test_another_harness_is_never_a_kiro_limit(self, backend):
        assert not is_kiro_limit(kas_402_error(), backend)

    @pytest.mark.parametrize(
        "frame",
        [
            None,
            "UsageLimitReachedError",
            {"code": -32603, "message": "Internal error", "data": "hit your rate limit, try again"},
            {"code": -32000, "message": "Throttled", "data": {"errorType": "ThrottlingError"}},
            {"code": -32000, "message": "Report ready", "data": {"errorType": ["x"]}},
        ],
    )
    def test_a_frame_that_is_no_limit(self, frame):
        assert not is_kiro_limit(frame, ACP_BACKEND_KAS)


@pytest.mark.parametrize(
    ("sentence", "limit"),
    [("You've reached your weekly limit.", True), ("You have reached the limit.", False)],
)
def test_a_reason_the_engine_does_not_know_is_read_from_its_text_alone(sentence, limit):
    # KAS forwards such a refusal untyped: no errorType, the service's sentence in details.
    frame = {"code": -32603, "message": "Internal error", "data": {"details": sentence}}
    assert is_kiro_limit(frame, ACP_BACKEND_KAS) is limit


class TestRaisePath:
    @pytest.mark.parametrize("sentence", _SENTENCES)
    @pytest.mark.parametrize("make", [kas_402_error, window_402_error], ids=["kas", "reason"])
    def test_a_kiro_402_is_a_terminal_limit_that_asks_for_a_refresh(self, sentence, make):
        exc = _raised(make(sentence))
        assert str(exc) == sentence + _LIMIT_TAIL
        assert exc.usage_limit is True
        assert exc.kiro_usage_limit is True
        assert exc.usage_limit_reset_at is None
        assert exc.transient is False
        assert usage_limit_pause.take_refresh_request() is True
        assert _meta(exc) == {"kind": "usage_limit"}

    def test_the_reset_is_the_text_clause_alone(self):
        exc = _raised(kas_402_error("You've hit your session limit \u00b7 resets in 2 hours"))
        assert exc.usage_limit is True and exc.kiro_usage_limit is True
        assert exc.usage_limit_reset_at is not None
        reset_iso = datetime.fromtimestamp(exc.usage_limit_reset_at, tz=timezone.utc).isoformat()
        assert _meta(exc) == {"kind": "usage_limit", "reset_at": reset_iso}

    def test_the_older_kiro_cli_shape_reads_too(self):
        frame = {
            "code": -32603,
            "message": "Internal error",
            "data": f"MonthlyLimitError: The monthly usage limit has been reached (request_id: {_REQ})",
        }
        exc = _raised(frame, backend=ACP_BACKEND_KIRO)
        assert exc.usage_limit is True and exc.kiro_usage_limit is True
        assert usage_limit_pause.take_refresh_request() is True

    def test_an_empty_backend_is_the_kiro_id(self):
        exc = _raised(kas_402_error("You've reached your 5-hour usage limit."), backend="")
        assert exc.kiro_usage_limit is True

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
                ACP_BACKEND_CODEX,
                {
                    "code": -32603,
                    "message": "Internal error",
                    "data": "You've hit your usage limit.",
                },
            ),
            # The KAS shape itself, relayed by another harness, is not read either.
            (ACP_BACKEND_CLAUDE, kas_402_error("You've reached your 5-hour usage limit.")),
        ],
    )
    def test_another_harness_gets_no_kiro_tag_and_no_refresh(self, backend, frame):
        exc = _raised(frame, backend=backend)
        assert exc.kiro_usage_limit is False
        assert usage_limit_pause.take_refresh_request() is False

    @pytest.mark.parametrize(
        "frame",
        [
            {"code": -32603, "message": "Internal error", "data": "hit your rate limit, try again"},
            {"code": -32000, "message": "Throttled", "data": {"errorType": "ThrottlingError"}},
            {"code": -32000, "message": "Report ready", "data": {"errorType": ["x"]}},
        ],
    )
    def test_a_kiro_frame_that_is_no_limit_is_left_alone(self, frame):
        exc = _raised(frame)
        assert exc.usage_limit is False and exc.kiro_usage_limit is False
        assert usage_limit_pause.take_refresh_request() is False

    def test_a_gateway_error_keeps_its_own_path(self):
        frame = {
            "code": -32000,
            "message": "The model gateway refused the request: monthly usage limit",
            "data": {"errorType": "GatewayError"},
        }
        exc = _raised(frame)
        assert exc.kas_gateway_error == "GatewayError"
        assert exc.usage_limit is False and exc.kiro_usage_limit is False
        assert usage_limit_pause.take_refresh_request() is False
