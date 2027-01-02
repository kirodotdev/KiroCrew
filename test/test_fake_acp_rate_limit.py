"""The fake backend's shared request limit reads as Kiro's per-user limit."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.transport_errors import _raise_acp_error
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing import fake_acp_backend
from kiro_crew.testing import fake_acp_rate_limit as rl
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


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
    assert rl.run_turn("s", "hi") is None


def test_a_backend_that_cannot_import_the_limit_still_replies(tmp_path, monkeypatch, capsys):
    # An interpreter without kiro_crew cannot load the limit. A None entry makes the
    # import raise as it does there; the prompt still gets its reply, and stderr says
    # the directory was ignored.
    import io

    import kiro_crew.testing as testing_pkg
    from kiro_crew.testing import fake_acp_backend as fab

    monkeypatch.setenv(rl.RATE_DIR_ENV, str(tmp_path))
    monkeypatch.delattr(testing_pkg, "fake_acp_rate_limit")
    monkeypatch.setitem(sys.modules, "kiro_crew.testing.fake_acp_rate_limit", None)
    monkeypatch.setattr(fab, "_SESSIONS", {})
    out = io.StringIO()
    monkeypatch.setattr(fab.sys, "stdout", out)

    def request(req_id, method, params):
        out.seek(0)
        out.truncate()
        fab._handle({"id": req_id, "method": method, "params": params})
        return [json.loads(line) for line in out.getvalue().splitlines()]

    new = request(1, "session/new", {"cwd": str(tmp_path), "mcpServers": []})
    sid = new[0]["result"]["sessionId"]
    frames = request(
        2, "session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "hi"}]}
    )
    reply = [f for f in frames if f.get("id") == 2]
    assert len(reply) == 1 and "result" in reply[0]
    assert not (tmp_path / "requests.jsonl").exists()
    assert f"{rl.RATE_DIR_ENV} ignored" in capsys.readouterr().err


def test_a_backend_run_by_path_with_no_kiro_crew_installed_still_limits(tmp_path):
    """``-S -E`` drops site-packages and ``PYTHONPATH``, so only the file's own checkout is left."""
    frames = [
        {"id": 1, "method": "session/new", "params": {"cwd": str(tmp_path), "mcpServers": []}},
        *(
            {
                "id": n,
                "method": "session/prompt",
                "params": {"sessionId": "fake-1", "prompt": [{"type": "text", "text": "hi"}]},
            }
            for n in (2, 3)
        ),
    ]
    env = {
        **os.environ,
        rl.RATE_DIR_ENV: str(tmp_path),
        rl.BURST_ENV: "1",
        rl.PER_SEC_ENV: "0",
        rl.CALLS_ENV: "1",
    }
    done = subprocess.run(
        [sys.executable, "-S", "-E", str(fake_acp_backend.__file__), "acp"],
        input="".join(json.dumps({"jsonrpc": "2.0", **frame}) + "\n" for frame in frames),
        capture_output=True,
        **UTF8_TEXT,
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    answers = {m["id"]: m for m in map(json.loads, done.stdout.splitlines()) if "id" in m}
    assert "result" in answers[2]
    assert answers[3]["error"]["data"]["errorType"] == "ClientThrottleError"
    rows = [json.loads(x) for x in (tmp_path / "requests.jsonl").read_text("utf-8").splitlines()]
    assert [r["outcome"] for r in rows] == ["ok", "throttled", "throttled", "throttled", "failed"]
