"""A retry hint past float range must not raise out of the tool-result classifier."""

from __future__ import annotations

import json

import pytest

from kiro_crew.dashboard.state_parts.injected_turns import build_infra_retry_prompt
from kiro_crew.recovery.ladder import L1_TOOL_CALL, RecoveryLadder, classify_infra_error


@pytest.mark.parametrize("shape", ["mapping", "json-text"])
def test_bignum_retry_after_is_classified_and_capped(shape):
    msg = "MCP gateway at capacity for pool: full"
    err = {"code": -32001, "message": msg, "data": {"retry_after_secs": 10**400}}
    payload = (
        err
        if shape == "mapping"
        else '{"code":-32001,"message":"%s","data":{"retry_after_secs":%s}}' % (msg, "9" * 400)
    )
    found = classify_infra_error(payload)
    assert found is not None
    assert found.error_class == "capacity"
    delay = RecoveryLadder().backoff_secs(L1_TOOL_CALL, 1, retry_after_secs=found.retry_after_secs)
    assert 0 < delay < float("inf")
    json.dumps(delay)


_MSG = "MCP gateway at capacity for pool: full"


@pytest.mark.parametrize(
    "payload",
    [
        {"code": -32001, "message": _MSG, "data": {"retry_after_secs": 10**400}},
        {"code": -32001, "message": _MSG, "data": {"retry_after_secs": float("inf")}},
        '{"code":-32001,"message":"%s","data":{"retry_after_secs":Infinity}}' % _MSG,
        "class: capacity, retry_after_secs=" + "9" * 400,
        "class: capacity, retry_after_secs=1e999",
    ],
    ids=["bignum", "inf", "json-infinity", "plain-text", "plain-text-exponent"],
)
def test_an_unusable_retry_hint_reaches_the_retry_prompt_as_no_hint(payload):
    # The prompt rounds the hint to whole seconds: an inf there raised after
    # the retry notice was written, so the retry was never queued.
    found = classify_infra_error(payload)
    assert found is not None and found.error_class == "capacity"
    prompt = build_infra_retry_prompt(found.error_class, found.retry_after_secs)
    assert "pause" not in prompt
    assert found.retry_after_secs is None
