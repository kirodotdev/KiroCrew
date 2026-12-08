"""A tab that did not come back leaves its crew log deletable.

``emit.on_open_tab_unrestored`` writes ``session/unrestored`` into the newest crew log of
a tab the dashboard restore could not rebuild. No session serves that unit: the tab is
not open and its conversation was not resumed. The write must therefore not leave the
emitter holding the unit's write lease, because the only things that release a cached
handle are a ``session/closed`` landing and the bounded cache's eviction, and neither
comes for a tab that is not open. A held lease makes the permanent History delete's
``remove_unit(sole=True)`` answer ``owned``, and the unit, whose newest lifecycle entry
is not a terminal close, is then never collected by retention either.

Counts removal outcomes and units on disk, never time.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from crew_log_drain import assert_drained, settle
from remove_slot_for_history_key_helpers import (
    _guard_work_ledger_cleanup,
    _make_slot,
    _make_state,
    _remove_slot_for_history_key,
)

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import eager, emit, emit_state
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log.store import REMOVE_OWNED, REMOVE_REMOVED, remove_unit
from kiro_crew.session_ledger import _store_name
from kiro_crew.testing.wait import default_timeout, wait_until

SLOT = "dashboard_chat-1-100"
SID = "acp-unrestored"


@pytest.fixture
def live_emitter(monkeypatch):
    """The live emitter; teardown releases its leases and settles the session tree."""
    monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    emit.reset_caches()
    try:
        yield
    finally:
        assert_drained()
        _drop_cached_handles()
        settle()
        tree = stp.projection()
        stp.reset_for_tests()
        wait_until(
            lambda: not tree._write_scheduled,
            describe=lambda: "the session tree's debounced checkpoint is still sleeping",
        )


def _drop_cached_handles() -> None:
    """Release every cached handle's lease and forget it, as a process exit does.

    ``reset_caches`` only forgets the handles, so their leases would wait for the
    collector instead of being free when the next step claims them.
    """
    with emit_state._lock:
        handles = list(emit_state._open.values())
    for handle in handles:
        handle.release_ownership()
    emit.reset_caches()


def _types(unit: str) -> list[str]:
    """The unit's entry types, read off its file: no handle, so no lock is taken."""
    path = lg.crew_log_root(lg.KIND_SESSION) / _store_name(unit) / "log.jsonl"
    return [json.loads(line)["type"] for line in path.read_text(encoding="utf-8").splitlines()]


def _restart_with_one_unrestored_tab() -> None:
    """A unit an earlier gateway process wrote, then this process records its drop."""
    emit.on_session_opened(SID, agent="kirocrew", slot=SLOT, cwd="/tmp")
    assert_drained()
    # The restart: the process that wrote the unit is gone, nothing is cached.
    _drop_cached_handles()
    emit.on_open_tab_unrestored(SID, listed=16, restored=15, kept=1)
    assert_drained()
    assert _types(SID)[-1] == "session/unrestored"
    _eager_folder_settled()


def _eager_folder_settled() -> None:
    """The eager folder holds the unit's lease while it folds a wake, so wait it out."""
    assert eager.drain(timeout=default_timeout()), "the eager folder never settled"


def test_recording_an_unrestored_tab_keeps_no_write_lease(live_emitter):
    """The unit is removable right after its drop is recorded (one removal, one answer)."""
    _restart_with_one_unrestored_tab()
    status = remove_unit(lg.KIND_SESSION, SID, guard=lambda _dir: True)
    assert status == REMOVE_REMOVED, (
        f"remove_unit answered {status!r}: the emitter still holds the write lease of a "
        "unit no session serves"
    )
    assert not lg.CrewLog.exists(lg.KIND_SESSION, SID)


@pytest.mark.asyncio
async def test_history_delete_of_an_unrestored_tab_removes_its_crew_log(monkeypatch, live_emitter):
    """The user's path: the notice's "Open older sessions", then delete the conversation.

    No live session holds the key, so the real ``destroy`` writes no ``session/closed``
    (it records one only for a popped live session) and nothing would release the
    handle before the funnel claims the lease.
    """
    _guard_work_ledger_cleanup(monkeypatch)
    _restart_with_one_unrestored_tab()
    slot = _make_slot(SLOT)
    state = _make_state({SLOT: slot})
    state.sessions.resumable_sid = MagicMock(return_value=SID)

    await _remove_slot_for_history_key(state, SLOT)

    assert not lg.CrewLog.exists(
        lg.KIND_SESSION, SID
    ), "the deleted conversation's crew log is still on disk"


def test_a_unit_with_a_live_turn_keeps_its_handle(live_emitter):
    """The release never takes a handle a live turn of this process is writing through."""
    emit.on_session_opened(SID, agent="kirocrew", slot=SLOT, cwd="/tmp")
    emit.on_turn_started(SID, 1)
    assert_drained()
    emit.on_open_tab_unrestored(SID, listed=2, restored=1, kept=1)
    assert_drained()
    _eager_folder_settled()
    assert remove_unit(lg.KIND_SESSION, SID, guard=lambda _dir: True) == REMOVE_OWNED
