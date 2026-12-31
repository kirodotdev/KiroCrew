"""The goal popover's exact requests against a loop on the quiet-time schedule.

Each request is the one ``website/src/components/AutoNudgePopover.tsx`` sends (open, pause,
resume, edit with the fingerprint, Run now, Clear), over the real ``/api/autonudge`` routes
and a real ``AutoNudgeService`` whose bridge holds a real loop job. Each answer is held to
the answer an old plain loop gets for the same request: the same keys, codes and statuses,
so the popover needs no change. Fixtures are ``test_quiet_loops.py``'s.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import test_quiet_loops as quiet
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_quiet_loops import CHAT, HOUR, Chat, Host, _started

from kiro_crew import autonudge_authz as authz
from kiro_crew.autonudge import AutoNudgeService, join_loop_jobs
from kiro_crew.dashboard.handlers import autonudge as handler

key, home, host, chat = quiet.key, quiet.home, quiet.host, quiet.chat
SLOT = CHAT.tab
OLD_SLOT = "chat-2-456"


def _owner():
    @web.middleware
    async def middleware(request, handler):
        request["user"], request["app"] = "local-app", ""
        return await handler(request)

    return middleware


def _app(slot: Any) -> web.Application:
    app = web.Application(middlewares=[_owner()])
    state = MagicMock()
    state.owner_id = ""
    tab = MagicMock(workspace="default", memory_mode="persistent", mode="chat", running=False)
    state._slots = {SLOT: tab, OLD_SLOT: tab}
    state.get_slot = MagicMock(return_value=slot)
    app["state"] = state
    app.router.add_get("/api/autonudge", handler.api_autonudge_list)
    app.router.add_get("/api/autonudge/slot/{slot_key}", handler.api_autonudge_get)
    app.router.add_patch("/api/autonudge/{loop_id}", handler.api_autonudge_update)
    app.router.add_delete("/api/autonudge/{loop_id}", handler.api_autonudge_delete)
    app.router.add_post("/api/autonudge/{loop_id}/fire", handler.api_autonudge_fire)
    return app


@pytest.fixture
def quiet_sel(monkeypatch: pytest.MonkeyPatch) -> None:
    sink = SimpleNamespace(
        log_tool_invocation=lambda **_kw: None, log_api_access=lambda **_kw: None
    )
    monkeypatch.setattr(authz, "sel", lambda: sink)
    monkeypatch.setattr(handler, "sel", lambda: sink)


async def _setup(home: Path, monkeypatch: pytest.MonkeyPatch, slot: Any = None):
    wakes = await _started()
    svc = AutoNudgeService(base_dir=home / "nudges")
    join_loop_jobs(svc, lambda: wakes)
    monkeypatch.setattr(handler, "_autonudge_get", lambda: svc)
    made = await wakes.loops.add(CHAT, "check the build", HOUR, follows=True, max_cycles=5)
    old = await svc.add(slot_key=OLD_SLOT, message="check the build", idle_secs=HOUR)
    client = TestClient(TestServer(_app(slot or MagicMock(running=False))))
    await client.start_server()
    return wakes, svc, str(made["id"]), str(made["loop_id"]), old.id, client


async def _both(client: TestClient, method: str, new: str, old: str, **kw: Any):
    """The same request for the loop job and for the old loop: ``(status, body)`` each."""
    out = []
    for target in (new, old):
        resp = await client.request(method, target, **kw)
        body = await resp.json() if resp.content_type == "application/json" else None
        out.append((resp.status, body))
    return out


def _keys(body: dict) -> set[str]:
    return set(body["loop"])


@pytest.mark.asyncio
async def test_open_reads_it_as_the_popover_reads_an_old_loop(
    key: None, home: Path, host: Host, chat: Chat, quiet_sel: None, monkeypatch
) -> None:
    """GET slot and GET list: one plain row for the slot, the same keys as an old one's,
    with a goal token, no ``monitor`` key and ``gate`` false."""
    wakes, svc, _job, loop_id, old_id, client = await _setup(home, monkeypatch)
    try:
        new, old = await _both(
            client, "GET", f"/api/autonudge/slot/{SLOT}", f"/api/autonudge/slot/{OLD_SLOT}"
        )
        assert new[0] == old[0] == 200
        assert _keys(new[1]) == _keys(old[1])
        row = new[1]["loop"]
        assert row["id"] == loop_id and row["slot_key"] == SLOT and row["gate"] is False
        assert "monitor" not in row and row["goal_token"] and row["max_cycles"] == 5
        listed = await (await client.get("/api/autonudge")).json()
        ids = [loop["id"] for loop in listed["loops"]]
        assert sorted(ids) == sorted([loop_id, old_id])
        assert handler._autonudge_loop_reading(svc.get_by_slot(SLOT)).keys() == (
            handler._autonudge_loop_reading(svc.get_by_slot(OLD_SLOT)).keys()
        )
    finally:
        await client.close()
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_pause_resume_and_edit_answer_as_for_an_old_loop(
    key: None, home: Path, host: Host, chat: Chat, quiet_sel: None, monkeypatch
) -> None:
    wakes, svc, job_id, loop_id, old_id, client = await _setup(home, monkeypatch)
    try:
        urls = (f"/api/autonudge/{loop_id}", f"/api/autonudge/{old_id}")
        paused = await _both(client, "PATCH", *urls, json={"active": False})
        for status, body in paused:
            assert status == 200 and body["loop"]["active"] is False
            assert body["loop"]["stopped_reason"] == "manual"
        assert _keys(paused[0][1]) == _keys(paused[1][1])
        resumed = await _both(client, "PATCH", *urls, json={"active": True})
        for status, body in resumed:
            assert status == 200 and body["loop"]["active"] is True
            assert body["loop"]["stopped_reason"] == ""
        stale = await _both(
            client, "PATCH", *urls, json={"message": "x", "expect_fingerprint": "stale"}
        )
        assert [(s, b["code"]) for s, b in stale] == [(409, "goal_stale_baseline")] * 2
        token = resumed[0][1]["loop"]["goal_token"]
        resp = await client.patch(
            urls[0], json={"message": "check the tests", "expect_fingerprint": token}
        )
        body = await resp.json()
        assert resp.status == 200 and body["loop"]["message"] == "check the tests"
        assert wakes.loops.job(job_id).message == "check the tests"
    finally:
        await client.close()
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_run_now_and_clear_answer_as_for_an_old_loop(
    key: None, home: Path, host: Host, chat: Chat, quiet_sel: None, monkeypatch
) -> None:
    wakes, svc, job_id, loop_id, old_id, client = await _setup(home, monkeypatch)
    try:
        resp = await client.post(f"/api/autonudge/{loop_id}/fire")
        body = await resp.json()
        assert resp.status == 200 and body["ok"] is True and body["loop"]["id"] == loop_id
        cleared = await _both(
            client,
            "DELETE",
            f"/api/autonudge/{loop_id}?intent=clear",
            f"/api/autonudge/{old_id}?intent=clear",
        )
        assert cleared == [(200, {"ok": True})] * 2
        assert wakes.loops.jobs_of(CHAT) == []
        missing = await _both(
            client, "POST", f"/api/autonudge/{loop_id}/fire", f"/api/autonudge/{old_id}/fire"
        )
        assert [(s, b["code"]) for s, b in missing] == [(404, "autonudge_not_found")] * 2
    finally:
        await client.close()
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_run_now_in_a_busy_chat_is_refused_as_for_an_old_loop(
    key: None, home: Path, host: Host, chat: Chat, quiet_sel: None, monkeypatch
) -> None:
    wakes, svc, _job, loop_id, old_id, client = await _setup(
        home, monkeypatch, slot=MagicMock(running=True)
    )
    try:
        busy = await _both(
            client, "POST", f"/api/autonudge/{loop_id}/fire", f"/api/autonudge/{old_id}/fire"
        )
        assert [(s, b["code"]) for s, b in busy] == [(409, "session_busy")] * 2
    finally:
        await client.close()
        svc.stop()
        await wakes.stop()
