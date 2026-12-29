"""Per-test reset of the file diff engine's table of running diffs.

``kiro_crew.dashboard.file_diff.engine._jobs`` joins a request to a job already
running for the same file, base, view and identity, so a job one test left in the
table would answer another test's request. The snapshot store's one worker thread
(``blob_store``) is process-wide, with a byte count of what it has queued: a capture
a test leaves queued would count against the next test's queue limit, so each test
waits for the worker to go idle on its way out.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_ENGINE = "kiro_crew.dashboard.file_diff.engine"
_BLOB_STORE = "kiro_crew.dashboard.file_diff.blob_store"


@per_test_guard
def _isolate_file_diff_jobs(_floor_monkeypatch):
    """Give each test its own table of running file diffs, and leave no queued capture.

    A diff's allowance is at least the suite's fallback bound, so a test that does
    not test the deadline never sees a ``timeout`` refusal from the host's speed; an
    allowance the shipped rule already sizes past that bound is left as it is. A test
    of the deadline sets the allowance it needs, or forces a passed deadline.

    Read from ``sys.modules`` so a test that never imports the engine pays nothing.
    """
    engine = sys.modules.get(_ENGINE)
    if engine is not None:
        shipped = engine.deadline_secs

        def at_least_the_fallback(
            size_bytes: int, redacted: bool = False, raw_bytes: bool = False
        ) -> float:
            return max(shipped(size_bytes, redacted, raw_bytes=raw_bytes), FALLBACK_TIMEOUT_SECS)

        _floor_monkeypatch.setattr(
            engine, "deadline_secs", at_least_the_fallback
        )  # flake-ok: the shipped allowance, never below FALLBACK_TIMEOUT_SECS
        _floor_monkeypatch.setattr(engine, "_jobs", {})
        _floor_monkeypatch.setattr(engine, "_slots", {})
        _floor_monkeypatch.setattr(engine, "_withheld", {})
        _floor_monkeypatch.setattr(engine, "_waiting", [])
        _floor_monkeypatch.setattr(engine, "_drains", 0)
    yield
    store = sys.modules.get(_BLOB_STORE)
    if store is not None:
        # Bounded: a worker stuck in a test's own patch must not hang the suite.
        store._drain(FALLBACK_TIMEOUT_SECS)
