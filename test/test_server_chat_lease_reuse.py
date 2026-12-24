"""A server chat keeps one lease across its messages, and a sub-agent's borrows end with it.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, Runner pools, "A chat on a
runner pool" and "An agent borrows a pool runner".
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from kirocrew_server_pool_helpers import (
    LINUX,
    World,
    enroll_token,
    lease_secret,
    pool_of,
    world,
)

from kiro_crew.connected_servers import pool_client, runner_run
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.connected_servers.client import ServerRefused
from kiro_crew.kirocrew_server.pools import session_channel
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# -- the server keeps a chat's lease while the chat is used ---------------------------------


async def _active_lease(w: World) -> tuple[dict[str, Any], dict[str, Any]]:
    pool = await pool_of(w, everyone=True)
    token = await enroll_token(w, pool["id"])
    runner = await w.enroll(token["secret"], "linux-1", LINUX)
    status, body, _ = await w.ada.post(
        "/api/v1/leases", {"kind": "workspace", "pools": [pool["id"]]}
    )
    assert status == 201, body
    work = (await w.poll(runner["runner_token"]))["work"]
    await w.runner_call(
        "/runner/v1/report",
        runner["runner_token"],
        {"results": [{"id": i["id"], "ok": True} for i in work]},
    )
    return runner, {**body["lease"], "secret": lease_secret(body)}


def _prompt(request_id: int) -> str:
    return json.dumps(
        {
            "type": "acp",
            "session": "s-1",
            "harness": "claude",
            "msg": {"jsonrpc": "2.0", "id": request_id, "method": "session/prompt", "params": {}},
        }
    )


@pytest.mark.asyncio
async def test_a_prompt_on_an_attached_leg_takes_its_held_lease_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Every touch lands, so the refresh below is read without a wall-clock wait.
    monkeypatch.setattr(session_channel, "TOUCH_SECONDS", 0.0)
    async with world(tmp_path) as w:
        runner, lease = await _active_lease(w)
        status, body, _ = await w.ada.post("/api/v1/me/tokens", {"name": "test"})
        assert status == 201, body
        token = str(body.get("secret") or body.get("token"))
        host = await w.client.ws_connect(
            contract.HOST_PATH.format(lease_id=lease["id"]),
            headers={"Authorization": f"Bearer {runner['runner_token']}"},
        )
        client = await w.client.ws_connect(
            contract.CLIENT_PATH.format(lease_id=lease["id"]),
            headers={"Authorization": f"Bearer {token}", **lease["secret"]},
        )
        path = f"/api/v1/leases/{lease['id']}"
        # The chat sat idle: its lease was held while the chat's leg stayed attached.
        _s, body, _ = await w.ada.post(path + "/release", {})
        assert body["lease"]["state"] == "held"

        await client.send_str(_prompt(1))
        got = json.loads(
            (await asyncio.wait_for(host.receive(), timeout=FALLBACK_TIMEOUT_SECS)).data
        )
        assert got["msg"]["method"] == "session/prompt"
        _s, body, _ = await w.ada.get(path)
        # The same lease, active again, and no hold left to run out under the chat.
        assert body["lease"]["id"] == lease["id"]
        assert body["lease"]["state"] == "active" and not body["lease"].get("hold_until")
        assert "lease.resume" in [e.action for e in w.ctx.store.audit_entries()]

        # Activity on an active lease refreshes it, so it does not go idle under a turn.
        w.clock.now += 120
        await client.send_str(_prompt(2))
        await asyncio.wait_for(host.receive(), timeout=FALLBACK_TIMEOUT_SECS)
        stored = w.ctx.store.runner_lease(lease["id"])
        assert stored is not None and stored.last_active_at == w.clock.now
        await client.close()
        await host.close()


# -- a finished sub-agent gives back what it borrowed ------------------------------------------


@pytest.mark.asyncio
async def test_ending_a_chats_borrows_ends_only_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    key = "subagent:thread-1"
    mine = runner_run.label_for(key, {"os": "linux"}, "")
    also_mine = runner_run.label_for(key, {}, "p-1")
    other = runner_run.label_for("subagent:thread-2", {"os": "linux"}, "")
    leases = [
        {"id": "l-1", "kind": "aux", "label": mine, "state": "held"},
        {"id": "l-2", "kind": "aux", "label": also_mine, "state": "active"},
        {"id": "l-3", "kind": "aux", "label": other, "state": "held"},
        {"id": "l-4", "kind": "workspace", "label": mine, "state": "active"},
        {"id": "l-5", "kind": "aux", "label": mine, "state": "waiting"},
    ]
    monkeypatch.setattr(pool_client, "list_leases", AsyncMock(return_value=leases))
    ended: list[str] = []

    async def end(url: str, token: str, lease_id: str) -> None:
        if lease_id == "l-5":
            raise ServerRefused("gone", "already ended", status=409)
        ended.append(lease_id)

    monkeypatch.setattr(pool_client, "end_lease", end)
    count = await runner_run.end_chat_borrows("https://pcs.example", "pcs_pat_x", key)
    assert ended == ["l-1", "l-2"] and count == 2


@pytest.mark.asyncio
async def test_releasing_goes_to_every_signed_in_server_and_survives_one_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    servers = [
        ("Down", "https://down.example", "t-1"),
        ("Up", "https://up.example", "t-2"),
    ]
    monkeypatch.setattr(runner_run, "_signed_in_servers", lambda: servers)
    calls: list[str] = []

    async def end(url: str, token: str, session_key: str) -> int:
        calls.append(url)
        if url == "https://down.example":
            raise OSError("unreachable")
        return 3

    monkeypatch.setattr(runner_run, "end_chat_borrows", end)
    assert await runner_run.release_chat_borrows("subagent:t") == 3
    assert calls == ["https://down.example", "https://up.example"]
    assert await runner_run.release_chat_borrows("") == 0


@pytest.mark.asyncio
async def test_a_gateway_with_no_server_schedules_no_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.config import live

    release = AsyncMock(return_value=0)
    monkeypatch.setattr(runner_run, "release_chat_borrows", release)
    monkeypatch.setattr(live, "snapshot", lambda: None)
    runner_run.release_chat_borrows_soon("subagent:t")
    none = MagicMock()
    none.connected_servers.servers = ()
    monkeypatch.setattr(live, "snapshot", lambda: none)
    runner_run.release_chat_borrows_soon("subagent:t")
    assert not runner_run._RELEASING
    some = MagicMock()
    some.connected_servers.servers = ({"id": "ps-1"},)
    monkeypatch.setattr(live, "snapshot", lambda: some)
    runner_run.release_chat_borrows_soon("subagent:t")
    await asyncio.gather(*runner_run._RELEASING)
    release.assert_awaited_once_with("subagent:t")


def test_a_finished_thread_releases_its_borrows() -> None:
    """The run's teardown asks for the release (``subagent_manager.run_lifecycle``)."""
    import inspect

    from kiro_crew.subagent_manager import run_lifecycle

    assert "release_chat_borrows_soon(session_key)" in inspect.getsource(run_lifecycle)
