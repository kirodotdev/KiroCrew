"""KAS's model-gateway errors keep KAS's words, with no sign-in, retry or reset.

KAS answers a model call that its organization's gateway failed with a JSON-RPC
error whose ``data.errorType`` is a gateway type and whose ``message`` KAS wrote:
"Your organization's gateway returned an error (HTTP 403): Blocked by policy".
The core's text rules read that ``HTTP 403`` as an expired Kiro sign-in, and a 429
or 503 as a provider throttle or 5xx to retry. A frame of a gateway type now
raises KAS's message, terminal and untagged. Untyped frames and KAS's other types
keep the formatter's handling.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.acp.client import AcpError, _raise_acp_error
from kiro_crew.llm_helpers_parts.backend_errors import (
    acp_error_is_server_error,
    acp_error_is_session_not_found,
    acp_error_is_throttle,
    acp_error_is_transient,
    acp_error_needs_sign_in,
    is_context_overflow_error,
    is_prompt_busy,
)

#: KAS's gateway error types, as kiro-agent's ``acp-type-covenant`` exports them.
_GATEWAY_TYPES = (
    "GatewayAttestationError",
    "GatewayConfigurationError",
    "GatewayError",
    "GatewayKeyFileUnreadableError",
    "GatewayKeyFileUnwritableError",
    "GatewayKeyMissingError",
    "GatewayKeyRejectedError",
    "GatewayKeySwitchedError",
    "GatewayNoReplyError",
)
_MESSAGE_MAX_CHARS = 500

_RETURNED = "Your organization\u2019s gateway returned an error"
_BLOCKED = f"{_RETURNED} (HTTP 403): Blocked by policy"


def _frame(message: str, error_type: str = "GatewayError", retry: str = "CLIENT_ERROR") -> dict:
    """The frame KAS's ``toRequestError`` sends for a gateway-mode failure."""
    return {
        "code": -32000,
        "message": message,
        "data": {
            "errorType": error_type,
            "retryErrorType": retry,
            "requestId": "5f0c1d2e-0000-4000-8000-000000000001",
            "errorSource": "gateway",
        },
    }


def _raised(frame: dict, backend: str = "kas") -> AcpError:
    with pytest.raises(AcpError) as raised:
        _raise_acp_error(frame, None, backend=backend)
    return raised.value


def test_a_gateway_403_is_the_gateways_error_not_a_kiro_sign_in():
    err = _raised(_frame(_BLOCKED))
    assert str(err) == _BLOCKED
    assert err.user_worded is True
    assert getattr(err, "kas_gateway_error", "") == "GatewayError"
    assert err.sign_in_needed is False and err.auth_required is False
    assert err.auth_error_code == ""
    assert acp_error_needs_sign_in(err) is False


@pytest.mark.parametrize(
    ("status", "retry"),
    [("401", "CLIENT_ERROR"), ("429", "THROTTLING"), ("503", "TRANSIENT"), ("500", "TRANSIENT")],
)
def test_no_gateway_status_is_retried_or_read_as_kiros(status, retry):
    """KAS already retried a 429 or 5xx against the gateway; the turn is not resent."""
    err = _raised(_frame(f"{_RETURNED} (HTTP {status}): upstream said no", retry=retry))
    assert err.transient is False
    assert acp_error_is_transient(err) is False
    assert acp_error_is_throttle(err) is False
    assert acp_error_is_server_error(err) is False
    assert err.connection_failure is False and err.throttle is False and err.server_error is False
    assert err.user_rate_limit is False and err.model_unavailable is False
    assert acp_error_needs_sign_in(err) is False


@pytest.mark.parametrize("error_type", _GATEWAY_TYPES)
def test_every_gateway_type_raises_kass_message(error_type):
    message = f"Kiro message for {error_type}."
    err = _raised(_frame(message, error_type))
    assert str(err) == message
    assert getattr(err, "kas_gateway_error", "") == error_type
    assert err.transient is False and err.user_worded is True


@pytest.mark.parametrize("backend", ["kas", "kiro", ""])
def test_the_type_decides_on_any_backend(backend):
    assert getattr(_raised(_frame(_BLOCKED), backend), "kas_gateway_error", "") == "GatewayError"


@pytest.mark.parametrize(
    "text",
    [
        f"{_RETURNED}: prompt already in progress",
        f"{_RETURNED}: Session not found",
        f"{_RETURNED}: the context window was exceeded, input is too long",
    ],
    ids=["busy", "session", "overflow"],
)
def test_no_phrase_in_the_gateways_text_resets_or_recycles_the_session(text):
    err = _raised(_frame(text))
    assert type(err) is AcpError
    assert is_prompt_busy(err) is False
    assert acp_error_is_session_not_found(err) is False
    assert is_context_overflow_error(err) is False
    assert err.structural_terminal is False and err.context_overflow is False


def test_the_message_is_scrubbed_one_line_and_bounded():
    secret = "sk-proj-" + "a" * 48
    message = f"{_RETURNED} (HTTP 400): bad key {secret}\nforged log line\u2028x\u202e" + "y" * 900
    shown = str(_raised(_frame(message)))
    assert secret not in shown
    assert "\n" not in shown and "\u2028" not in shown and "\u202e" not in shown
    assert len(shown) == _MESSAGE_MAX_CHARS


def test_an_empty_message_shows_the_type():
    assert str(_raised(_frame("", "GatewayNoReplyError"))) == "GatewayNoReplyError"


def test_an_untyped_frame_with_the_same_text_keeps_todays_handling():
    """The narrowing: only a gateway type skips the text rules."""
    err = _raised({"code": -32000, "message": _BLOCKED, "data": {"requestId": "r"}})
    assert getattr(err, "kas_gateway_error", "") == ""
    assert err.sign_in_needed is True


@pytest.mark.parametrize("error_type", ["ModelThrottleError", "ServiceThrottleError"])
def test_kass_other_types_keep_todays_retry(error_type):
    err = _raised(_frame("Too many requests (HTTP 429), please wait", error_type, "THROTTLING"))
    assert getattr(err, "kas_gateway_error", "") == ""
    assert err.transient is True and err.throttle is True


@pytest.mark.parametrize(
    "data",
    [
        "GatewayError",
        {"errorType": 7},
        {"errorType": ["GatewayError"]},
        {"errorType": "gatewayerror"},
    ],
    ids=["string-data", "number-type", "list-type", "wrong-case"],
)
def test_a_frame_that_does_not_name_a_gateway_type_exactly_is_not_one(data):
    err = _raised({"code": -32000, "message": _BLOCKED, "data": data})
    assert getattr(err, "kas_gateway_error", "") == ""


def test_the_kas_knowledge_worker_does_not_read_it_as_signed_out():
    from kiro_crew.knowledge import llm_pool, llm_pool_session

    err = _raised(_frame(f"{_RETURNED} (HTTP 401): Unauthorized"))
    assert llm_pool_session._kas_signed_out(err) is False
    assert asyncio.run(llm_pool._kiro_cli_signed_out(err)) is False


@pytest.mark.parametrize("status", ["401", "403", "429", "503"])
def test_the_task_queue_parks_nothing_on_it(status):
    """No adapter reads the gateway's status: not http's, not GitHub's, not the provider's."""
    from kiro_crew.taskq.dependency import classify_exception

    err = _raised(_frame(f"{_RETURNED} (HTTP {status}): the GitHub upstream said no"))
    assert classify_exception(err) is None
    assert classify_exception(err, "github:api") is None


def test_an_untyped_frame_with_the_same_status_is_still_a_dependency_wait():
    from kiro_crew.taskq.dependency import classify_exception

    err = _raised({"code": -32000, "message": f"{_RETURNED} (HTTP 503): upstream", "data": {}})
    assert classify_exception(err) is not None


def test_the_module_lists_exactly_the_covenants_types():
    from kiro_crew.acp.kas_gateway_errors import KAS_GATEWAY_ERROR_TYPES, is_kas_gateway_error

    assert KAS_GATEWAY_ERROR_TYPES == frozenset(_GATEWAY_TYPES)
    assert is_kas_gateway_error(_raised(_frame(_BLOCKED))) is True
    assert is_kas_gateway_error(ValueError("GatewayError")) is False


def test_the_log_keeps_the_frame_and_its_request_id():
    err = _raised(_frame(_BLOCKED))
    assert "5f0c1d2e-0000-4000-8000-000000000001" in err.raw_detail
    assert "GatewayError" in err.raw_detail


def test_a_machine_mode_session_keeps_the_gateways_error():
    """A gateway text that names a token class is not the host token's refusal."""
    from types import SimpleNamespace

    from kiro_crew.agent_sdk import kas_machine

    auth = kas_machine.MachineAuth(
        token_path="/nonexistent/token",
        endpoint="https://example.invalid",
        control_plane_endpoint="https://example.invalid",
        region="us-east-1",
        env_drop=(),
    )
    machine = SimpleNamespace(_kas_machine_auth=auth)
    assert kas_machine.runs_machine_auth(machine) is True
    text = f"{_RETURNED} (HTTP 401): TokenExpiredError from the upstream proxy"
    with pytest.raises(AcpError) as caught:
        kas_machine.raise_turn_error(machine, _frame(text), None, backend="kas")
    assert str(caught.value) == text
    assert getattr(caught.value, "kas_gateway_error", "") == "GatewayError"


def test_the_dashboard_runner_reads_a_busy_prompt_through_the_guarded_predicate():
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.llm_helpers_parts import backend_errors

    assert chat_runner.is_prompt_busy is backend_errors.is_prompt_busy
