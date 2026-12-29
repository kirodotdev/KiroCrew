"""A malformed ``meteringUsage`` credit value must read as absent, never abort or poison a turn."""

from __future__ import annotations

import math

import pytest
from acp_runtime_helpers import _make_runtime, _register

from kiro_crew.acp._dispatch import parse_metadata
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.types import JsonRpcMessage

_BAD = [
    pytest.param(10**400, id="bignum"),
    pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="inf"),
    pytest.param(float("-inf"), id="neg_inf"),
    pytest.param(-2.0, id="negative"),
    pytest.param(True, id="bool"),
]


def _params(value: object) -> dict:
    return {"meteringUsage": [{"unit": "credit", "value": value}, {"unit": "credit", "value": 0.5}]}


@pytest.mark.parametrize("value", _BAD)
def test_client_track_metadata_skips_bad_credit(value):
    client = AcpClient()
    client._track_metadata(JsonRpcMessage(method="_kiro.dev/metadata", params=_params(value)))
    assert client.last_prompt_stats.credits == pytest.approx(0.5)


@pytest.mark.parametrize("value", _BAD)
def test_parse_metadata_skips_bad_credit(value):
    _pct, credits = parse_metadata(_params(value))
    assert math.isfinite(credits)
    assert credits == pytest.approx(0.5)


_HUGE = {"meteringUsage": [{"unit": "credit", "value": 1e308}] * 2}


def test_finite_credits_that_sum_past_float_range_keep_a_finite_total():
    _pct, credits = parse_metadata(_HUGE)
    assert credits == 1e308
    client = AcpClient()
    client._track_metadata(JsonRpcMessage(method="_kiro.dev/metadata", params=_HUGE))
    assert client.last_prompt_stats.credits == 1e308


def _frame(value: float) -> JsonRpcMessage:
    params = {"meteringUsage": [{"unit": "credit", "value": value}]}
    return JsonRpcMessage(method="_kiro.dev/metadata", params=params)


def test_two_huge_frames_keep_the_client_turn_total_finite():
    client = AcpClient()
    client._track_metadata(_frame(1e308))
    client._track_metadata(_frame(1e308))
    assert client.last_prompt_stats.credits == 1e308
    client._track_metadata(_frame(1e308), between_turns=True)
    client._track_metadata(_frame(1e308), between_turns=True)
    assert client._between_turn_credits == 1e308


def test_two_huge_frames_keep_the_session_handle_turn_total_finite():
    rt, _, _ = _make_runtime()
    handle = AcpSessionHandle("sA", _register(rt, "sA")["sA"], rt)
    handle._track_metadata(_frame(1e308))  # no turn running: held for the next one
    handle._track_metadata(_frame(1e308))
    assert handle._between_turn_credits == 1e308
    handle._turn_done.clear()  # a turn is running
    handle._track_metadata(_frame(1e308))
    handle._track_metadata(_frame(1e308))
    assert handle.last_prompt_stats.credits == 1e308
