"""A drift or stale refusal shows the window as it is now, so the next call can act.

An element action refused because the element at its index changed (drift), or because
the snapshot this session held for the window expired (stale), still acts on nothing.
Its reply then carries the window read again: the ``Error:`` line, a blank line,
``Current state:`` and the tree, rendered and cached as a ``computer_get_state`` read
would be, so the model's next call can use an index from that tree instead of reading
the window first. What these tests pin:

* drift and stale replies carry the tree, nothing acted, and the next call acts on an
  index from that tree with no read in between;
* the read reproduces the refused snapshot's walk budget, without pixels;
* a session that held no snapshot, and an index past the snapshot, are refused as
  before, with no tree;
* a read that fails leaves the plain refusal, which says to read the window again;
* the read is audited once, before it, as an allowed call naming the window it reads;
* the tree passes the same redaction as any tree, and the refusal's sentence keeps its
  own egress pass;
* the shared index's own thread empties an idle session's expired entries down to their
  age and walk budget, so the stale refusal above still reads the window again, drops
  them once long expired, and stops when the index is empty or reset.

The fake backend makes the service's drift walk; the native drivers' lookups reach the
same exit (``test_computer_use_macos_lookup_drift.py``,
``test_computer_use_windows_lookup_drift.py``).
"""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable

from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import render
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use import what_changed
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    MAX_TEXT_LIMIT,
    SNAPSHOT_TTL_SECS,
    TOOL_CLICK,
    TOOL_GET_STATE,
    DriverResult,
    Snapshot,
)
from kiro_crew.testing.fake_computer_use import (
    FAKE_FILES_APP,
    FakeComputerUseBackend,
    FakeNode,
)
from kiro_crew.testing.synthetic_credentials import github_classic

_SESSION = "dashboard:main"
_OTHER = "dashboard:other"
_HEADER = "\n\nCurrent state:\n"


def _window(*titles: str) -> FakeNode:
    return FakeNode(
        role="AXWindow",
        title="Documents",
        children=tuple(FakeNode(role="AXButton", title=t, actions=("AXPress",)) for t in titles),
    )


@pytest.fixture(name="files")
def files_fixture(keystone: Path, fake_backend: FakeComputerUseBackend) -> FakeComputerUseBackend:
    _enable(keystone)
    fake_backend.stage_tree(FAKE_FILES_APP.key, _window("Save", "Close"))
    return fake_backend


def _cached(session_key: str = _SESSION) -> "Snapshot | None":
    return cu_index.get_shared_index().get(FAKE_FILES_APP.window_key, session_key=session_key)


def _index_of(title: str, session_key: str = _SESSION) -> int:
    snap = _cached(session_key)
    assert snap is not None, "no snapshot is cached"
    return next(rec.index for rec in snap.elements if rec.title == title)


def _read(**args: object) -> str:
    args.setdefault("screenshot", False)
    out = _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, **args)
    assert not out.startswith(ERROR_PREFIX), out
    return out


def _clicks(fake: FakeComputerUseBackend) -> list[dict[str, object]]:
    return [kwargs for name, kwargs in fake.calls if name == "click"]


def _expire(session_key: str = _SESSION) -> None:
    """Age this session's snapshot past the TTL, as the clock would."""
    idx = cu_index.get_shared_index()
    snap = idx.held(FAKE_FILES_APP.window_key, session_key=session_key)
    assert snap is not None
    idx.put(
        replace(snap, captured_at=snap.captured_at - SNAPSHOT_TTL_SECS - 30),
        session_key=session_key,
    )


def _snapshots(fake: FakeComputerUseBackend) -> list[dict[str, object]]:
    return [kwargs for name, kwargs in fake.calls if name == "snapshot"]


class TestADriftShowsTheWindowNow:
    def test_the_refusal_carries_the_tree_and_nothing_acted(
        self, files: FakeComputerUseBackend
    ) -> None:
        _read()
        index = _index_of("Save")
        files.restage_title(FAKE_FILES_APP.key, index, "Delete")
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        line, _, tree = out.partition(_HEADER)
        assert line == (
            f"{ERROR_PREFIX}element_index {index} changed since the last computer_get_state "
            f'(was AXButton "Save", now AXButton "Delete"). {cu_tools.REFUSAL_READ_AGAIN}'
        )
        assert '"Delete"' in tree and '"Close"' in tree
        assert _clicks(files) == []

    def test_the_next_call_acts_on_an_index_from_that_tree(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Nothing changes here, so the refresh would be made again for a moment.
        monkeypatch.setattr(what_changed, "WAIT_SECS", 0.0)
        _read()
        index = _index_of("Save")
        files.restage_title(FAKE_FILES_APP.key, index, "Delete")
        _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        reads = len(_snapshots(files))
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=_index_of("Close"))
        assert not out.startswith(ERROR_PREFIX), out
        assert len(_clicks(files)) == 1
        # The drift walk and the refresh of the click: no read in between.
        assert len(_snapshots(files)) == reads + 2

    def test_the_read_reproduces_the_refused_walk_budget_without_pixels(
        self, files: FakeComputerUseBackend
    ) -> None:
        _read(max_tree_nodes=777, screenshot=True)
        index = _index_of("Save")
        files.restage_title(FAKE_FILES_APP.key, index, "Delete")
        before = len(_snapshots(files))
        _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        # The walk that found the drift, then the refusal's own read.
        walks = _snapshots(files)[before:]
        assert len(walks) == 2
        assert (walks[-1]["max_nodes"], walks[-1]["want_image"]) == (777, False)

    def test_a_long_title_stays_one_short_line_ahead_of_the_whole_tree(
        self, files: FakeComputerUseBackend
    ) -> None:
        """The two descriptions are clipped, so the refusal fits the room left for it."""
        _read(text_limit=MAX_TEXT_LIMIT)
        index = _index_of("Save")
        files.restage_title(FAKE_FILES_APP.key, index, "line\n" * 20_000)
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        line, _, tree = out.partition(_HEADER)
        assert "\n" not in line
        assert len(line) < render.RESPONSE_RESERVE
        assert render.reply_length(out) <= render.REPLY_LIMIT
        assert '"Close"' in tree
        assert _clicks(files) == []


class TestAStaleSnapshotShowsTheWindowNow:
    def test_the_refusal_carries_the_tree_and_nothing_acted(
        self, files: FakeComputerUseBackend
    ) -> None:
        _read()
        index = _index_of("Save")
        _expire()
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        line, _, tree = out.partition(_HEADER)
        assert line.startswith(f"{ERROR_PREFIX}state for '{FAKE_FILES_APP.bundle_id}' is ")
        assert line.endswith(f"s old. {cu_tools.REFUSAL_READ_AGAIN}")
        assert '"Save"' in tree
        assert _clicks(files) == []
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=_index_of("Save"))
        assert not out.startswith(ERROR_PREFIX), out
        assert len(_clicks(files)) == 1

    def test_the_read_reproduces_the_expired_walk_budget(
        self, files: FakeComputerUseBackend
    ) -> None:
        _read(max_tree_nodes=555, max_tree_depth=9, screenshot=True)
        index = _index_of("Save")
        _expire()
        before = len(_snapshots(files))
        _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        [walk] = _snapshots(files)[before:]
        assert (walk["max_nodes"], walk["max_depth"], walk["want_image"]) == (555, 9, False)

    def test_a_read_that_fails_leaves_the_plain_refusal(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _read()
        index = _index_of("Save")
        _expire()
        busy = DriverResult(ok=False, text="the window is busy")
        monkeypatch.setattr(files, "snapshot", lambda app, req: busy)
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        assert out.startswith(f"{ERROR_PREFIX}state for ")
        assert out.endswith("s old. Call computer_get_state again.")
        assert _HEADER not in out
        assert _clicks(files) == []


class TestEveryOtherRefusalIsUnchanged:
    def test_a_session_that_held_no_snapshot_gets_no_tree(
        self, files: FakeComputerUseBackend
    ) -> None:
        _read()
        index = _index_of("Save")
        out = cu_tools.dispatch_tool(
            TOOL_CLICK, {"app": FAKE_FILES_APP.name, "element_index": index}, session_key=_OTHER
        )
        assert out == (
            f"{ERROR_PREFIX}no state for '{FAKE_FILES_APP.bundle_id}'. "
            "Call computer_get_state first."
        )
        assert _cached(_OTHER) is None

    def test_an_index_past_the_snapshot_gets_no_tree(self, files: FakeComputerUseBackend) -> None:
        _read()
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=999)
        assert out.startswith(f"{ERROR_PREFIX}element_index 999 is not in the last state")
        assert _HEADER not in out


class TestTheTreeIsShapedAsAnyTree:
    def test_a_credential_in_the_window_is_redacted_in_the_tree_and_the_line(
        self, files: FakeComputerUseBackend
    ) -> None:
        key = github_classic()
        _read()
        index = _index_of("Save")
        files.restage_title(FAKE_FILES_APP.key, index, f"token {key}")
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        assert _HEADER in out
        assert key not in out


def _audit_trail(
    monkeypatch: pytest.MonkeyPatch, fake: FakeComputerUseBackend
) -> list[dict[str, object]]:
    """Every SEL row the dispatcher writes, with a ``snapshot`` entry at each walk."""
    trail: list[dict[str, object]] = []

    class _Sel:
        def log_tool_invocation(self, **kwargs: object) -> None:
            trail.append(kwargs)

    walk = fake.snapshot

    def recorded(app: object, req: object) -> object:
        trail.append({"snapshot": True})
        return walk(app, req)  # type: ignore[arg-type]

    monkeypatch.setattr(cu_tools, "sel", lambda: _Sel())
    monkeypatch.setattr(fake, "snapshot", recorded)
    return trail


def _named_allows(trail: list[dict[str, object]]) -> list[int]:
    """Where in *trail* a click is audited as allowed, naming the window."""
    return [
        at
        for at, row in enumerate(trail)
        if row.get("tool_name") == TOOL_CLICK
        and row.get("outcome") == "allowed"
        and row.get("resources") == FAKE_FILES_APP.label
    ]


class TestTheReadIsAuditedWithTheWindowItReads:
    """As any read is: an allowed row naming the window, once, before the walk."""

    def test_a_stale_refusal(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _read()
        index = _index_of("Save")
        _expire()
        trail = _audit_trail(monkeypatch, files)
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        assert _HEADER in out
        walks = [at for at, row in enumerate(trail) if "snapshot" in row]
        [allowed] = _named_allows(trail)
        assert walks and allowed < walks[0], trail

    def test_a_drift_refusal(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _read()
        index = _index_of("Save")
        files.restage_title(FAKE_FILES_APP.key, index, "Delete")
        trail = _audit_trail(monkeypatch, files)
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        assert _HEADER in out
        walks = [at for at, row in enumerate(trail) if "snapshot" in row]
        [allowed] = _named_allows(trail)
        assert len(walks) == 2 and allowed < walks[0], trail


#: A capture so old that any sweep drops it, whatever the host's monotonic clock reads.
_LONG_AGO = -1e9
#: The bound on a sweep thread's exit once it has nothing left to do.
_THREAD_EXIT_SECS = 10.0


def _sweeper(idx: cu_index.SnapshotIndex) -> "threading.Thread | None":
    return idx._sweeper


def _record_starts(monkeypatch: pytest.MonkeyPatch, idx: cu_index.SnapshotIndex) -> list:
    """Each sweep thread *idx* starts, read under the lock it is started under.

    A sweep thread that finds nothing left clears ``_sweeper`` as it ends, so reading
    the attribute after ``put`` returns races the thread; the start itself does not.
    """
    started: list[threading.Thread] = []
    start = cu_index.SnapshotIndex._start_sweeper_locked

    def recording(self: cu_index.SnapshotIndex) -> None:
        start(self)
        if self is idx and self._sweeper is not None and self._sweeper not in started:
            started.append(self._sweeper)

    monkeypatch.setattr(cu_index.SnapshotIndex, "_start_sweeper_locked", recording)
    return started


def _sweep_past(extra: float, session_key: str = _SESSION) -> None:
    """Sweep the shared index as if *extra* seconds had passed past this session's TTL."""
    idx = cu_index.get_shared_index()
    snap = idx.held(FAKE_FILES_APP.window_key, session_key=session_key)
    assert snap is not None
    idx.sweep(now=snap.captured_at + SNAPSHOT_TTL_SECS + extra)


class TestAnIdleSessionsSnapshotsAreSwept:
    def test_an_expired_entry_keeps_its_age_and_budget_and_nothing_else(
        self, files: FakeComputerUseBackend
    ) -> None:
        _read(max_tree_nodes=555, screenshot=True)
        before = cu_index.get_shared_index().held(FAKE_FILES_APP.window_key, session_key=_SESSION)
        assert before is not None and before.elements and before.image_jpeg
        _sweep_past(30)
        after = cu_index.get_shared_index().held(FAKE_FILES_APP.window_key, session_key=_SESSION)
        assert after is not None
        assert (after.elements, after.image_jpeg, after.selected_text) == ((), b"", "")
        assert (after.captured_at, after.walk_budget) == (before.captured_at, before.walk_budget)

    def test_the_stale_refusal_still_reads_the_window_again_after_a_sweep(
        self, files: FakeComputerUseBackend
    ) -> None:
        _read(max_tree_nodes=555, max_tree_depth=9, screenshot=True)
        index = _index_of("Save")
        _expire()
        _sweep_past(30)
        before = len(_snapshots(files))
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        line, _, tree = out.partition(_HEADER)
        assert line.startswith(f"{ERROR_PREFIX}state for '{FAKE_FILES_APP.bundle_id}' is ")
        assert line.endswith(f"s old. {cu_tools.REFUSAL_READ_AGAIN}")
        assert '"Save"' in tree
        [walk] = _snapshots(files)[before:]
        assert (walk["max_nodes"], walk["max_depth"], walk["want_image"]) == (555, 9, False)
        assert _clicks(files) == []

    def test_a_long_expired_entry_is_dropped(self, files: FakeComputerUseBackend) -> None:
        _read()
        index = _index_of("Save")
        _sweep_past(cu_index.EXPIRED_KEEP_SECS + 1)
        assert _cached() is None
        assert cu_index.get_shared_index().keys == ()
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        assert out == (
            f"{ERROR_PREFIX}no state for '{FAKE_FILES_APP.bundle_id}'. "
            "Call computer_get_state first."
        )

    def test_a_live_entry_is_untouched_whichever_session_holds_it(
        self, files: FakeComputerUseBackend
    ) -> None:
        _read()
        out = cu_tools.dispatch_tool(
            TOOL_GET_STATE, {"app": FAKE_FILES_APP.name, "screenshot": False}, session_key=_OTHER
        )
        assert not out.startswith(ERROR_PREFIX), out
        live = _cached(_OTHER)
        assert live is not None
        _expire()
        cu_index.get_shared_index().sweep()
        assert _cached(_OTHER) is live
        swept = cu_index.get_shared_index().held(FAKE_FILES_APP.window_key, session_key=_SESSION)
        assert swept is not None and swept.elements == ()


class TestTheSweepRunsOnItsOwnThread:
    def test_it_empties_the_index_and_ends(self, monkeypatch: pytest.MonkeyPatch) -> None:
        idx = cu_index.SnapshotIndex(sweep_secs=0.01)
        started = _record_starts(monkeypatch, idx)
        idx.put(Snapshot(app=FAKE_FILES_APP, captured_at=_LONG_AGO), session_key=_SESSION)
        [thread] = started
        assert (thread.name, thread.daemon) == (cu_index.SWEEP_THREAD_NAME, True)
        thread.join(_THREAD_EXIT_SECS)
        assert not thread.is_alive()
        assert len(idx) == 0
        assert _sweeper(idx) is None
        # The next entry starts the sweep again.
        idx.put(Snapshot(app=FAKE_FILES_APP, captured_at=_LONG_AGO), session_key=_SESSION)
        [_, again] = started
        assert again is not thread
        again.join(_THREAD_EXIT_SECS)
        assert not again.is_alive()
        idx.close()

    def test_a_plain_index_starts_no_thread(self) -> None:
        idx = cu_index.SnapshotIndex()
        idx.put(Snapshot(app=FAKE_FILES_APP, captured_at=_LONG_AGO), session_key=_SESSION)
        assert _sweeper(idx) is None

    def test_the_shared_index_sweeps_and_a_reset_stops_it(
        self, files: FakeComputerUseBackend
    ) -> None:
        _read()
        thread = _sweeper(cu_index.get_shared_index())
        assert thread is not None and thread.is_alive()
        cu_index.reset_shared_index()
        thread.join(_THREAD_EXIT_SECS)
        assert not thread.is_alive()

    def test_a_closed_index_starts_no_thread(self) -> None:
        idx = cu_index.SnapshotIndex(sweep_secs=0.01)
        idx.close()
        idx.put(Snapshot(app=FAKE_FILES_APP, captured_at=_LONG_AGO), session_key=_SESSION)
        assert _sweeper(idx) is None
