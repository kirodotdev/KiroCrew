"""``classify_provider_error`` is the public face of the ACP client's provider
error vocabulary and never disagrees with the retry verdict.

The dependency coordinator's ACP adapter must not import the nine private ``_RE_*``
patterns and two private helpers from ``acp.client``; a rename there would have
silently disarmed the coordinator. The public classifier names the failure with
a closed-set ``kind`` and carries the retry verdict, and this file pins that the
verdict is exactly what ``_is_transient_raw_error`` says for the same frame.
"""

from __future__ import annotations

import pytest

from kiro_crew.acp import client as acp_client
from kiro_crew.acp.client import (
    PROVIDER_ERROR_AUTH,
    PROVIDER_ERROR_CONNECTION,
    PROVIDER_ERROR_CREDENTIAL_PROPAGATION,
    PROVIDER_ERROR_HTTP_5XX,
    PROVIDER_ERROR_MALFORMED_REQUEST,
    PROVIDER_ERROR_MODEL_UNAVAILABLE,
    PROVIDER_ERROR_THROTTLE,
    PROVIDER_ERROR_UNKNOWN,
    PROVIDER_ERROR_USAGE_LIMIT,
    classify_provider_error,
)

CASES = [
    ("You have reached your monthly usage limit for this model", PROVIDER_ERROR_USAGE_LIMIT),
    # Anthropic (Claude seat) allowance wording. These do not go
    # through Bedrock and name the rolling session / 5-hour and the fixed weekly
    # limit, each with a reset time.
    ("You've hit your session limit \u00b7 resets 5:50pm", PROVIDER_ERROR_USAGE_LIMIT),
    ("5-hour limit reached - resets 3pm", PROVIDER_ERROR_USAGE_LIMIT),
    ("You've reached your weekly limit. It resets Monday at 9am.", PROVIDER_ERROR_USAGE_LIMIT),
    # Kiro's cap on paid overage is a spent allowance; "overage" alone is not.
    ("You've reached your overage limit. (Request ID: 0f1e2d3c-aaaa)", PROVIDER_ERROR_USAGE_LIMIT),
    ("overage charges apply to this request", PROVIDER_ERROR_UNKNOWN),
    # Codex's usageLimitExceeded refusal names the allowance itself, not a window. The
    # captured frame spells "You've" plainly; Codex's own text uses U+2019 and may end
    # in a retry time.
    ("You've hit your usage limit.", PROVIDER_ERROR_USAGE_LIMIT),
    ("You\u2019ve hit your usage limit. Try again at 4:30 PM.", PROVIDER_ERROR_USAGE_LIMIT),
    ("You have reached your usage limit for this period.", PROVIDER_ERROR_USAGE_LIMIT),
    # z.ai's spent window omits "your" / "has been".
    (
        '429: {"code":"1308","message":"Usage limit reached for 5 hour. '
        'Your limit will reset at 2026-12-30 16:39:57"}',
        PROVIDER_ERROR_USAGE_LIMIT,
    ),
    ("Usage limit reached for 1 week.", PROVIDER_ERROR_USAGE_LIMIT),
    ("Improperly formed request: field x", PROVIDER_ERROR_MALFORMED_REQUEST),
    ("The model 'claude-x' is not available", PROVIDER_ERROR_MODEL_UNAVAILABLE),
    ("The model you've selected is temporarily unavailable", PROVIDER_ERROR_MODEL_UNAVAILABLE),
    ("ThrottlingException: Rate exceeded", PROVIDER_ERROR_THROTTLE),
    ("HTTP 429 too many requests, rate limit hit", PROVIDER_ERROR_THROTTLE),
    # A bare short-term rate limit with no spent-allowance wording stays a
    # retryable throttle — the fix must not reclassify genuine throttling. The
    # "hit/reached your ... limit" phrasing is a throttle too when the window is
    # "rate", since only the named windows (session/5-hour/weekly/...) are a
    # spent allowance.
    ("rate limit exceeded", PROVIDER_ERROR_THROTTLE),
    ("You've hit your rate limit", PROVIDER_ERROR_THROTTLE),
    ("AccessDeniedException: not allowed", PROVIDER_ERROR_AUTH),
    ("ECONNREFUSED 127.0.0.1:443", PROVIDER_ERROR_CONNECTION),
    ("Internal server error", PROVIDER_ERROR_HTTP_5XX),
    ("HTTP 503 upstream", PROVIDER_ERROR_HTTP_5XX),
    (
        "The system encountered an unexpected error. Try your request again.",
        PROVIDER_ERROR_HTTP_5XX,
    ),
    ("something nobody has seen before", PROVIDER_ERROR_UNKNOWN),
    # A limit that is close but not yet spent is not a spent allowance.
    ("You are approaching your usage limit.", PROVIDER_ERROR_UNKNOWN),
]


@pytest.mark.parametrize("text,kind", CASES, ids=[k for _, k in CASES])
def test_kind_is_named(text: str, kind: str) -> None:
    assert classify_provider_error(text).kind == kind


@pytest.mark.parametrize("text,kind", CASES, ids=[k for _, k in CASES])
def test_retry_verdict_matches_the_private_classifier(text: str, kind: str) -> None:
    error = {"code": -32000, "message": text, "data": text}
    verdict = classify_provider_error(f"{text} {text}", data=text)
    assert verdict.retryable is acp_client._is_transient_raw_error(error)
    assert verdict.terminal is (not verdict.retryable)


def test_malformed_request_reads_the_data_field_only() -> None:
    """A phrase echo in ``message`` must not flip an otherwise-transient frame."""
    verdict = classify_provider_error(
        "Improperly formed request wording in message; HTTP 503", data="HTTP 503"
    )
    assert verdict.kind == PROVIDER_ERROR_HTTP_5XX


def test_usage_limit_outranks_throttle_wording() -> None:
    verdict = classify_provider_error("monthly usage limit reached; rate limit exceeded")
    assert verdict.kind == PROVIDER_ERROR_USAGE_LIMIT and verdict.terminal


def test_credential_propagation_is_retryable_despite_auth_token() -> None:
    text = "UnrecognizedClientException: The security token included in the request is invalid"
    assert acp_client.is_credential_propagation_delay(text)
    assert classify_provider_error(text).kind == PROVIDER_ERROR_CREDENTIAL_PROPAGATION


def test_matched_token_is_short_and_never_the_message() -> None:
    long_text = "x" * 500 + " ThrottlingException"
    verdict = classify_provider_error(long_text)
    assert verdict.matched == "ThrottlingException"


def test_adapter_uses_no_private_client_names() -> None:
    import inspect

    from kiro_crew.taskq.adapters import acp_provider

    source = inspect.getsource(acp_provider)
    assert "client._RE_" not in source
    assert "client._is_" not in source


def test_zai_pi_usage_limit_tags_acp_error_terminal_and_non_kiro() -> None:
    frame = {
        "code": -32603,
        "message": "Internal error",
        "data": (
            "pi's model call failed (zai/glm-5.4): "
            '429: {"code":"1308","message":"Usage limit reached for 5 hour. '
            'Your limit will reset at 2026-12-30 16:39:57"}'
        ),
    }
    with pytest.raises(acp_client.AcpError) as info:
        acp_client._raise_acp_error(frame, backend="pi")
    assert info.value.transient is False
    assert info.value.usage_limit is True
    assert info.value.kiro_usage_limit is False
    assert info.value.sign_in_needed is False
    assert "Usage limit reached for 5 hour" in str(info.value)
