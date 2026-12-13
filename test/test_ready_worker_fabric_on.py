"""With the runtime fabric on, a recorded goal opens no ready worker.

There a worker's session starts with its item's server selection, which a session
opened before the item exists cannot carry, so none is opened and nothing starts
early. With the switch off the ready worker is main's (``test_ready_worker``).
"""

from __future__ import annotations

import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _agent_resolves,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _slot,
)
from test_ready_worker import _goal, _listed, after_create, started  # noqa: F401

from kiro_crew.dashboard import ready_worker
from kiro_crew.edition_locks import runtime_fabric_on as fabric_is_on


@pytest.mark.asyncio
async def test_with_the_runtime_fabric_on_a_goal_opens_no_session_and_starts_nothing(
    tmp_path, runtime_fabric_on, started, after_create  # noqa: F811 - fixtures
):
    assert fabric_is_on()
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    before = set(state._slots)

    ready = await _goal(state, conductor)

    assert ready is None and state._ready_workers == {}
    assert set(state._slots) == before and started == []
    assert _listed(state) == {conductor.key}
    assert ready_worker.unlisted(state) == frozenset()


def test_the_prestart_rule_reads_the_switch_at_call_time(
    monkeypatch, started  # noqa: F811 - the fixture
) -> None:
    from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV

    assert ready_worker._prestarts_on() is True
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    assert fabric_is_on() and ready_worker._prestarts_on() is False
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    assert ready_worker._prestarts_on() is True
