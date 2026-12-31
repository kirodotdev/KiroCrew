"""When a conductor's Approve for me reaches its workers: at the commit of each change.

A grant, an audit row or a worker made explicit follows the step that commits it (a
created or forked worker's birth, a pick that took effect, a chats record the disk kept),
and the checks read before an await are asked again before a key goes in.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _agent_resolves,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
)
from test_approve_for_me_lineage import (
    _conductor,
    _create,
    _entry,
    _idle,
    _inherited_rows,
    _key,
    _on,
    _reads_worker,
    _route,
    _rows,
    _settled,
    _slot,
    _walk,
    afm,
    lineage_state,
    sc,
)


@pytest.fixture
def state(tmp_path, monkeypatch):
    return lineage_state(tmp_path, monkeypatch)


def test_a_fork_cancelled_once_it_stands_is_still_audited(state, monkeypatch):
    from kiro_crew.dashboard import chat_fork
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    rows = _rows(monkeypatch)
    monkeypatch.setattr(chat_fork, "sel", lambda: MagicMock())

    def cancelled_after_the_commit(_state) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(chat_fork, "_sync_dashboard_slots", cancelled_after_the_commit)
    conductor = _conductor(state)
    conductor.append("user", "question", "msg msg-u")
    conductor.append("assistant", "answer", "msg msg-a")
    conductor.drain()
    _save_slot_to_history(state, conductor, closed=False)
    before = set(state._slots)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            sc.fork_session(
                state,
                caller_session_key=slot_history_key(conductor),
                caller_turn=_entry(state, slot_history_key(conductor)),
            )
        )

    (fork,) = [state._slots[k] for k in set(state._slots) - before]
    assert _on(state, fork)
    assert _inherited_rows(rows) == [f"{fork.key}=approve_for_me|from:{conductor.key}"]


def _persist_then(monkeypatch, after) -> None:
    """The create's birth write runs to the end, then *after* runs before it returns."""
    from kiro_crew.dashboard.session_control_parts import session_create

    async def write(fn, *args, **kwargs):
        fn(*args, **kwargs)
        after()

    monkeypatch.setattr(session_create, "drained_to_thread", write)


def _new_worker(state, conductor):
    return next(s for s in state._slots.values() if s._created_by == conductor.key)


def test_a_create_cancelled_after_its_birth_committed_still_grants(state, monkeypatch):
    def cancelled() -> None:
        raise asyncio.CancelledError

    conductor = _conductor(state)
    _persist_then(monkeypatch, cancelled)

    with pytest.raises(asyncio.CancelledError):
        _create(state, conductor)

    assert _on(state, _new_worker(state, conductor))


def test_a_worker_closed_during_its_birth_write_takes_no_grant(state, monkeypatch):
    rows = _rows(monkeypatch)
    conductor = _conductor(state)
    closed: list[Any] = []

    def close() -> None:
        closed.append(state._slots.pop(_new_worker(state, conductor).key))

    _persist_then(monkeypatch, close)
    with contextlib.suppress(Exception):
        _create(state, conductor)

    assert closed and not _on(state, closed[0]) and _inherited_rows(rows) == []


def test_ending_a_conductors_mode_lowers_a_busy_worker_it_kept_on_reads(state):
    from kiro_crew.dashboard.chat_handlers import end_approve_for_me

    conductor, worker = _reads_worker(state, busy=True)
    _walk(state, conductor)
    assert worker._trust_reads is True and not _on(state, worker)

    asyncio.run(end_approve_for_me(state, [conductor], "dashboard:chat_yolo"))

    assert worker._trust_reads is False and worker._posture_inherited is True


def test_a_profile_bound_while_a_raise_waits_takes_no_key(state, monkeypatch):
    from kiro_crew.dashboard import mode_scope

    rows = _rows(monkeypatch)
    conductor, worker = _reads_worker(state, busy=False)

    async def bound_meanwhile(_state, slot):
        monkeypatch.setattr(afm, "profile_binds", lambda key, _agent="": key == _key(worker))
        return True

    monkeypatch.setattr(mode_scope, "approve_for_me_applies", bound_meanwhile)
    _walk(state, conductor)

    assert not _on(state, worker)
    assert not [r for r in _inherited_rows(rows) if "=approve_for_me|" in r]


def _post_pick(state, slot) -> int:
    async def go() -> int:
        async with TestClient(TestServer(_route(state))) as client:
            resp = await client.post(
                f"/api/chat/slots/{slot.key}/approve-for-me", json={"enabled": True}
            )
        await _settled(state)
        return resp.status

    return asyncio.run(go())


def test_a_re_pick_whose_save_fails_leaves_the_worker_following(state, monkeypatch):
    from kiro_crew.dashboard import chat_handlers, mode_scope

    conductor = _conductor(state)
    worker = _create(state, conductor)
    _idle(conductor)
    monkeypatch.setattr(chat_handlers, "approve_for_me_refresh_engine_support", lambda: True)
    save = AsyncMock(return_value=False)
    monkeypatch.setattr(mode_scope, "save_widening", save)

    assert _post_pick(state, worker) == 503
    assert worker._posture_inherited is True and _on(state, worker)
    assert save.await_args.kwargs.get("makes_own") is True


def test_a_refused_pick_on_a_following_worker_keeps_it_following(state, monkeypatch):
    from kiro_crew.dashboard import chat_handlers, mode_scope

    conductor = _slot(state, "chat-root")
    worker = _create(state, conductor)
    monkeypatch.setattr(chat_handlers, "approve_for_me_refresh_engine_support", lambda: True)
    monkeypatch.setattr(mode_scope, "save_widening", AsyncMock(return_value=True))
    monkeypatch.setattr(chat_handlers, "_restart_for_approve_for_me", AsyncMock(return_value=False))

    assert _post_pick(state, worker) == 409
    assert worker._posture_inherited is True and not _on(state, worker)


def test_a_conductor_on_its_own_yolo_that_picks_the_mode_raises_its_idle_worker(state, monkeypatch):
    from kiro_crew.dashboard import chat_handlers, chat_yolo, mode_scope

    conductor = _slot(state, "chat-root")
    worker = _create(state, conductor)
    yolo = [True]
    state.is_yolo_active = lambda: yolo[0]
    state.yolo_reaches = lambda _slot: yolo[0]

    def end(*_args, **_kwargs) -> None:
        yolo[0] = False

    monkeypatch.setattr(chat_yolo, "end", end)
    monkeypatch.setattr(chat_handlers, "approve_for_me_refresh_engine_support", lambda: True)
    monkeypatch.setattr(mode_scope, "save_widening", AsyncMock(return_value=True))
    monkeypatch.setattr(chat_handlers, "_restart_for_approve_for_me", AsyncMock(return_value=True))

    assert _post_pick(state, conductor) == 200
    assert yolo == [False] and _on(state, conductor) and _on(state, worker)


def test_a_pick_whose_chat_a_profile_binds_meanwhile_takes_no_key(state, monkeypatch):
    from kiro_crew.dashboard import chat_handlers, mode_scope

    conductor = _slot(state, "chat-root")
    monkeypatch.setattr(chat_handlers, "approve_for_me_refresh_engine_support", lambda: True)
    monkeypatch.setattr(chat_handlers, "_restart_for_approve_for_me", AsyncMock(return_value=True))

    async def bound_while_saving(*_args, **_kwargs) -> bool:
        monkeypatch.setattr(afm, "profile_binds", lambda _key, _agent="": True)
        return True

    monkeypatch.setattr(mode_scope, "save_widening", bound_while_saving)

    assert _post_pick(state, conductor) != 200
    assert not _on(state, conductor)


def test_all_chats_takes_no_key_for_a_chat_a_profile_binds_meanwhile(state, monkeypatch):
    from kiro_crew.dashboard import chat_handlers, mode_scope

    chat = _slot(state, "chat-root")
    monkeypatch.setattr(chat_handlers, "_restart_for_approve_for_me", AsyncMock(return_value=True))
    real = mode_scope.approve_for_me_applies

    async def bound_meanwhile(st, slot):
        answer = await real(st, slot)
        monkeypatch.setattr(afm, "profile_binds", lambda _key, _agent="": True)
        return answer

    monkeypatch.setattr(mode_scope, "approve_for_me_applies", bound_meanwhile)

    async def press() -> None:
        await mode_scope.apply_all_chats(state, "approve_for_me")
        await _settled(state)

    asyncio.run(press())
    assert not _on(state, chat)
