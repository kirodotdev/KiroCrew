"""The Fork offer on a cron tab's refused call (``chat_turn.cron_fork_offer``).

A turn the person typed in a cron job's tab, refused by the cron surface profile, puts
``fork_offer`` on the refused call's pill meta once; every other refusal leaves the meta
as it was. The state, stream and hook doubles come from ``dashboard_approval_helpers.py``.
"""

from __future__ import annotations

import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app
from chat_test_helpers import _make_state as _make_route_state
from dashboard_approval_helpers import (
    _complete_event,
    _context_builder,
    _make_state,
    _patch_stats,
    _permission_event,
    _set_stream,
)

from kiro_crew.dashboard import chat_handlers, chat_runner
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.hooks import ToolHookResult

_REASON = "Blocked by governance policy: profile denies: fs_write"


def _cron_profile_refusal() -> ToolHookResult:
    return ToolHookResult.deny_policy(_REASON, layer="profile", bind="surface")


def _slot(linked: str = "cron:job-1") -> _ChatSlot:
    slot = _ChatSlot("cron-job-1" if linked.startswith("cron:") else "chat-1-test")
    slot.linked_session_key = linked
    return slot


async def _refused_metas(
    tmp_path, result: ToolHookResult, *, slot: _ChatSlot | None = None, calls: int = 1, **turn
) -> list[dict]:
    """The pill meta of each refused call of one turn, once each call was rejected."""
    state, client = _make_state(tmp_path, context_builder=_context_builder(result))
    slot = slot or _slot()
    events = []
    for n in range(calls):
        event = _permission_event(title="fs_write")
        event.request_id = f"req-{n}"
        event.tool_call_id = f"tc-{n}"
        events.append(event)
    _set_stream(client, [*events, _complete_event()])
    with _patch_stats():
        await _run_chat(state, slot, "write it", **turn)
    for n in range(calls):
        client.reject_tool.assert_any_call(f"req-{n}")
    return [
        row["meta"]
        for row in slot.messages
        if row.get("role") == "tool" and _REASON in row.get("content", "")
    ]


@pytest.mark.asyncio
async def test_a_typed_reply_refused_by_the_cron_surface_profile_offers_a_fork(tmp_path):
    metas = await _refused_metas(tmp_path, _cron_profile_refusal(), _from_composer=True)
    assert [meta.get("fork_offer") for meta in metas] == ["cron"]
    assert metas[0]["tool_call_id"] == "tc-0"


@pytest.mark.asyncio
async def test_a_second_refusal_in_the_same_turn_offers_no_second_fork(tmp_path):
    metas = await _refused_metas(tmp_path, _cron_profile_refusal(), calls=2, _from_composer=True)
    assert [meta.get("fork_offer") for meta in metas] == ["cron", None]


@pytest.mark.parametrize(
    ("deny", "layer", "bind"),
    [
        pytest.param(ToolHookResult.deny, "", "", id="security deny"),
        pytest.param(ToolHookResult.deny_policy, "policy", "surface", id="policy layer"),
        pytest.param(ToolHookResult.deny_policy, "", "", id="no layer"),
        pytest.param(ToolHookResult.deny_policy, "profile", "task", id="agent task binding"),
    ],
)
@pytest.mark.asyncio
async def test_a_refusal_a_fork_would_not_lift_offers_no_fork(tmp_path, deny, layer, bind):
    result = deny(_REASON, layer=layer, bind=bind) if layer else deny(_REASON)
    metas = await _refused_metas(tmp_path, result, _from_composer=True)
    assert len(metas) == 1
    assert "fork_offer" not in metas[0]


@pytest.mark.asyncio
async def test_a_dashboard_chat_refused_by_its_profile_offers_no_fork(tmp_path):
    metas = await _refused_metas(
        tmp_path, _cron_profile_refusal(), slot=_slot(linked=""), _from_composer=True
    )
    assert len(metas) == 1
    assert "fork_offer" not in metas[0]


@pytest.mark.parametrize(
    "turn",
    [
        pytest.param({"_from_composer": True, "_card_origin": True}, id="dashboard card send"),
        pytest.param({"_from_composer": True, "_text_injected": True}, id="software-written send"),
        pytest.param({}, id="not typed in the composer"),
    ],
)
@pytest.mark.asyncio
async def test_a_turn_the_person_did_not_type_offers_no_fork(tmp_path, turn):
    metas = await _refused_metas(tmp_path, _cron_profile_refusal(), **turn)
    assert len(metas) == 1
    assert "fork_offer" not in metas[0]


@pytest.mark.parametrize(("dashboard_user", "marked"), [(True, True), (False, False)])
@pytest.mark.asyncio
async def test_only_a_dashboard_users_send_marks_its_turn_as_typed_in_the_composer(
    tmp_path, monkeypatch, dashboard_user, marked
):
    state = _make_route_state(tmp_path)
    slot = state.get_or_create_slot("chat-1-test")
    monkeypatch.setattr("kiro_crew.dashboard.chat_delivery.start_queue_persist", lambda *a: None)
    monkeypatch.setattr(chat_runner, "_gateway_shutdown_requested", lambda state: False)
    monkeypatch.setattr(chat_runner, "_memory_preparation_pending", lambda state: False)
    turns: list[dict] = []

    async def fake_run_chat(state, slot, message, **kwargs):
        turns.append(kwargs)

    monkeypatch.setattr(chat_handlers, "_run_chat", fake_run_chat)

    @web.middleware
    async def _caller(request: web.Request, handler):
        request["is_dashboard_user"] = dashboard_user
        return await handler(request)

    app = _make_app(state)
    app.middlewares.insert(0, _caller)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json={"slot": slot.key, "message": "hi"})
        assert resp.status == 200
        await asyncio.sleep(0)
    (kwargs,) = turns
    assert kwargs.get("_from_composer", False) is marked


async def _drained_turn(tmp_path, monkeypatch, queue: list[dict], *, linked: str) -> dict:
    """The ``_run_chat`` kwargs the drain starts the slot's queued *queue* with."""
    from unittest.mock import MagicMock

    state = _make_route_state(tmp_path)
    slot = state.get_or_create_slot("cron-job-1" if linked else "chat-1-test")
    slot.linked_session_key = linked
    slot._queue = queue
    monkeypatch.setattr("kiro_crew.dashboard.chat_delivery.start_queue_persist", lambda *a: None)
    captured: dict = {}

    def _stub_run_chat(_state, _slot, _prompt, **kwargs):
        captured.update(kwargs)

        async def _done():
            return None

        return _done()

    def _fake_spawn(_state, _slot, coro):
        coro.close()
        task = MagicMock()
        task.done.return_value = True
        return task

    monkeypatch.setattr(chat_runner, "_run_chat", _stub_run_chat)
    monkeypatch.setattr(chat_runner, "spawn_guarded_turn", _fake_spawn)
    assert await chat_runner._start_next_queued_turn(state, slot) is True
    return captured


@pytest.mark.asyncio
async def test_a_queued_composer_send_drains_as_typed_in_the_composer(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat_delivery import queue_for_next_turn

    state = _make_route_state(tmp_path)
    slot = state.get_or_create_slot("cron-job-1")
    monkeypatch.setattr("kiro_crew.dashboard.chat_delivery.start_queue_persist", lambda *a: None)
    queue_for_next_turn(state, slot, "write it", directive_user_origin=True, composer_send=True)
    kwargs = await _drained_turn(tmp_path, monkeypatch, list(slot._queue), linked="cron:job-1")
    assert kwargs.get("_from_composer") is True


@pytest.mark.asyncio
async def test_a_restored_composer_send_does_not_drain_as_typed_in_the_composer(
    tmp_path, monkeypatch
):
    """A cron tab drops a restored entry before it runs (its link was not part of the
    admission), so the drain is read on a dashboard tab, where it runs."""
    from kiro_crew.dashboard.chat_utils_injected_rows import COMPOSER_SEND_META
    from kiro_crew.dashboard.slot_queue_repository import (
        RESTORED_SEND_CHOSEN_KEY,
        sanitize_restored_queue,
    )

    restored = sanitize_restored_queue(
        [{"id": "q1", "content": "write it", "meta": {COMPOSER_SEND_META: True}}]
    )
    restored[0][RESTORED_SEND_CHOSEN_KEY] = True
    kwargs = await _drained_turn(tmp_path, monkeypatch, restored, linked="")
    assert "_from_composer" not in kwargs
