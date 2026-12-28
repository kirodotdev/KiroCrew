"""A closed terminal (SIGHUP) or a SIGTERM stops a headless run as Ctrl-C does.

Each case runs ``cli_chat_headless.run()`` in a child process against an in-memory
gateway that signals the child on its first poll, so a regression kills the child
instead of the test worker.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
from spawn_test_helpers import unblocked_signals

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals"),
    # One worker runs the module's children one after another.
    pytest.mark.xdist_group("cli_chat_headless_signals"),
]

CHILD = r"""
import json, os, signal, sys
from pathlib import Path
from types import SimpleNamespace

from kiro_crew import cli_chat_headless as h

sig = getattr(signal, sys.argv[1])
if sys.argv[2] == "ignored":
    signal.signal(sig, signal.SIG_IGN)
h.ledger_items = lambda client, slot: []
h.usage_credits = lambda slots, since: 0.0
h.transcript_path = lambda slot: Path("t.jsonl")
calls = []


class Gateway:
    polls = 0

    def sign_in(self):
        pass

    def call(self, method, path, body=None, timeout=60):
        calls.append([method, path])
        if sys.argv[2] == "twice" and path == "/api/chat/slots/chat-1/stop":
            os.kill(os.getpid(), sig)  # a second hangup while the run is stopping
        if path == "/api/chat/slots" and method == "POST":
            return {"key": "chat-1", "agent": "kirocrew"}
        if path.startswith("/api/chat/slots?"):
            self.polls += 1
            if self.polls == 1:
                os.kill(os.getpid(), sig)
            if self.polls == 3:
                os.kill(os.getpid(), signal.SIGINT)  # still polling: end it with Ctrl-C
            return [{"key": "chat-1", "running": True}]
        if path == "/api/chat/slots/chat-1" and method == "GET":
            return {"messages": [{"role": "user", "content": "go"}]}
        return {}


class Clock:
    t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += max(s, 1.0)


clock = Clock()
cfg = SimpleNamespace(agent=SimpleNamespace(crew_mode_agent=""))
res = h.run(h.Options(message="go"), Gateway(), cfg, clock=clock, sleep=clock.sleep, poll_secs=1.0)
after = signal.getsignal(sig)
print(json.dumps({"status": res.status, "calls": calls, "after": int(after)}))
"""


def _child(tmp_path, sig_name, inherited):
    with unblocked_signals():
        proc = subprocess.run(
            [sys.executable, "-c", CHILD, sig_name, inherited],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
    assert proc.returncode == 0, (proc.returncode, proc.stderr[-2000:])
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("sig_name", ["SIGHUP", "SIGTERM"])
@pytest.mark.parametrize("inherited", ["default", "twice"])
def test_hangup_or_term_stops_the_run_like_ctrl_c(tmp_path, sig_name, inherited):
    out = _child(tmp_path, sig_name, inherited)
    assert out["status"] == "interrupted"
    for call in (
        ["POST", "/api/chat/slots/chat-1/stop"],
        ["POST", "/api/spawn/stop-all"],
        ["DELETE", "/api/chat/slots/chat-1"],
    ):
        assert call in out["calls"]
    assert out["after"] == 0  # SIG_DFL is put back once the run ends


def test_hangup_inherited_as_ignored_stays_ignored(tmp_path):
    out = _child(tmp_path, "SIGHUP", "ignored")
    polls = [c for c in out["calls"] if c[0] == "GET" and c[1].startswith("/api/chat/slots?")]
    assert len(polls) >= 3  # the hangup on the first poll did not end the run
    assert out["after"] == 1  # SIG_IGN
