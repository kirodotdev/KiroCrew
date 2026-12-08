"""A session fold a READER advanced first is still published by the eager worker.

``projection.read_projection`` and ``fold_session_warm`` -- the panel's ``/projections``
route, the WS exporter's growth backstop, and every session-scoped ``bus.subscribe(...,
baseline=True)`` (a Bot's live Dashboard page, a ``dashboard_snapshot``) -- continue the
SAME warm session cell the eager worker continues, and mint the revision there. When
such a read lands between an entry's commit and the eager worker's pass, the worker's
pass finds the fold unmoved (``WarmSession.changed`` is empty) and published nothing, so
every LIVE session subscriber -- another open Dashboard page, the OTel export -- never
got the value that entry produced. The slot half has no such gap: ``_advance`` publishes
the cell's current revision whoever minted it.
"""

from __future__ import annotations

import pytest

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import CrewLog, bus, eager, emit
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

GATEWAY = "gateway"
SESSION = "s-read-first"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    """Through the floor's own ``MonkeyPatch``, so a test's ``monkeypatch.undo()`` keeps it."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    eager.stop_for_tests()
    crew_log.forget_slot_folds()
    crew_log.forget_session_folds()
    bus.reset_for_tests()
    emit.reset_caches()
    yield
    eager.stop_for_tests()
    crew_log.forget_slot_folds()
    crew_log.forget_session_folds()
    bus.reset_for_tests()
    emit.reset_caches()


def _turn(handle: CrewLog, turn: int) -> int:
    handle.append("turn/started", {"turn": turn, "actor": "user", "depth": 0}, src=GATEWAY)
    done = handle.append(
        "turn/completed",
        {
            "turn": turn,
            "stop_reason": "end_turn",
            "depth": 0,
            "duration_ms": 900,
            "model": "opus",
            "provider": "kiro",
            "credits": 0.5,
            "tokens": {"input": 100, "output": 20, "cache_read": 5, "cache_write": 1},
        },
        src=GATEWAY,
    )
    return int(done.seq)


def _route_read() -> int:
    """The panel route's read of one fold: ``read_projection``, which mints."""
    return crew_log.read_projection(SESSION, "status").revision


def _second_page_joins() -> int:
    """A second consumer joining with a baseline, as a Dashboard page's feed does."""
    got: list = []
    bus.subscribe(
        bus.FOLD_ADVANCED,
        got.append,
        scope=bus.SCOPE_SESSION,
        key=SESSION,
        fold="status",
        baseline=True,
    )
    assert got, "the joining page got no baseline"
    return got[0].revision


@pytest.mark.parametrize("reader", [_route_read, _second_page_joins], ids=["route", "baseline"])
@pytest.mark.parametrize("turns", [1, 3, 10])
def test_a_live_subscriber_gets_every_turn_a_reader_folded_first(monkeypatch, reader, turns):
    handle = CrewLog.create(lg.KIND_SESSION, SESSION, owner="raymond", agent="kirocrew")
    eager.note_commit(SESSION, "turn/completed", _turn(handle, 1))
    assert eager.drain(timeout=FALLBACK_TIMEOUT_SECS)

    # The live consumer: a page already open on this Bot, holding ``status``.
    live: list = []
    bus.subscribe(
        bus.FOLD_ADVANCED, live.append, scope=bus.SCOPE_SESSION, key=SESSION, fold="status"
    )

    # Hold the worker so each wake waits in the queue, as it does behind a busy batch.
    eager.stop_for_tests()
    monkeypatch.setattr(eager, "_run", lambda: None)
    expected: list[int] = []
    for turn in range(2, 2 + turns):
        eager.note_commit(SESSION, "turn/completed", _turn(handle, turn))
        # A reader lands before the worker's pass.
        expected.append(reader())
        queued = eager._queue
        assert queued is not None
        batch, closers, _taken = eager._coalesce(queued.get_nowait())
        eager._fold_coalesced(batch, closers)

    delivered = [event.revision for event in live]
    assert delivered == expected, (
        f"the live page was handed {len(delivered)} of {turns} status values "
        f"({delivered} against {expected}): a reader that folded the turn first left "
        "the eager worker with nothing 'changed' to publish"
    )
    assert live[-1].value["turns_completed"] == 1 + turns

    # A pass that finds every revision already published sends nothing again.
    eager.note_commit(SESSION, "turn/completed", handle.last_seq)
    queued = eager._queue
    assert queued is not None
    batch, closers, _taken = eager._coalesce(queued.get_nowait())
    eager._fold_coalesced(batch, closers)
    assert [event.revision for event in live] == expected
