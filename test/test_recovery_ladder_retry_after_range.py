"""A retry hint past float range must not raise out of the tool-result classifier."""

from __future__ import annotations

import json

import pytest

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
