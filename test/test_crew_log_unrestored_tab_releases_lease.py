"""Recording a tab that did not come back leaves its crew log free to delete.

At start-up the open-tab restore writes ``session/unrestored`` into the newest crew log
of each tab it could not rebuild (``emit.on_open_tab_unrestored``). That write opens the
unit and caches a handle, and the handle carries the unit's write lease. No session
serves a tab that is not open, so no ``session/closed`` follows to release it. A lease
kept there makes History's permanent delete answer ``owned``, and the deleted
conversation's log, message text included, stays on disk.

Each test asserts one removal outcome and whether the unit is on disk. None reads a clock.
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
from kiro_crew.crew_log import eager, emit
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log.store import REMOVE_OWNED, REMOVE_REMOVED, remove_unit
from kiro_crew.session_ledger import _store_name
from kiro_crew.testing.wait import default_timeout, wait_until

SLOT = "dashboard_chat-1-100"
SID = "acp-unrestored"


@pytest.fixture
def emitter(monkeypatch):
    """The live emitter on this test's data home, settled before the home is torn down."""
    monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    emit.reset_caches()
    stp.reset_for_tests()
    try:
        yield
    finally:
        settle()
        tree = stp.projection()
        stp.reset_for_tests()
        wait_until(
            lambda: not tree._write_scheduled,
            describe=lambda: "the session tree's debounced checkpoint is still sleeping",
        )


def _unit_of_an_earlier_process() -> None:
    """A crew log on disk that nothing in this process holds, as after a restart."""
    log = lg.CrewLog.create(lg.KIND_SESSION, SID, owner="default", agent="kirocrew", slot=SLOT)
    log.release_ownership()


def _record_the_drop() -> None:
    """What the restore does for a tab it could not rebuild, waited until it is on disk."""
    emit.on_open_tab_unrestored(SID, listed=16, restored=15, kept=1)
    assert_drained()
    path = lg.crew_log_root(lg.KIND_SESSION) / _store_name(SID) / "log.jsonl"
    types = [json.loads(line)["type"] for line in path.read_text(encoding="utf-8").splitlines()]
    assert types[-1] == "session/unrestored", f"the drop was not recorded: {types}"
    # The eager folder reads a unit under a shared hold of its lease, which a sole claim
    # made meanwhile reads as ``owned``. History's delete waits for it the same way.
    assert eager.drain(timeout=default_timeout()), "the eager folder never settled"


def test_recording_an_unrestored_tab_keeps_no_write_lease(emitter):
    """The emitter lets the unit go once the entry lands, so a sole claim succeeds."""
    _unit_of_an_earlier_process()
    _record_the_drop()

    status = remove_unit(lg.KIND_SESSION, SID, guard=lambda _dir: True)

    assert status == REMOVE_REMOVED, (
        f"remove_unit answered {status!r}: the emitter still holds the write lease of a "
        "unit no session serves"
    )
    assert not lg.CrewLog.exists(lg.KIND_SESSION, SID)


@pytest.mark.asyncio
async def test_history_delete_of_an_unrestored_tab_removes_its_crew_log(monkeypatch, emitter):
    """The person's path: reopen the conversation from History, then delete it for good.

    The reopened tab has a slot but no running session, so the teardown writes no
    ``session/closed`` and nothing else would release the handle before the delete
    claims the lease.
    """
    _guard_work_ledger_cleanup(monkeypatch)
    _unit_of_an_earlier_process()
    _record_the_drop()
    state = _make_state({SLOT: _make_slot(SLOT)})
    state.sessions.resumable_sid = MagicMock(return_value=SID)

    await _remove_slot_for_history_key(state, SLOT)

    assert not lg.CrewLog.exists(
        lg.KIND_SESSION, SID
    ), "the deleted conversation's crew log is still on disk"


def test_a_unit_with_a_live_turn_keeps_its_handle(emitter):
    """A turn still writing through the handle keeps it, and the lease with it."""
    emit.on_session_opened(SID, agent="kirocrew", slot=SLOT, cwd="/tmp")
    emit.on_turn_started(SID, 1)
    _record_the_drop()

    assert remove_unit(lg.KIND_SESSION, SID, guard=lambda _dir: True) == REMOVE_OWNED
