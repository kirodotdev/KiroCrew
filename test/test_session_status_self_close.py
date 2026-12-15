"""A worker that closes ITSELF reads ``closed``; every other cut-off turn stays ``lost``.

``session_close`` waives the self-target refusal so a session that has finished
its one job can archive its own tab (session-control.md, "Closing archives"). That
close runs inside the caller's own turn and cancels it: ``_close_slot`` calls a
bare ``slot.task.cancel()``, and the turn's ``finally`` closes it with
``on_turn_failed`` (``failed``, ``CancelledError``). ``_lifecycle_is_closed`` used
to read every such fold as ``lost``, so a conductor was told to re-dispatch work
that had finished. The close now records ``by: self`` and only that turn shape is
forgiven.
"""

from __future__ import annotations

import asyncio

import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _busy,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

from kiro_crew.crew_log import emit
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log.projection import read_slot_projection
from kiro_crew.dashboard import session_control as sc

WORKER = "chat-7"
SID = f"sid-{WORKER}"


@pytest.fixture
def crew_log_on(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crewhome"))
    monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    monkeypatch.setattr(
        "kiro_crew.executors.maintenance_executor",
        lambda: type("_NoPool", (), {"submit": staticmethod(lambda *a, **k: None)}),
    )
    stp.reset_for_tests()
    stp.projection().ensure_seeded()
    yield
    stp.reset_for_tests()


def _open(parent: str = "chat-1") -> None:
    emit.on_session_opened(
        f"sid-{parent}", agent="kirocrew", slot=parent, model="m", cwd="/w", owner="o"
    )
    emit.on_session_opened(
        SID, agent="kirocrew", slot=WORKER, model="m", cwd="/w", owner="o", parent_slot=parent
    )


def _status() -> str:
    return sc._gone_slot_lifecycles([WORKER])[WORKER]["status"]


def _cancel_closer() -> None:
    """What the bare ``task.cancel()`` of a close leaves (crew_log_attribution.py)."""
    emit.on_turn_failed(SID, 1, error="CancelledError")


def _close_through_close_target(tmp_path, *, by_worker: bool) -> str:
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    worker = _busy(_slot(state, WORKER))
    worker._created_by = conductor.key
    _open(conductor.key)
    emit.on_turn_started(SID, turn=1, attempt=1, actor="agent")
    state.sessions.mapped_sid.return_value = SID
    caller = worker if by_worker else conductor

    asyncio.run(sc.close_target(state, caller_session_key=_key(caller), target=worker.key))

    assert worker.key not in state._slots
    _cancel_closer()
    return _status()


@pytest.mark.usefixtures("crew_log_on")
def test_a_worker_that_closes_itself_reads_closed(tmp_path):
    assert _close_through_close_target(tmp_path, by_worker=True) == "closed"


@pytest.mark.usefixtures("crew_log_on")
def test_a_worker_closed_by_another_session_mid_turn_stays_lost(tmp_path):
    assert _close_through_close_target(tmp_path, by_worker=False) == "lost"


@pytest.mark.usefixtures("crew_log_on")
@pytest.mark.parametrize(
    ("closer", "expected"),
    [
        pytest.param(_cancel_closer, "closed", id="bare-cancel"),
        pytest.param(
            lambda: emit.on_turn_completed(SID, turn=1, stop_reason="cancelled"),
            "closed",
            id="agent-answered-cancel",
        ),
        pytest.param(
            lambda: emit.on_turn_completed(SID, turn=1, stop_reason="end_turn"),
            "closed",
            id="clean-turn",
        ),
        pytest.param(
            lambda: emit.on_turn_failed(SID, 1, error="TimeoutError"),
            "lost",
            id="failed-not-cancel",
        ),
        pytest.param(
            lambda: emit.on_turn_completed(SID, turn=1, stop_reason="error: refused"),
            "lost",
            id="errored",
        ),
        pytest.param(None, "lost", id="turn-still-open"),
    ],
)
def test_a_self_close_forgives_only_the_turn_its_own_cancel_ended(closer, expected):
    _open()
    emit.on_turn_started(SID, turn=1, attempt=1, actor="agent")
    if closer is not None:
        closer()
    emit.on_session_closed(SID, "removed", by_self=True)

    assert _status() == expected


@pytest.mark.usefixtures("crew_log_on")
def test_a_self_close_of_a_tab_that_never_ran_a_turn_reads_closed():
    _open()
    emit.on_session_closed(SID, "removed", by_self=True)

    assert _status() == "closed"


@pytest.mark.usefixtures("crew_log_on")
@pytest.mark.parametrize("reason", ["reset", "destroyed", "destroyed_sid_retained"])
def test_a_recycle_or_destroy_after_the_cancel_still_reads_lost(reason):
    _open()
    emit.on_turn_started(SID, turn=1, attempt=1, actor="agent")
    _cancel_closer()
    emit.on_session_closed(SID, reason)

    assert _status() == "lost"
    assert read_slot_projection(WORKER, "status").value["close_by_self"] is False


@pytest.mark.usefixtures("crew_log_on")
def test_a_log_with_no_by_field_reads_as_before():
    _open()
    emit.on_turn_started(SID, turn=1, attempt=1, actor="agent")
    _cancel_closer()
    emit.on_session_closed(SID, "removed")

    assert _status() == "lost"


@pytest.mark.usefixtures("crew_log_on")
def test_a_reopen_after_a_self_close_resets_the_flag():
    _open()
    emit.on_session_closed(SID, "removed", by_self=True)
    # The name is reused by a later session of the same slot.
    emit.on_session_opened(
        f"{SID}-2", agent="kirocrew", slot=WORKER, model="m", cwd="/w", owner="o"
    )

    status = read_slot_projection(WORKER, "status").value
    assert (status["lifecycle"], status["close_by_self"]) == ("open", False)
