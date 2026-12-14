"""A provider's HTTP 429 in plain words ("Too many requests", "rate-limited") is a throttle.

The shared retry verdict (``transport_errors_classification._is_transient_raw_error``)
and ``classify_provider_error`` know a throttle by a named AWS exception
(``ThrottlingException``) or the words "rate limit" / "throttle". A harness that
relays the provider's HTTP 429 in plain words can carry neither: Claude Code on
Bedrock ends its own retries with ``API Error: 429 Too many tokens, please wait
before trying again.``, and Codex with ``exceeded retry limit, last status: 429 Too
Many Requests``. GitHub Copilot says ``Sorry, you have been rate-limited.``, which
``rate.?limit\\b`` does not read either. Each such frame must take the throttle
retry, and the dependency coordinator's ACP adapter must give the Codex frame the
same class as the chat path.

The controls pin what stays final: a spent allowance (the usage-limit check runs
ahead of the throttle check), a size refusal and an auth refusal.
"""

from __future__ import annotations

import pytest
import test_dashboard_chat_transient_throttle as _base

from kiro_crew import llm_helpers
from kiro_crew.acp.client import (
    PROVIDER_ERROR_AUTH,
    PROVIDER_ERROR_SESSION_EXPIRED,
    PROVIDER_ERROR_THROTTLE,
    PROVIDER_ERROR_UNKNOWN,
    PROVIDER_ERROR_USAGE_LIMIT,
    _is_transient_raw_error,
    classify_provider_error,
)
from kiro_crew.agent_sdk.drivers.acp import provider_data_text
from kiro_crew.taskq.adapters import acp_provider


def _frame(data: object, message: str = "Internal error") -> dict:
    return {"code": -32603, "message": message, "data": data}


# Claude Code on Bedrock, once its own retries are spent (claude-agent-acp seam).
_CLAUDE_BEDROCK_429 = _frame(
    {"errorKind": "unknown"},
    "Internal error: API Error: 429 Too many tokens, please wait before trying again.",
)
_CLAUDE_BEDROCK_429_REQUESTS = _frame(
    {"errorKind": "unknown"},
    "Internal error: API Error: 429 Too many requests, please wait before trying again.",
)
# Codex, once its own stream retries are spent.
_CODEX_429 = _frame("exceeded retry limit, last status: 429 Too Many Requests")
FRAMES = {
    "claude-bedrock-tokens": _CLAUDE_BEDROCK_429,
    "claude-bedrock-requests": _CLAUDE_BEDROCK_429_REQUESTS,
    "codex-retry-limit": _CODEX_429,
    # GitHub Copilot's throttle, and the other spellings a relay may use.
    "copilot-rate-limited": _frame(
        "Sorry, you have been rate-limited. Please wait a moment before trying again."
    ),
    "rate-limited": _frame("429: You are being rate limited"),
    "rate-limits": _frame("rate limits exceeded"),
    # A rate, a body or a short window after the reason phrase is still a throttle.
    "requests-per-minute": _frame("Too many requests per minute"),
    "status-line-and-body": _frame("429 Too Many Requests: slow down"),
    "last-minute": _frame("HTTP 429 Too Many Requests in the last minute"),
    "total-per-minute": _frame("429 Too Many Requests: total requests per minute exceeded"),
    # An hourly window clears on its own, like a per-minute one.
    "requests-per-hour": _frame("Too many requests per hour"),
}
# Throttle frames that were read as throttles already: their class stays.
ALREADY_THROTTLE = {
    "anthropic-rate-limit-error": _frame(
        {"errorKind": "unknown"},
        'Internal error: API Error: 429 {"type":"error","error":{"type":"rate_limit_error",'
        '"message":"Number of request tokens has exceeded your per-minute rate limit"}}',
    ),
    "throttling-exception": _frame(
        "ThrottlingException: Too many tokens, please wait before trying again."
    ),
}
# Final errors that share a word with the throttle family: they stay final.
FINAL = {
    "usage-limit": (
        _frame("monthly usage limit reached; rate limit exceeded"),
        PROVIDER_ERROR_USAGE_LIMIT,
    ),
    "size": (
        _frame({"errorKind": "unknown"}, "Internal error: API Error: 400 Input is too long."),
        PROVIDER_ERROR_UNKNOWN,
    ),
    "auth": (
        _frame("AccessDeniedException: User is not authorized to perform bedrock:InvokeModel"),
        PROVIDER_ERROR_AUTH,
    ),
    "approaching-usage-limit": (
        _frame("You are approaching your usage limit."),
        PROVIDER_ERROR_UNKNOWN,
    ),
    # "too many ..." naming a size or a daily quota is no throttle.
    "tokens-in-the-prompt": (
        _frame(
            {"errorKind": "unknown"}, "Internal error: API Error: 400 Too many tokens in the prompt"
        ),
        PROVIDER_ERROR_UNKNOWN,
    ),
    "tokens-size-limit": (
        _frame("too many tokens: size limit exceeded by 120 tokens. Try using fewer inputs."),
        PROVIDER_ERROR_UNKNOWN,
    ),
    "tokens-total": (
        _frame("too many tokens: total number of tokens in the prompt cannot exceed 4081"),
        PROVIDER_ERROR_UNKNOWN,
    ),
    "tokens-per-day": (
        _frame(
            {"errorKind": "unknown"},
            "Internal error: API Error: 429 Too many tokens per day, please wait before trying again.",
        ),
        PROVIDER_ERROR_UNKNOWN,
    ),
    "requests-in-a-batch": (_frame("413 Too many requests in this batch"), PROVIDER_ERROR_UNKNOWN),
}
# The ``rate.?limit`` / ``throttl...`` words keep their throttle verdict
# wherever they appear, an auth or a 4xx frame included.
ALREADY_THROTTLE_ANYWHERE = [
    "HTTP 403: rate limit exceeded",
    "AccessDeniedException: rate limit exceeded",
    "403 Forbidden: Request blocked by rate-based rule (rate limit exceeded)",
    "Weekly rate limit reached",
    "429 rate limit exceeded, limit 450 per minute",
]
# The plain-word throttle wordings that also name a refusal: each stays final,
# with the class (and so the shown text) the frame has without them.
STAYS_FINAL = {
    # An auth refusal or an expired session.
    "HTTP 403: too many requests": PROVIDER_ERROR_SESSION_EXPIRED,
    "HTTP 401 Unauthorized: rate-limited": PROVIDER_ERROR_SESSION_EXPIRED,
    "Your session has expired; too many requests": PROVIDER_ERROR_SESSION_EXPIRED,
    "AccessDeniedException: too many requests": PROVIDER_ERROR_AUTH,
    "AccessDeniedException: rate limited": PROVIDER_ERROR_AUTH,
    "401 Unauthorized: too many requests": PROVIDER_ERROR_UNKNOWN,
    "403 Forbidden: rate limited": PROVIDER_ERROR_UNKNOWN,
    "403 Forbidden: Too Many Requests - request blocked by WAF rate-based rule": (
        PROVIDER_ERROR_UNKNOWN
    ),
    "invalid api key: rate limited": PROVIDER_ERROR_UNKNOWN,
    "401 rate-limited token": PROVIDER_ERROR_UNKNOWN,
    # An explicit 4xx other than 429.
    "API Error: 400 Too many tokens": PROVIDER_ERROR_UNKNOWN,
    "API Error: 400 Too many requests, please wait": PROVIDER_ERROR_UNKNOWN,
    "Error code: 400 - too many tokens": PROVIDER_ERROR_UNKNOWN,
    "400 Bad Request: too many tokens": PROVIDER_ERROR_UNKNOWN,
    "Bad request (400): too many tokens": PROVIDER_ERROR_UNKNOWN,
    "ValidationException: Input is too long: too many tokens": PROVIDER_ERROR_UNKNOWN,
    "Error 403: too many requests": PROVIDER_ERROR_UNKNOWN,
    "HTTP error 403: too many requests": PROVIDER_ERROR_UNKNOWN,
    "Error 400: Too many tokens, please wait": PROVIDER_ERROR_UNKNOWN,
    "400: too many requests": PROVIDER_ERROR_UNKNOWN,
    "code 400: too many requests": PROVIDER_ERROR_UNKNOWN,
    "status=400 too many requests": PROVIDER_ERROR_UNKNOWN,
    "403 Too Many Requests": PROVIDER_ERROR_UNKNOWN,
    # "too many tokens" naming a size.
    "Too many tokens in request": PROVIDER_ERROR_UNKNOWN,
    "too many tokens in input": PROVIDER_ERROR_UNKNOWN,
    "too many tokens in the messages": PROVIDER_ERROR_UNKNOWN,
    "too many tokens in the conversation": PROVIDER_ERROR_UNKNOWN,
    "too many tokens per request": PROVIDER_ERROR_UNKNOWN,
    "Input has too many tokens": PROVIDER_ERROR_UNKNOWN,
    "prompt has too many tokens": PROVIDER_ERROR_UNKNOWN,
    "Your prompt contains too many tokens": PROVIDER_ERROR_UNKNOWN,
    "This model's maximum context length is 200000 tokens; your messages resulted in too "
    "many tokens": PROVIDER_ERROR_UNKNOWN,
    "too many tokens (max 200000)": PROVIDER_ERROR_UNKNOWN,
    "request contains too many tokens: 250000 > 200000": PROVIDER_ERROR_UNKNOWN,
    "too many tokens for this model": PROVIDER_ERROR_UNKNOWN,
    "too many tokens provided": PROVIDER_ERROR_UNKNOWN,
    "too many tokens. Please shorten your input": PROVIDER_ERROR_UNKNOWN,
    "too many tokens : total requests per minute": PROVIDER_ERROR_UNKNOWN,
    # A day-scale window.
    "Too many tokens/day": PROVIDER_ERROR_UNKNOWN,
    "too many tokens for today": PROVIDER_ERROR_UNKNOWN,
    "too many tokens today": PROVIDER_ERROR_UNKNOWN,
    "too many requests today": PROVIDER_ERROR_UNKNOWN,
    "Too many tokens daily": PROVIDER_ERROR_UNKNOWN,
    "Too many requests in the last 24 hours": PROVIDER_ERROR_UNKNOWN,
    "Too many requests per 24 hours": PROVIDER_ERROR_UNKNOWN,
    "too many requests for this month": PROVIDER_ERROR_UNKNOWN,
    "too many requests per week": PROVIDER_ERROR_UNKNOWN,
    "Too many requests this week": PROVIDER_ERROR_UNKNOWN,
    "Too many requests: weekly limit reached": PROVIDER_ERROR_USAGE_LIMIT,
    "too many requests per year": PROVIDER_ERROR_UNKNOWN,
    "Too many requests, retry in 2 weeks": PROVIDER_ERROR_UNKNOWN,
    "Too many requests, retry in 3 months": PROVIDER_ERROR_UNKNOWN,
    "Too many requests, retry in 2 years": PROVIDER_ERROR_UNKNOWN,
    # Any 4xx number other than 429 turns the plain-word reading off, so these
    # read by the other branches alone, a stray non-status number included.
    '{"status": 403, "message": "Too many requests"}': PROVIDER_ERROR_UNKNOWN,
    '{"statusCode":400,"message":"too many requests"}': PROVIDER_ERROR_UNKNOWN,
    "412 Precondition Failed: Too many requests": PROVIDER_ERROR_UNKNOWN,
    "Too many requests per minute (limit: 400)": PROVIDER_ERROR_UNKNOWN,
    "Too many requests, retry after 400-800 ms": PROVIDER_ERROR_UNKNOWN,
    "Too many requests. Request id 401-abc": PROVIDER_ERROR_UNKNOWN,
    "429 Too Many Requests, limit 450 per minute": PROVIDER_ERROR_UNKNOWN,
    "you have been rate-limited for 7 days": PROVIDER_ERROR_UNKNOWN,
    # A spent or blocked allowance.
    "too many tokens - daily quota exceeded": PROVIDER_ERROR_UNKNOWN,
    "too many requests: daily quota exceeded": PROVIDER_ERROR_UNKNOWN,
    "too many requests: you have used all of your premium requests": PROVIDER_ERROR_UNKNOWN,
    "Your credit balance is too low; too many requests": PROVIDER_ERROR_UNKNOWN,
    "You exceeded your current quota (rate-limited)": PROVIDER_ERROR_UNKNOWN,
    "Your account has been suspended for too many requests": PROVIDER_ERROR_UNKNOWN,
    "too many requests from this IP address have been blocked": PROVIDER_ERROR_UNKNOWN,
    "API key rate-limited permanently: contact support": PROVIDER_ERROR_UNKNOWN,
}


def _kind(frame: dict) -> str:
    data = provider_data_text(frame)
    return classify_provider_error(f"{data} {frame['message']}", data=data).kind


@pytest.mark.parametrize(
    "frame",
    [*FRAMES.values(), *ALREADY_THROTTLE.values()],
    ids=[*FRAMES.keys(), *ALREADY_THROTTLE.keys()],
)
def test_frame_is_a_retryable_throttle(frame):
    assert _is_transient_raw_error(frame) is True
    exc = _base._error(frame)
    assert exc.transient is True, str(exc)
    assert exc.throttle is True, str(exc)
    assert _kind(frame) == PROVIDER_ERROR_THROTTLE


@pytest.mark.parametrize("frame,kind", FINAL.values(), ids=FINAL.keys())
def test_a_final_error_stays_final(frame, kind):
    assert _is_transient_raw_error(frame) is False
    exc = _base._error(frame)
    assert exc.transient is False, str(exc)
    assert exc.throttle is False, str(exc)
    assert _kind(frame) == kind


@pytest.mark.parametrize("text", ALREADY_THROTTLE_ANYWHERE)
def test_main_throttle_words_keep_their_verdict_in_any_frame(text):
    frame = _frame(text)
    assert _is_transient_raw_error(frame) is True
    assert _base._error(frame).throttle is True
    assert _kind(frame) == PROVIDER_ERROR_THROTTLE


@pytest.mark.parametrize("text,kind", STAYS_FINAL.items(), ids=list(STAYS_FINAL))
@pytest.mark.parametrize("field", ["data", "message"])
def test_a_plain_word_throttle_in_a_refusal_stays_final(text, kind, field):
    frame = _frame(text) if field == "data" else {"code": -32603, "message": text}
    assert _is_transient_raw_error(frame) is False
    exc = _base._error(frame)
    assert exc.transient is False, str(exc)
    assert exc.throttle is False, str(exc)
    assert "throttling requests" not in str(exc)
    assert _kind(frame) == kind


def test_codex_frame_gets_one_class_from_both_readers():
    signal = acp_provider.classify_raw_error(_CODEX_429)
    assert signal is not None and signal.kind == "rate_limited"
    assert _base._error(_CODEX_429).throttle is True, "the chat path and the task queue disagree"


# The throttle suite's real ``_run_chat`` harness, used without re-collecting its tests.
_HARNESS = _base.TestThrottledTurnRetry()


@pytest.mark.asyncio
@pytest.mark.parametrize("frame", FRAMES.values(), ids=FRAMES.keys())
async def test_one_429_then_success_lands_the_answer(tmp_path, monkeypatch, frame):
    kas = _base._KasHistory(failures=1, frame=frame)
    waits: list[float] = []
    _state, slot, _client, outcomes = await _HARNESS._run(tmp_path, monkeypatch, kas, waits=waits)
    assert kas.calls == 2, f"prompts sent: {kas.calls} (the 429 was not retried)"
    assert any("ok-result" in t for t in _HARNESS._assistant_texts(slot))
    # The existing throttle ladder, with its own first wait.
    base = llm_helpers.THROTTLE_RETRY_BASE_DELAY
    assert len(waits) == 1 and base <= waits[0] <= 1.25 * base, waits
    outcomes.assert_called_once_with("throttle", "recovered", 1)
