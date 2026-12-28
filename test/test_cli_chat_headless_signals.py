"""A closed terminal (SIGHUP) or a SIGTERM stops a headless run as Ctrl-C does.

One child process runs ``cli_chat_headless.run()`` once per case, against an
in-memory gateway that signals the child on its first poll, so a regression kills
the child instead of the test worker.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals"),
    # Every test reads the one module-scoped child, so they share one worker.
    pytest.mark.xdist_group("cli_chat_headless_signals"),
]

# (signal, how the run starts): "default" is a plain terminal; "twice" signals once
# more while the run is stopping; "ignored" is a run started under nohup.
CASES = [
    ("SIGHUP", "default"),
    ("SIGTERM", "default"),
    ("SIGHUP", "twice"),
    ("SIGTERM", "twice"),
    ("SIGHUP", "ignored"),
]

CHILD = r"""
import json, os, signal, sys
from pathlib import Path
from types import SimpleNamespace

from kiro_crew import cli_chat_headless as h

h.ledger_items = lambda client, slot: []
h.usage_credits = lambda slots, since: 0.0
h.transcript_path = lambda slot: Path("t.jsonl")
# A worker can inherit a blocked or ignored signal: start every case from a plain terminal's.
stop_signals = [signal.SIGHUP, signal.SIGTERM, signal.SIGINT]
signal.pthread_sigmask(signal.SIG_UNBLOCK, stop_signals)


class Gateway:
    def __init__(self, sig, mode):
        self.sig, self.mode, self.polls, self.calls = sig, mode, 0, []

    def sign_in(self):
        pass

    def call(self, method, path, body=None, timeout=None):
        self.calls.append([method, path])
        if self.mode == "twice" and path == "/api/chat/slots/chat-1/stop":
            os.kill(os.getpid(), self.sig)  # a second signal while the run is stopping
        if path == "/api/chat/slots" and method == "POST":
            return {"key": "chat-1", "agent": "kirocrew"}
        if path.startswith("/api/chat/slots?"):
            self.polls += 1
            if self.polls == 1:
                os.kill(os.getpid(), self.sig)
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


cfg = SimpleNamespace(agent=SimpleNamespace(crew_mode_agent=""))
results = []
for name, mode in json.loads(sys.argv[1]):
    sig = getattr(signal, name)
    for other in stop_signals:
        signal.signal(other, signal.default_int_handler if other == signal.SIGINT else signal.SIG_DFL)
    if mode == "ignored":
        signal.signal(sig, signal.SIG_IGN)
    gw, clock = Gateway(sig, mode), Clock()
    res = h.run(h.Options(message="go"), gw, cfg, clock=clock, sleep=clock.sleep, poll_secs=1.0)
    results.append({"status": res.status, "calls": gw.calls, "after": int(signal.getsignal(sig))})
print(json.dumps(results))
"""


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory):
    proc = subprocess.run(
        [sys.executable, "-c", CHILD, json.dumps(CASES)],
        cwd=tmp_path_factory.mktemp("headless-signals"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return proc


def _outcome(proc, case):
    # Asserted in each test, so a child killed by a signal fails the test itself.
    assert proc.returncode == 0, (proc.returncode, proc.stderr[-2000:])
    return dict(zip(CASES, json.loads(proc.stdout.strip().splitlines()[-1])))[case]


@pytest.mark.parametrize("case", [c for c in CASES if c[1] != "ignored"], ids="-".join)
def test_hangup_or_term_stops_the_run_like_ctrl_c(outcomes, case):
    out = _outcome(outcomes, case)
    assert out["status"] == "interrupted"
    for call in (
        ["POST", "/api/chat/slots/chat-1/stop"],
        ["POST", "/api/spawn/stop-all"],
        ["DELETE", "/api/chat/slots/chat-1"],
    ):
        assert call in out["calls"]
    assert out["after"] == 0  # SIG_DFL is put back once the run ends


def test_hangup_inherited_as_ignored_stays_ignored(outcomes):
    out = _outcome(outcomes, ("SIGHUP", "ignored"))
    polls = [c for c in out["calls"] if c[0] == "GET" and c[1].startswith("/api/chat/slots?")]
    assert len(polls) >= 3  # the hangup on the first poll did not end the run
    assert out["after"] == 1  # SIG_IGN
