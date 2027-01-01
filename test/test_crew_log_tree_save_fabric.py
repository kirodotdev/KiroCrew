"""When the session tree's checkpoint is written, with the fabric on: at most once an
interval, and once more at a clean stop."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from test_session_tree_projection_watermark import (  # noqa: F401 -- registers by import
    _isolated_home,
)

from kiro_crew.crew_log import emit, emit_runtime
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log import session_tree_projection_checkpoint as checkpoint
from kiro_crew.crew_log import tree_checkpoint_fabric
from kiro_crew.crew_log.session_tree_projection import SessionTreeProjection
from kiro_crew.testing.wait import default_timeout


def _saved() -> "set[str] | None":
    """The units the checkpoint on disk holds, or ``None`` without one."""
    path = checkpoint._checkpoint_path()
    if not path.exists():
        return None
    return {row["sid"] for row in json.loads(path.read_text(encoding="utf-8"))["records"]}


def _started() -> SessionTreeProjection:
    stp.reset_for_tests()
    tree = stp.projection()
    tree.ensure_seeded()
    return tree


def _tell(sid: str) -> None:
    stp.record_opened(sid, f"slot-{sid}", 1, None, None)


@pytest.fixture
def armed(monkeypatch: pytest.MonkeyPatch) -> "list[tuple[Any, ...]]":
    """The saves handed to the maintenance pool, as main hands them, and not run."""
    jobs: "list[tuple[Any, ...]]" = []
    monkeypatch.setattr(
        "kiro_crew.executors.maintenance_executor",
        lambda: SimpleNamespace(submit=lambda *job: jobs.append(job)),
    )
    return jobs


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The module's clock, moved by the test."""
    now = SimpleNamespace(at=100.0)
    monkeypatch.setattr(tree_checkpoint_fabric, "time", SimpleNamespace(monotonic=lambda: now.at))
    return now


class _Waits:
    """Stands in for a tree's condition: notes how long each save would wait, and lets it go
    when the test does."""

    def __init__(self, tree: SessionTreeProjection) -> None:
        self.lock = tree._lock
        self.seconds: "list[float]" = []
        self.over = threading.Event()
        self.over.set()
        tree._cancelled = self

    def wait_for(self, _predicate: Any, timeout: float) -> bool:
        self.seconds.append(timeout)
        self.lock.release()
        try:
            return not self.over.wait(default_timeout())
        finally:
            self.lock.acquire()

    def notify_all(self) -> None:
        self.over.set()


def test_the_file_is_written_once_an_interval(
    runtime_fabric_on: None,
    armed: "list[tuple[Any, ...]]",
    clock: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    every = tree_checkpoint_fabric.SAVE_EVERY_SECS
    tree = _started()
    assert len(armed) == 1, "what the seed read is saved at once, as main saves it"
    waits = _Waits(tree)
    written: "list[set[str]]" = []

    def write(*_armed: Any) -> None:
        with tree._lock:
            written.append(set(tree._records))
            tree._write_scheduled = False

    monkeypatch.setattr(tree, "_debounced_write", write)
    write()

    clock.at += 2.0
    _tell("s-1")
    tree._pending_write.result(default_timeout())
    assert waits.seconds == [every - 2.0]
    assert written == [set(), {"s-1"}]

    clock.at += every  # two seconds into the second interval
    _tell("s-2")
    tree._pending_write.result(default_timeout())
    assert waits.seconds == [every - 2.0, every - 2.0]
    assert written == [set(), {"s-1"}, {"s-1", "s-2"}]
    assert len(armed) == 1

    clock.at += 3 * every
    _tell("s-3")
    assert len(armed) == 2, "the interval is long past"
    assert waits.seconds == [every - 2.0, every - 2.0]


def test_each_tree_has_its_own_interval(
    runtime_fabric_on: None, armed: "list[tuple[Any, ...]]", clock: SimpleNamespace
) -> None:
    _started()
    _started()
    assert len(armed) == 2


def test_with_the_switch_off_every_save_goes_to_the_pool(
    runtime_fabric_off: None, armed: "list[tuple[Any, ...]]"
) -> None:
    tree = _started()
    for n in range(2):
        with tree._lock:
            tree._write_scheduled = False
        _tell(f"s-{n}")
    assert len(armed) == 3


def _saved_once() -> SessionTreeProjection:
    """A tree whose seed was saved just now, so the next save waits."""
    tree = _started()
    with tree._lock:
        assert tree._write_scheduled
        tree._write_scheduled = False
    return tree


def test_a_waiting_save_writes_what_the_tree_holds_by_then(runtime_fabric_on: None) -> None:
    tree = _saved_once()
    waits = _Waits(tree)
    waits.over.clear()
    _tell("s-1")
    waiting = tree._pending_write
    _tell("s-2")
    assert tree._pending_write is waiting, "the save that waits is its too"
    assert _saved() is None

    waits.over.set()
    waiting.result(default_timeout())

    assert _saved() == {"s-1", "s-2"}
    assert tree._dirty is False and tree._write_scheduled is False


def test_a_waiting_save_ends_with_its_tree_and_writes_nothing(runtime_fabric_on: None) -> None:
    tree = _saved_once()
    tree_checkpoint_fabric._next_save[tree] += 10 * default_timeout()  # not due in this test
    _tell("s-1")
    savers = [t for t in threading.enumerate() if t.name == "session-tree-save"]
    assert [t.daemon for t in savers] == [True], "a process that ends does not wait for it"

    tree.cancel_pending_checkpoint()
    savers[0].join(default_timeout())

    assert not savers[0].is_alive()
    assert tree._pending_write.done()
    assert _saved() is None


def test_a_save_whose_thread_cannot_start_is_armed_again_by_the_next_change(
    runtime_fabric_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _saved_once()

    def refused(_thread: Any) -> None:
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patch:
        patch.setattr(tree_checkpoint_fabric.threading.Thread, "start", refused)
        _tell("s-1")
    assert tree._write_scheduled is False and tree._dirty is True
    _tell("s-2")
    assert tree._write_scheduled is True


# --------------------------------------------------------------------------- #
# A clean stop
# --------------------------------------------------------------------------- #


def test_a_clean_stop_writes_what_is_unsaved_once(
    fabric_off_and_on: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    writes: "list[int]" = []
    real = checkpoint._save_checkpoint
    monkeypatch.setattr(
        checkpoint,
        "_save_checkpoint",
        lambda payload, target: writes.append(len(payload["records"])) or real(payload, target),
    )
    tree = _started()
    _tell("s-1")
    _tell("s-2")
    tree._marks["s-1"] = (1, 1, 300, 3, 0, 0, 11, 400, 12, 13)

    assert emit.drain_for_shutdown(default_timeout())
    assert emit.drain_for_shutdown(default_timeout())

    assert writes == ([2] if fabric_off_and_on else [])
    assert _saved() == ({"s-1", "s-2"} if fabric_off_and_on else None)
    assert tree._dirty is not fabric_off_and_on


@pytest.mark.parametrize("state", ["not loaded", "another store", "given up"])
def test_a_stop_writes_no_tree_that_does_not_stand_for_the_store(
    state: str, runtime_fabric_on: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    _started()
    _tell("s-1")
    if state == "not loaded":
        monkeypatch.setattr(stp, "_projection", None)
    elif state == "another store":
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "elsewhere"))
    else:
        monkeypatch.setattr(SessionTreeProjection, "seed_given_up", property(lambda _tree: True))

    assert emit.drain_for_shutdown(default_timeout())

    assert _saved() is None


def test_a_stop_that_ran_out_of_time_does_not_start_another_write(
    runtime_fabric_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A disk that hangs delays an exit by the drain's own limit, and by nothing more."""
    _started()
    _tell("s-1")
    with monkeypatch.context() as patch:
        patch.setattr(emit_runtime, "_writer_instance", object())
        patch.setattr(emit_runtime, "_drain_writer_and_relay", lambda *_drain: False)
        assert not emit.drain_for_shutdown(default_timeout())
    assert _saved() is None


def test_a_stop_whose_save_fails_stops_all_the_same(
    runtime_fabric_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_tree: Any) -> bool:
        raise MemoryError("no room for the payload")

    _started()
    _tell("s-1")
    monkeypatch.setattr(SessionTreeProjection, "flush_checkpoint", broken)
    assert emit.drain_for_shutdown(default_timeout())
