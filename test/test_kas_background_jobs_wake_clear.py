"""A person's own Trust clears a chat's job-wake mark (``_wake_foreign_wrote``).

The owner's Trust or YOLO pick on a chat, in its picker or on a card in its own
pane, clears that chat's mark. "Trust this worker" on the Crew card clears the
worker's mark only when the card's conductor is the worker's clean, verified creator.
A later foreign write marks the chat again.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew import crew_mode
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard.chat_handlers import api_chat_mode, api_chat_slot_approve
from kiro_crew.dashboard.deny_override import clear_wake_foreign, mark_wake_foreign
from kiro_crew.dashboard.state import SlotOrigin


@pytest.fixture(autouse=True)
def _clean(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setattr(crew_mode, "APPROVAL_ROUTING_LIVE", True)
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _floor_monkeypatch.setattr(crew_mode, "_known_roots", set())
    _floor_monkeypatch.setattr(crew_mode, "persisted_parents", lambda: {})
    _floor_monkeypatch.setattr(crew_mode, "_live_cfg", lambda: None)
    _floor_monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    _floor_monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)


@web.middleware
async def _owner(request: web.Request, handler):
    request["app"] = ""
    request["user"] = "local-app"
    return await handler(request)


def _wake_keeps_trust(slot) -> bool:
    return dash_bt.wake_follows_chat_mode(slot)


def _card(slot, request_id: str) -> None:
    fut = asyncio.get_running_loop().create_future()
    row = slot.append(
        "permission", "Shell", json.dumps({"request_id": request_id, "trust_grantable": "1"})
    )
    slot.register_approval(request_id, fut, row)


@asynccontextmanager
async def _crew(tmp_path):
    """A conductor ``root`` and its minted worker ``w``, both marked, and a client."""
    from kiro_crew.dashboard.handlers.crew_workers import api_crew_worker_approve

    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.owner_id = ""
    root = state.get_or_create_slot("root", origin=SlotOrigin.USER)
    root.agent = "kirocrew-conductor"
    worker = state.get_or_create_slot("w", origin=SlotOrigin.USER)
    worker.agent = "kirocrew-worker"
    worker._created_by = "root"
    worker._lineage_minted = True
    for slot in (root, worker):
        slot._others_wrote = True  # as a restore leaves a chat
        mark_wake_foreign(slot)
    app = web.Application(middlewares=[_owner])
    app["state"] = state
    app.router.add_post("/api/chat/mode", api_chat_mode)
    app.router.add_post("/api/chat/slots/{slot}/approve", api_chat_slot_approve)
    app.router.add_post(
        "/api/chat/slots/{slot}/crew-workers/{worker}/approve", api_crew_worker_approve
    )
    async with TestClient(TestServer(app)) as client:
        yield client, root, worker


async def _post(client, path: str, body: dict) -> None:
    resp = await client.post(path, json=body)
    assert resp.status == 200, await resp.text()


@pytest.mark.asyncio
async def test_the_owners_own_trust_pick_clears_the_chats_wake_mark(tmp_path):
    async with _crew(tmp_path) as (client, root, worker):
        await _post(client, "/api/chat/mode", {"mode": "trust", "slot": "root"})
        assert _wake_keeps_trust(root) is True
        # The deny-rule mark is not the wake's and stays.
        assert root._others_wrote is True
        # A Normal pick clears nothing.
        mark_wake_foreign(root)
        await _post(client, "/api/chat/mode", {"mode": "normal", "slot": "root"})
        assert root._wake_foreign_wrote is True
        # The owner's Trust on a card in the chat's own pane clears it too.
        _card(worker, "r1")
        await _post(client, "/api/chat/slots/w/approve", {"action": "trust", "request_id": "r1"})
        assert _wake_keeps_trust(worker) is True


@pytest.mark.asyncio
async def test_a_foreign_write_while_the_trust_pick_runs_keeps_the_mark(
    tmp_path, _floor_monkeypatch
):
    from kiro_crew.dashboard import mode_scope

    real = mode_scope.before_pick
    async with _crew(tmp_path) as (client, root, _worker):

        async def _a_third_chat_steers_first(*args, **kwargs):
            mark_wake_foreign(root)
            return await real(*args, **kwargs)

        _floor_monkeypatch.setattr(mode_scope, "before_pick", _a_third_chat_steers_first)
        await _post(client, "/api/chat/mode", {"mode": "trust", "slot": "root"})
        assert root._trust is True and _wake_keeps_trust(root) is False


@pytest.mark.asyncio
async def test_trust_this_worker_clears_its_mark_only_under_a_clean_creator(tmp_path):
    async with _crew(tmp_path) as (client, root, worker):
        card = "/api/chat/slots/root/crew-workers/w/approve"
        # A marked conductor cannot vouch: its card's Trust leaves the worker marked.
        _card(worker, "r1")
        await _post(client, card, {"action": "trust", "request_id": "r1"})
        assert worker._trust is True and _wake_keeps_trust(worker) is False
        # A clean conductor's card clears it.
        clear_wake_foreign(root)  # the owner's own pick on the conductor
        _card(worker, "r2")
        await _post(client, card, {"action": "trust", "request_id": "r2"})
        assert _wake_keeps_trust(worker) is True
        # A third chat's write marks it again.
        mark_wake_foreign(worker)
        assert _wake_keeps_trust(worker) is False


@pytest.mark.asyncio
async def test_trust_this_worker_under_a_restored_conductor_keeps_the_mark(
    tmp_path, _floor_monkeypatch
):
    """A restored conductor's send may leave a worker it minted clean, but its card
    cannot clear a mark a third chat already set on that worker."""
    from kiro_crew.dashboard import deny_override

    async with _crew(tmp_path) as (client, root, worker):
        # Marked only by the restore: no writer since the boot, on the owner's Trust.
        _floor_monkeypatch.setattr(deny_override, "_FOREIGN_SINCE_BOOT", {"w"})
        root._trust = True
        root._trust_owner_set = True
        assert dash_bt.creator_vouches(client.app["state"], worker, "root", restored_send=True)
        _card(worker, "r1")
        await _post(
            client,
            "/api/chat/slots/root/crew-workers/w/approve",
            {"action": "trust", "request_id": "r1"},
        )
        assert worker._trust is True and _wake_keeps_trust(worker) is False


@pytest.mark.asyncio
async def test_a_foreign_write_while_trust_this_worker_runs_keeps_the_mark(
    tmp_path, _floor_monkeypatch
):
    from kiro_crew.dashboard.handlers import crew_workers

    real = crew_workers._load_worker_window
    async with _crew(tmp_path) as (client, root, worker):
        clear_wake_foreign(root)  # the owner's own pick on the conductor

        async def _a_third_chat_steers_first(*args, **kwargs):
            mark_wake_foreign(worker)
            return await real(*args, **kwargs)

        _floor_monkeypatch.setattr(crew_workers, "_load_worker_window", _a_third_chat_steers_first)
        _card(worker, "r1")
        await _post(
            client,
            "/api/chat/slots/root/crew-workers/w/approve",
            {"action": "trust", "request_id": "r1"},
        )
        assert worker._trust is True and _wake_keeps_trust(worker) is False
