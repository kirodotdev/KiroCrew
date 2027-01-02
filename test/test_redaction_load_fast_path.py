"""Once the detectors have loaded, a plan never waits on the load lock.

The lock serializes the FIRST load only. A plan that queued on it every call
held an event loop behind whichever thread owned the lock: ``threading.Lock`` is
not fair, so on a process with many busy threads the loop thread could wait
there for many seconds.
"""

from __future__ import annotations

import asyncio
import importlib
import threading

from kiro_crew import security
from kiro_crew.security import redaction
from kiro_crew.security.redaction_structured import compat
from kiro_crew.testing.wait import wait_until

PLAIN = "plain text ok"


def test_an_event_loop_redacts_while_another_thread_holds_the_load_lock():
    assert security.redact_credentials(PLAIN) == (PLAIN, [])  # the load is done
    redacted = threading.Event()

    async def redact_on_the_loop() -> None:
        security.redact_credentials(PLAIN)
        redacted.set()

    loop_thread = threading.Thread(target=lambda: asyncio.run(redact_on_the_loop()), daemon=True)
    with compat._LOAD_LOCK:  # another thread owns the lock for as long as it likes
        loop_thread.start()
        wait_until(redacted.is_set, describe=lambda: "the loop's plan is parked on the load lock")
    loop_thread.join()


def test_only_a_successful_load_takes_the_fast_path(monkeypatch):
    monkeypatch.setattr(compat, "_LOADED", False)
    monkeypatch.setattr(compat, "_LOAD_FAILED", False)
    monkeypatch.setattr(compat, "_count_fail_closed", lambda: None)
    real = importlib.import_module

    def out_of_memory(*_a, **_k):
        raise MemoryError

    monkeypatch.setattr(importlib, "import_module", out_of_memory)
    assert security.redact_credentials(PLAIN)[0] == redaction.REDACTION_UNAVAILABLE_TAG
    assert compat._LOADED is False
    monkeypatch.setattr(importlib, "import_module", real)
    assert security.redact_credentials(PLAIN) == (PLAIN, [])
    assert compat._LOADED is True
