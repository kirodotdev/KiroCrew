"""The index worker must not rewrite an index nothing has changed since its last rewrite.

``run_index_worker`` calls ``SessionSearchIndex.optimize`` every
``optimize_every_passes`` passes, and ``optimize`` runs an FTS ``optimize``, a
``VACUUM`` and a WAL truncate: a rewrite of the whole database file. Its job is to
merge the segments and reclaim the pages that deletes and re-indexes left. An
index no connection has written since the last complete optimize has neither, yet
an idle gateway rewrote it once an hour (60 idle passes of 60 s).

Counts ``optimize`` calls across passes of the real worker loop, run in this
process. The passes are driven by the loop's own wait hook, never by a clock.
Every write still brings the rewrite back (the worker's own sync or drop, or
another connection's commit), so a delete's fragments keep their bounded lifetime.
"""

from __future__ import annotations

import json
import math
import os
import signal
from collections.abc import Callable
from pathlib import Path

import pytest

from kiro_crew import history_index_worker, history_listing_memo
from kiro_crew._sqlite_compat import fts5_available
from kiro_crew.history import ConversationLog
from kiro_crew.history_index import INDEX_FILENAME, SessionSearchIndex

pytestmark = pytest.mark.skipif(not fts5_available(), reason="SQLite built without FTS5")

#: A fixed mtime far older than the backfill quiet window, so no pass defers a file.
_SETTLED_MTIME = 1_700_000_000


@pytest.fixture
def _restore_signal_handlers():
    """``run_index_worker`` installs SIGTERM/SIGINT handlers; put them back."""
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    yield
    for sig, handler in previous.items():
        signal.signal(sig, handler)


def _write(base: Path, key: str) -> None:
    path = base / f"{key}.jsonl"
    path.write_text(
        json.dumps({"_type": "metadata", "title": key})
        + "\n"
        + json.dumps({"role": "user", "content": f"notes about {key} deployments"})
        + "\n",
        encoding="utf-8",
    )
    os.utime(path, (_SETTLED_MTIME, _SETTLED_MTIME))


def _indexed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Three transcripts, indexed before the worker starts, as a gateway restart finds them."""
    # Every pass re-reads the folder, as the worker's does once a gateway append
    # moves it; the memo would otherwise answer a pass from the one before.
    monkeypatch.setattr(history_listing_memo, "TTL_SECS", 0.0)
    base = tmp_path / "sessions"
    base.mkdir()
    for key in ("alpha", "beta", "gamma"):
        _write(base, key)
    projection = ConversationLog(base_dir=base)._catalog_projection
    report = projection.backfill_index(budget_secs=math.inf)  # flake-ok: no budget, not a wait
    assert report["indexed"] == 3
    projection.search_index.close()
    return base


def _another_connection_rewrites_alpha(base: Path) -> None:
    """Replace alpha's row at the same stat from a second connection, as the gateway's
    write would: the worker's own pass has nothing to do after it."""
    other = SessionSearchIndex(base / ".index" / INDEX_FILENAME)
    try:
        st = (base / "alpha.jsonl").stat()
        other.sync(
            "alpha",
            mtime_ns=st.st_mtime_ns,
            size=st.st_size,
            dev=st.st_dev,
            ino=st.st_ino,
            texts=["notes about alpha deployments"],
        )
    finally:
        other.close()


def _optimize_passes(
    base: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    passes: int,
    before_pass: Callable[[int], None] = lambda _n: None,
    optimize: Callable[[SessionSearchIndex], bool] | None = None,
) -> list[int]:
    """Run *passes* passes of the real worker loop; the passes that called ``optimize``.

    Every pass is an optimize pass, so the count is per pass, not per hour.
    *before_pass* runs in the wait before pass ``n``; *optimize* stands in for the
    real one.
    """
    called_on: list[int] = []
    current = [0]
    real_optimize = SessionSearchIndex.optimize

    def counted_optimize(self: SessionSearchIndex) -> bool:
        called_on.append(current[0])
        return (optimize or real_optimize)(self)

    def wait(_stopping, _pause) -> bool:
        current[0] += 1
        if current[0] >= passes:
            return False
        before_pass(current[0])
        return True

    monkeypatch.setattr(SessionSearchIndex, "optimize", counted_optimize)
    monkeypatch.setattr(history_index_worker, "_wait_or_retire", wait)
    history_index_worker.run_index_worker(str(base), optimize_every_passes=1)
    assert current[0] == passes
    return called_on


def test_idle_passes_rewrite_the_index_only_after_another_connections_write(
    tmp_path, monkeypatch, _restore_signal_handlers
):
    base = _indexed(tmp_path, monkeypatch)

    def gateway_rewrites_alpha(n: int) -> None:
        if n == 4:
            _another_connection_rewrites_alpha(base)

    called_on = _optimize_passes(base, monkeypatch, passes=6, before_pass=gateway_rewrites_alpha)

    # Pass 0 has no record of an earlier rewrite, so it rewrites; passes 1-3 find
    # the index as pass 0 left it; pass 4 follows the other connection's write.
    assert called_on == [0, 4], (
        f"optimize ran on passes {called_on}: "
        f"{len(called_on)} whole-file rewrites over 6 passes with 1 change"
    )


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda base: _write(base, "delta"), id="the-pass-indexes-a-new-session"),
        pytest.param(
            lambda base: (base / "beta.jsonl").unlink(), id="the-pass-drops-a-departed-one"
        ),
    ],
)
def test_the_workers_own_write_brings_the_optimize_back(
    tmp_path, monkeypatch, _restore_signal_handlers, change
):
    base = _indexed(tmp_path, monkeypatch)

    def before_pass(n: int) -> None:
        if n == 2:
            change(base)

    called_on = _optimize_passes(base, monkeypatch, passes=4, before_pass=before_pass)

    assert called_on == [0, 2]


def _fails_once(outcome: str) -> Callable[[SessionSearchIndex], bool]:
    real_optimize = SessionSearchIndex.optimize
    calls = [0]

    def optimize(self: SessionSearchIndex) -> bool:
        calls[0] += 1
        if calls[0] == 1:
            if outcome == "raises":
                raise RuntimeError("simulated optimize failure")
            return False
        return real_optimize(self)

    return optimize


@pytest.mark.parametrize("outcome", ["returns-false", "raises"])
def test_a_failed_optimize_runs_again_at_the_next_interval(
    tmp_path, monkeypatch, _restore_signal_handlers, outcome
):
    base = _indexed(tmp_path, monkeypatch)

    called_on = _optimize_passes(base, monkeypatch, passes=4, optimize=_fails_once(outcome))

    # Pass 0's optimize did not complete, so it left no marker: pass 1 runs it again.
    assert called_on == [0, 1]


def test_a_write_while_the_optimize_runs_brings_it_back(
    tmp_path, monkeypatch, _restore_signal_handlers
):
    base = _indexed(tmp_path, monkeypatch)
    real_optimize = SessionSearchIndex.optimize
    calls = [0]

    def optimize_then_gateway_writes(self: SessionSearchIndex) -> bool:
        """The gateway's write lands as the first optimize ends, before the worker
        reads the marker it will compare at the next interval."""
        calls[0] += 1
        done = real_optimize(self)
        if calls[0] == 1:
            _another_connection_rewrites_alpha(base)
        return done

    called_on = _optimize_passes(base, monkeypatch, passes=3, optimize=optimize_then_gateway_writes)

    assert called_on == [0, 1]


def test_an_unreadable_change_marker_counts_as_changed(
    tmp_path, monkeypatch, _restore_signal_handlers
):
    base = _indexed(tmp_path, monkeypatch)
    monkeypatch.setattr(SessionSearchIndex, "_change_marker", lambda self: None)

    assert _optimize_passes(base, monkeypatch, passes=3) == [0, 1, 2]


def test_optimize_reports_whether_it_completed(tmp_path):
    index = SessionSearchIndex(tmp_path / ".index" / INDEX_FILENAME)
    try:
        index.sync("alpha", mtime_ns=1, size=1, dev=1, ino=1, texts=["notes about alpha"])
        assert index.optimize() is True
        marker = index.optimize_if_written(None)
        assert marker is not None
        assert index.optimize_if_written(marker) == marker
        index.available = False
        assert index.optimize() is False
        assert index.optimize_if_written(marker) is None
    finally:
        index.close()
