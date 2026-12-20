"""The fake backend's shared request limit reads as Kiro's per-user limit."""

from __future__ import annotations

import json
import sys

import pytest

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.transport_errors import _raise_acp_error
from kiro_crew.testing import fake_acp_rate_limit as rl


@pytest.fixture
def rate_dir(tmp_path, monkeypatch):
    monkeypatch.setenv(rl.RATE_DIR_ENV, str(tmp_path))
    monkeypatch.setenv(rl.BURST_ENV, "2")
    monkeypatch.setenv(rl.PER_SEC_ENV, "0")
    monkeypatch.setenv(rl.CALLS_ENV, "1")
    monkeypatch.setenv(rl.CALL_SECS_ENV, "0")
    monkeypatch.setattr(rl, "_ATTEMPT_PAUSES", (0.0, 0.0))
    return tmp_path


def test_the_bucket_admits_its_burst_then_fails_the_prompt(rate_dir):
    assert rl.run_turn("s1", "[[ID:a]] hi") is None
    assert rl.run_turn("s2", "[[ID:b]] hi") is None
    frame = rl.run_turn("s3", "[[ID:c]] hi")
    assert frame is not None and frame["data"]["errorType"] == "ClientThrottleError"
    rows = [json.loads(x) for x in (rate_dir / "requests.jsonl").read_text().splitlines()]
    assert [r["outcome"] for r in rows] == [
        "ok",
        "ok",
        "throttled",
        "throttled",
        "throttled",
        "failed",
    ]
    assert rows[-1]["id"] == "c"


def test_the_bucket_needs_no_fcntl_import(rate_dir, monkeypatch):
    # Windows has no fcntl module. A None entry makes ``import fcntl`` raise as it
    # does there; the bucket takes the cross-platform lock helper instead.
    monkeypatch.setitem(sys.modules, "fcntl", None)
    assert rl.run_turn("s1", "[[ID:a]] hi") is None
    assert (rate_dir / "bucket.json").is_file()


def test_its_frame_is_read_as_the_per_user_limit(rate_dir):
    with pytest.raises(AcpError) as info:
        _raise_acp_error(rl.throttle_frame(), None, backend="kas")
    assert info.value.user_rate_limit is True and info.value.transient is True


def test_off_without_a_directory(monkeypatch):
    monkeypatch.delenv(rl.RATE_DIR_ENV, raising=False)
    assert not rl.active() and rl.run_turn("s", "hi") is None
