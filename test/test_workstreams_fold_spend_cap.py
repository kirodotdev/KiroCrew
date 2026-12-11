"""The ``workstreams`` fold at its spender cap: a full spend map makes room.

A conductor binds a new worker for most tasks, so a long-lived board meets more
worker sessions than ``WORKSTREAMS_SPENDER_LIMIT``. These tests pin that a full map
drops its first-stored unbound row for a newly bound session, and refuses an unbound
newcomer or one that arrives when every row is bound.
"""

from __future__ import annotations

import pytest
from test_workstreams_fold import (
    CONDUCTOR,
    WORKER_A,
    WORKER_B,
    _board,
    _fold,
    _opened,
    _task,
    _turn,
    _work,
)


def test_a_full_spend_map_drops_an_unbound_row_for_a_new_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At the spender cap, a newly bound worker takes the first-stored row no held
    task is bound to.

    Refusing the bound worker would leave every task bound from then on uncosted.
    Two unbound strays fill the map before the bound worker charges: the
    FIRST-STORED stray goes, so the other one, bound afterwards, keeps its figure.
    """
    from kiro_crew.crew_log import projection_workstreams

    monkeypatch.setattr(projection_workstreams, "WORKSTREAMS_SPENDER_LIMIT", 2)
    value = _fold(
        [
            _opened("chat-8-stray-old"),
            _turn(5.0),
            _opened("chat-9-stray-new"),
            _turn(7.0),
            _opened(CONDUCTOR),
            _work("goal", goal="full map", round=1),
            _work("create", item_id="it_1", title="first", round=1),
            _work("bind", item_id="it_1", worker_session_key=WORKER_A),
            _opened(WORKER_A),
            _turn(3.0),
            _opened(CONDUCTOR),
            _work("create", item_id="it_2", title="newer stray", round=1),
            _work("bind", item_id="it_2", worker_session_key="chat-9-stray-new"),
        ]
    )
    board = _board(value, "full map")
    assert (_task(board, "first")["credits"], _task(board, "first")["credits_reported"]) == (
        3.0,
        True,
    )
    assert _task(board, "newer stray")["credits"] == 7.0
    assert board["credits"] == 10.0
    assert value["spenders_omitted"] == 1


def test_a_full_spend_map_refuses_an_unbound_newcomer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unbound newcomer at the cap is refused, as on main, and the unbound row
    already stored survives: a session bound to it later keeps its whole figure."""
    from kiro_crew.crew_log import projection_workstreams

    monkeypatch.setattr(projection_workstreams, "WORKSTREAMS_SPENDER_LIMIT", 2)
    value = _fold(
        [
            _opened(CONDUCTOR),
            _work("goal", goal="unbound newcomer", round=1),
            _work("create", item_id="it_1", title="first", round=1),
            _work("bind", item_id="it_1", worker_session_key=WORKER_A),
            _opened("chat-8-stray-old"),
            _turn(5.0),
            _opened(WORKER_A),
            _turn(3.0),
            _opened("chat-9-stray-new"),
            _turn(7.0),
            _opened(CONDUCTOR),
            _work("create", item_id="it_2", title="older stray", round=1),
            _work("bind", item_id="it_2", worker_session_key="chat-8-stray-old"),
            _work("create", item_id="it_3", title="newer stray", round=1),
            _work("bind", item_id="it_3", worker_session_key="chat-9-stray-new"),
        ]
    )
    board = _board(value, "unbound newcomer")
    assert _task(board, "first")["credits"] == 3.0
    assert _task(board, "older stray")["credits"] == 5.0
    assert _task(board, "newer stray")["credits_reported"] is False
    assert value["spenders_omitted"] == 1


def test_a_full_spend_map_of_bound_rows_refuses_the_new_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With every row bound to a held task, nothing is dropped: the new worker is
    refused and counted, and the costed task keeps its figure."""
    from kiro_crew.crew_log import projection_workstreams

    monkeypatch.setattr(projection_workstreams, "WORKSTREAMS_SPENDER_LIMIT", 1)
    value = _fold(
        [
            _opened(CONDUCTOR),
            _work("goal", goal="all bound", round=1),
            _work("create", item_id="it_1", title="first", round=1),
            _work("bind", item_id="it_1", worker_session_key=WORKER_A),
            _work("create", item_id="it_2", title="second", round=1),
            _work("bind", item_id="it_2", worker_session_key=WORKER_B),
            _opened(WORKER_A),
            _turn(3.0),
            _opened(WORKER_B),
            _turn(1.5),
        ]
    )
    board = _board(value, "all bound")
    assert _task(board, "first")["credits"] == 3.0
    assert _task(board, "second")["credits_reported"] is False
    assert value["spenders_omitted"] == 1
