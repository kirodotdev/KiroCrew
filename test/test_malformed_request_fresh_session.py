"""A request the model service could not parse offers the chat a fresh session.

kiro-cli's ``Improperly formed request`` and the claude adapter's ``The request
body is not valid JSON`` are refused again on every retry and by ``/compact``,
which re-sends the same history to be summarized. The dashboard's way past it is
the overflow card's "Start a fresh session": a new native conversation seeded
from the transcript's text. These tests pin the tag that selects that card and
the row kind the card reads.
"""

from __future__ import annotations

import pytest

from kiro_crew.acp.client import AcpError, _raise_acp_error
from kiro_crew.dashboard.chat_runner import _terminal_error_meta
from kiro_crew.dashboard.chat_utils import CONTEXT_OVERFLOW_KIND

_KIRO_MALFORMED = {
    "code": -32000,
    "message": "Internal error",
    "data": "Improperly formed request. (request_id: 863ae6fe-de1d-4149-b3ff-6ee02d8d58a2)",
}

_ADAPTER_INVALID_BODY = {
    "code": -32603,
    "message": (
        "Internal error: API Error: 400 The request body is not valid JSON: "
        "invalid escape at line 1 column 829692"
    ),
    "data": {"errorKind": "unknown"},
}


def _raised(error: dict, backend: str = "") -> AcpError:
    with pytest.raises(AcpError) as excinfo:
        _raise_acp_error(error, backend=backend)
    return excinfo.value


@pytest.mark.parametrize(
    ("frame", "backend"), [(_KIRO_MALFORMED, ""), (_ADAPTER_INVALID_BODY, "claude")]
)
def test_the_row_offers_the_fresh_session(frame: dict, backend: str) -> None:
    err = _raised(frame, backend)
    assert _terminal_error_meta(err) == {"kind": CONTEXT_OVERFLOW_KIND}
    assert err.malformed_request is True
    assert err.structural_terminal is True
    # Nothing is too large, so the overflow's own tag stays off.
    assert err.context_overflow is False


def test_a_phrase_echo_in_message_only_is_not_malformed() -> None:
    frame = {
        "code": -32603,
        "message": "Improperly formed request",
        "data": "HTTP 503 Service Unavailable",
    }
    err = _raised(frame)
    assert err.malformed_request is False
    assert _terminal_error_meta(err) is None


def test_the_sign_in_fix_outranks_it() -> None:
    from kiro_crew.dashboard.chat_utils import AUTH_REQUIRED_KIND

    err = _raised(_KIRO_MALFORMED)
    err.auth_required = True
    assert _terminal_error_meta(err) == {"kind": AUTH_REQUIRED_KIND}
