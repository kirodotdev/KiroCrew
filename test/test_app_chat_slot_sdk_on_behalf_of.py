"""``ctx.chat_slots.send(on_behalf_of=request)`` and the author strip (seam level 88).

What is pinned: a message sent on a teammate's behalf carries that teammate as the row's
author on both the idle path (the user row) and the busy path (the queue entry the drain
reads from); an ``author`` an app itself puts in ``meta`` is always discarded, with or
without ``on_behalf_of``; an app token or internal caller passed as ``on_behalf_of`` writes
no author and leaves one denial row; a non-request raises ``TypeError``; and ``transcript``
returns the row's author unchanged.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from aiohttp.test_utils import make_mocked_request
from teammate_caller import TEAMMATE_INVITE, enable_teammates, publish_teammate

from kiro_crew import sel as sel_mod
from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK
from kiro_crew.dashboard.chat_delivery import TURN_ACTOR_META_KEY
from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY
from kiro_crew.shared_crew.identity import ssm_principal
from kiro_crew.shared_crew.turn_gate import queued_initiator

APP = "slot-actor-probe"
KEY = f"{APP}-job-1"
_BOUND = 30.0


class _Slot:
    def __init__(self, key: str = KEY, app: str | None = APP) -> None:
        self.key = key
        if app is not None:
            self._app = app
        self.task: Any = None
        self.messages: list[dict[str, Any]] = []
        self.rows: list[tuple[str, str, dict[str, Any] | None]] = []
        self.queued: list[tuple[str, dict[str, Any], bool]] = []
        self._queue: list[Any] = []
        self._deferred_notes: list[Any] = []

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def append(self, role: str, content: str, *, meta: dict[str, Any] | None = None) -> None:
        self.rows.append((role, content, meta))

    def queue_append(self, message: str, *, meta: dict[str, Any], directive_user_origin: bool):
        self.queued.append((message, meta, directive_user_origin))
        self._queue.append(message)


class _State:
    def __init__(self, *slots: _Slot) -> None:
        self._slots = {slot.key: slot for slot in slots}
        self.pushes = 0
        self.conversation_log = None

    def get_slot(self, key: str) -> _Slot | None:
        return self._slots.get(key)

    def push_slots_update(self) -> None:
        self.pushes += 1


def _sdk() -> ChatSlotSDK:
    return ChatSlotSDK(APP)


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, _BOUND))


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    written: list[dict[str, Any]] = []

    class _Sel:
        def log_api_access(self, **row: Any) -> None:
            written.append(row)

    monkeypatch.setattr(sel_mod, "sel", lambda: _Sel())
    return written


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch):
    async def _turn(state, slot, message, **kwargs):
        return None

    def _run_chat(state, slot, message, **kwargs):
        return _turn(state, slot, message, **kwargs)

    def _spawn(state, slot, coro):
        return asyncio.ensure_future(coro)

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", _run_chat)
    monkeypatch.setattr("kiro_crew.dashboard.turn_dispatch.spawn_guarded_turn", _spawn)


def _teammate_request(monkeypatch: pytest.MonkeyPatch):
    enable_teammates(monkeypatch)
    req = make_mocked_request("POST", f"/api/apps/{APP}/relay")
    req.app["state"] = SimpleNamespace(owner_id="owner-1")
    publish_teammate(req)
    return req


def test_an_idle_send_on_behalf_of_a_teammate_names_them_as_author(rows, runner, monkeypatch):
    req = _teammate_request(monkeypatch)
    slot = _Slot()

    async def _go():
        _sdk().send(_State(slot), slot, "build it", on_behalf_of=req)

    _run(_go())
    ((role, content, meta),) = slot.rows
    assert (role, content) == ("user", "build it")
    assert meta[MESSAGE_AUTHOR_META_KEY]["id"] == ssm_principal(TEAMMATE_INVITE, "Sam").id
    assert rows == []


def test_a_busy_send_on_behalf_of_a_teammate_queues_the_author(rows, monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.dashboard.session_control.containment_meta", lambda state, slot: {}
    )
    req = _teammate_request(monkeypatch)
    slot = _Slot()

    async def _go():
        slot.task = asyncio.get_running_loop().create_future()
        assert _sdk().send(_State(slot), slot, "later", on_behalf_of=req) is None
        slot.task.cancel()

    _run(_go())
    ((message, meta, _origin),) = slot.queued
    # The queued entry carries the author; the queue drain preserves it onto the
    # drained row and its queue_pop (chat_turn/queue_drain.py), pinned there.
    assert message == "later"
    assert meta[MESSAGE_AUTHOR_META_KEY]["id"] == ssm_principal(TEAMMATE_INVITE, "Sam").id
    assert meta[TURN_ACTOR_META_KEY] == "app"
    assert queued_initiator([{"meta": meta}]) == ""


def test_an_app_supplied_author_is_discarded_without_on_behalf_of(rows, runner):
    slot = _Slot()

    async def _go():
        _sdk().send(_State(slot), slot, "hi", meta={MESSAGE_AUTHOR_META_KEY: {"id": "p_forged"}})

    _run(_go())
    ((role, content, meta),) = slot.rows
    assert (role, content) == ("user", "hi")
    assert meta is None  # the only key was the forged author, so no meta rides


def test_an_app_supplied_author_is_replaced_by_the_real_one_with_on_behalf_of(
    rows, runner, monkeypatch
):
    req = _teammate_request(monkeypatch)
    slot = _Slot()

    async def _go():
        _sdk().send(
            _State(slot),
            slot,
            "hi",
            meta={MESSAGE_AUTHOR_META_KEY: {"id": "p_forged"}, "files": ["a.txt"]},
            on_behalf_of=req,
        )

    _run(_go())
    ((_role, _content, meta),) = slot.rows
    assert meta[MESSAGE_AUTHOR_META_KEY]["id"] == ssm_principal(TEAMMATE_INVITE, "Sam").id
    assert meta["files"] == ["a.txt"]


def test_on_behalf_of_an_app_token_writes_no_author_and_records_a_denial(rows, runner):
    req = make_mocked_request("POST", f"/api/apps/{APP}/relay")
    req["app"] = APP
    req["is_dashboard_user"] = False
    req["user"] = f"app:{APP}"
    slot = _Slot()

    async def _go():
        _sdk().send(_State(slot), slot, "hi", on_behalf_of=req)

    _run(_go())
    ((_role, _content, meta),) = slot.rows
    assert meta is None
    assert [(r["operation"], r["outcome"]) for r in rows] == [
        (f"{APP}.request_actor_on_behalf_of", "denied")
    ]


def test_on_behalf_of_a_non_request_raises(rows, runner):
    slot = _Slot()

    async def _go():
        _sdk().send(_State(slot), slot, "hi", on_behalf_of={"path": "/x"})

    with pytest.raises(TypeError):
        _run(_go())


def test_transcript_returns_the_rows_author_unchanged(rows):
    author = ssm_principal(TEAMMATE_INVITE, "Sam").to_public_dict()
    slot = _Slot()
    slot.messages = [
        {"role": "user", "content": "built", "meta": {MESSAGE_AUTHOR_META_KEY: author}}
    ]
    out = _run(_sdk().transcript(_State(slot), KEY))
    assert out[0]["meta"][MESSAGE_AUTHOR_META_KEY] == author


# ── the real queue drain ────────────────────────────────────────────────────


def _live_turn() -> MagicMock:
    """A stand-in for a turn still running on the slot."""
    return MagicMock(done=MagicMock(return_value=False))


@pytest.mark.asyncio
async def test_the_real_drain_writes_the_queued_teammate_author_onto_the_row(
    tmp_path, monkeypatch, rows
):
    """End to end on a real ``DashboardState``: a busy app slot queues the send with the
    teammate's author, and ``chat_runner._start_next_queued_turn`` (the real drain)
    writes that author onto the drained user row and the ``queue_pop`` frame."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.subagents = None
    slot = state.get_or_create_slot(KEY, app=APP)
    slot.task = _live_turn()  # force the queue path
    req = _teammate_request(monkeypatch)
    expected = ssm_principal(TEAMMATE_INVITE, "Sam").id

    assert _sdk().send(state, slot, "later", on_behalf_of=req) is None
    (entry,) = [item for item in slot._queue if item.get("content") == "later"]
    assert entry["meta"][MESSAGE_AUTHOR_META_KEY]["id"] == expected

    slot.task = None
    with (
        patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
        patch.object(chat_runner, "_run_chat", return_value=MagicMock()),
    ):
        assert await chat_runner._start_next_queued_turn(state, slot) is True

    user_rows = [m for m in slot.messages if m.get("role") == "user"]
    assert user_rows, "the drain must have written a user row for the queued send"
    row_meta = user_rows[-1].get("meta") or {}
    assert row_meta[MESSAGE_AUTHOR_META_KEY]["id"] == expected
    pops = [c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0] == "queue_pop"]
    (pop,) = pops
    assert pop["meta"][MESSAGE_AUTHOR_META_KEY]["id"] == expected
