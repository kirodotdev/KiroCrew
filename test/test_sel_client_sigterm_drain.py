"""A routed backend's SIGTERM sends what its audit queue holds before the process ends.

``stop_app_backend`` signals a backend with SIGTERM. A Python process on the default
disposition ends without running ``atexit``, so a row still queued was lost with no warning.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")

_CHILD = r"""
import os, signal, sys, threading, time
if sys.argv[2] == "own-handler":
    signal.signal(signal.SIGTERM, lambda *_: os._exit(7))
from kiro_crew.apps import sel_client as sc
client = sc.from_env()
assert client is not None
sent = sys.argv[1]
begun = threading.Event()
flush = client.flush_at_exit
def flush_then_note(*args):
    begun.set()  # the drain has begun: now the send may finish
    return flush(*args)
client.flush_at_exit = flush_then_note
def held_send(body):
    begun.wait(10)  # held until the drain starts, however long the main thread is delayed
    open(sent, "w").write("sent")
client._send = held_send
client.log_api_access(operation="row", outcome="ok")
os.kill(os.getpid(), signal.SIGTERM)
time.sleep(30)
"""


def _run(tmp_path: Path, mode: str) -> tuple[int, bool]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("KIROCREW_")}
    env.update(
        {
            "KIROCREW_HOME": str(tmp_path / "crew"),
            "KIROCREW_SPAWNED": "1",
            "KIROCREW_APP_NAME": "drain-app",
            "KIROCREW_GATEWAY_ORIGIN": "http://127.0.0.1:9",
            "KIROCREW_PROXY_SECRET": "per-app-secret",
            "KIROCREW_SEL_ROUTE": "1",
        }
    )
    sent = tmp_path / "sent"
    done = subprocess.run(
        [sys.executable, "-c", _CHILD, str(sent), mode],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    return done.returncode, sent.exists()


def test_a_sigterm_sends_the_queued_row_and_ends_as_a_signal_death(tmp_path: Path) -> None:
    code, sent = _run(tmp_path, "default")

    assert sent, "the queued row was lost with the process"
    assert code == -signal.SIGTERM


def test_a_handler_the_backend_set_itself_is_never_replaced(tmp_path: Path) -> None:
    code, sent = _run(tmp_path, "own-handler")

    assert code == 7, "the backend's own handler did not run"
    assert not sent
