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
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV

    assert ready_worker._prestarts_on() is True
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    assert fabric_is_on() and ready_worker._prestarts_on() is False
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    assert ready_worker._prestarts_on() is True


def _take_audits(monkeypatch) -> list[dict]:
    """The ``detail`` of each audit row a ready-worker take writes."""
    from kiro_crew.dashboard import session_control as sc

    rows: list[dict] = []
    real = sc._audit

    def _audit(**kw):
        if (kw.get("detail") or {}).get("ready_worker") == "taken":
            rows.append(kw["detail"])
        return real(**kw)

    monkeypatch.setattr(sc, "_audit", _audit)
    return rows


@pytest.mark.asyncio
async def test_on_a_taken_worker_whose_creator_has_no_session_id_records_no_edge(
    tmp_path, monkeypatch, started, after_create  # noqa: F811 - fixtures
):
    # Opened off (on opens none), taken on: the take's edge is the fabric's answer,
    # the base 1118ae7d471's False for a minted child whose creator has no session id.
    from test_ready_worker import PLAIN, _create

    from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV

    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)
    assert ready is not None
    worker = state.get_slot(ready.key)
    assert worker._lineage_minted and not worker._created_by_sid
    rows = _take_audits(monkeypatch)
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    # On, the create route asks for two more fields; the worker holds them too, so
    # the create below is "the same create" and takes it.
    from kiro_crew.dashboard.session_control_parts import session_create_fabric

    ready.want = {**ready.want, **session_create_fabric.create_asks(PLAIN)}

    first = await _create(state, conductor, PLAIN)

    assert first["target"] == ready.key
    assert rows == [{"ready_worker": "taken", "lineage_recorded": "false"}]
    assert ready.key not in after_create["edge"], "main's function is not the on answer"


@pytest.mark.asyncio
async def test_off_a_take_calls_mains_record_spawn(
    tmp_path, monkeypatch, started, after_create  # noqa: F811 - fixtures
):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from test_ready_worker import PLAIN, _create

    from kiro_crew.dashboard.session_control_parts import session_create_fabric

    async def _fabric(*_a):
        raise AssertionError("off, the take calls main's sc._record_spawn")

    monkeypatch.setattr(session_create_fabric, "record_spawn", _fabric)
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)
    rows = _take_audits(monkeypatch)

    first = await _create(state, conductor, PLAIN)

    assert first["target"] == ready.key
    # after_create's stand-in for main's sc._record_spawn answered True for the take.
    assert after_create["edge"] == [ready.key]
    assert rows == [{"ready_worker": "taken", "lineage_recorded": "true"}]
