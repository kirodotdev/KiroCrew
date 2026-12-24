"""An admin disables a member: what runs for them stops, and what they stored goes later.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, "Disabling a member".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from kirocrew_server_pool_helpers import LINUX, World, enroll_token, pool_of, world
from test_kirocrew_server_folder_two_people import _Chat, chat  # noqa: F401
from test_kirocrew_server_lease_faults import _chat
from test_kirocrew_server_runner_sessions import _active_lease, _ada_token, _next

from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.kirocrew_server.pools.disabled_members import ACTION_LEASE_STOP
from kiro_crew.kirocrew_server.sandboxes.runner_agent import RunnerAgent
from kiro_crew.kirocrew_server.store import Member
from kiro_crew.kirocrew_server.store_disabled_members import KEPT_SECONDS
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import async_wait_until


def _member(w: World, name: str) -> Member:
    return w.ctx.store.members_by_email(f"{name}@corp.example")[0]


async def _set(w: World, name: str, status: str) -> None:
    code, body, _ = await w.admin.request(
        "PATCH", f"/api/v1/admin/members/{_member(w, name).id}", json_body={"status": status}
    )
    assert code == 200, body


def _stops(w: World) -> list[Any]:
    return w.ctx.store._all("SELECT * FROM runner_work WHERE action = ?", (ACTION_LEASE_STOP,))


async def _store_sign_in(w: World) -> None:
    status, body, _ = await w.ada.request(
        "PUT", "/api/v1/me/harness-sign-ins/claude", json_body={"env": {"ANTHROPIC_API_KEY": "k"}}
    )
    assert status == 200, body
    secret = {"name": "Git", "kind": "github", "fields": {"token": github_classic()}}
    status, body, _ = await w.ada.post("/api/v1/me/secrets", secret)
    assert status == 201, body


def _stored(w: World) -> tuple[int, int]:
    counts = [
        len(w.ctx.store._all(f"SELECT 1 FROM {table}"))
        for table in ("member_harness_sign_ins", "member_secrets")
    ]
    return counts[0], counts[1]


@pytest.mark.asyncio
async def test_their_lease_is_stopped_once_and_held_with_its_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cleared: list[str] = []
    clear = RunnerAgent._clear

    async def _clear(self: RunnerAgent, lease_id: str) -> None:
        cleared.append(lease_id)
        await clear(self, lease_id)

    monkeypatch.setattr(RunnerAgent, "_clear", _clear)
    async with world(tmp_path) as w, aiohttp.ClientSession() as http:
        mine = await _chat(w, tmp_path, http)
        await _set(w, "ada", "disabled")
        w.leases.sweep()
        assert mine.lease.state == "held"
        assert mine.lease.hold_until == pytest.approx(w.clock.now + 600, abs=5)
        await mine.cycle()
        w.leases.sweep()
        assert len(_stops(w)) == 1 and cleared == [mine.id]
        assert mine.notes.read_text(encoding="utf-8") == "keep me"

        # Enabled again within the hold, they go on from there; disabled again, it stops again.
        await _set(w, "ada", "active")
        await w.ada.dev_login("ada@corp.example", "Ada")
        await mine.resume()
        assert mine.lease.state == "active"
        w.clock.now += 1
        await _set(w, "ada", "disabled")
        w.leases.sweep()
        await mine.cycle()
        assert cleared == [mine.id, mine.id]


@pytest.mark.asyncio
async def test_a_lease_still_in_line_leaves_it(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        await w.enroll(token["secret"], "linux-1", LINUX, capacity=1)
        asked = {"kind": "workspace", "pools": [pool["id"]]}
        status, body, _ = await w.admin.post("/api/v1/leases", asked)
        assert status == 201, body
        status, body, _ = await w.ada.post("/api/v1/leases", asked)
        assert status == 201, body
        lease_id = body["lease"]["id"]
        waiting = w.ctx.store.runner_lease(lease_id)
        assert waiting is not None and waiting.state == "waiting"
        await _set(w, "ada", "disabled")
        w.leases.sweep()
        lease = w.ctx.store.runner_lease(lease_id)
        assert lease is not None and lease.state == "ended"
        assert not _stops(w)


@pytest.mark.asyncio
async def test_a_saved_lease_in_line_keeps_its_snapshot(tmp_path: Path) -> None:
    async with world(tmp_path) as w, aiohttp.ClientSession() as http:
        mine = await _chat(w, tmp_path, http)
        await mine.save()
        assert mine.lease.state == "parked"
        w.ctx.store.set_runner_draining(w.ctx.store.runners()[0].id, True)
        await mine.resume()
        assert mine.lease.state == "waiting"
        await _set(w, "ada", "disabled")
        w.leases.sweep()
        assert mine.lease.state == "parked" and mine.lease.snapshot_id


@pytest.mark.asyncio
async def test_an_open_connection_of_theirs_reaches_no_agent(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        runner, lease = await _active_lease(w)
        token = await _ada_token(w)
        host = await w.client.ws_connect(
            contract.HOST_PATH.format(lease_id=lease["id"]),
            headers={
                "Authorization": f"Bearer {runner['runner_token']}",
                contract.RELAYS_HEADER: "1",
            },
        )
        client = await w.client.ws_connect(
            contract.CLIENT_PATH.format(lease_id=lease["id"]),
            headers={"Authorization": f"Bearer {token}", **lease["secret"]},
        )

        def prompt(number: int) -> dict[str, Any]:
            msg = {"jsonrpc": "2.0", "id": number, "method": "session/prompt", "params": {}}
            return {"type": "acp", "session": "s-1", "harness": "claude", "msg": msg}

        await client.send_json(prompt(1))
        assert (await _next(host))["msg"]["id"] == 1
        # Told at once, and again for what they send after it.
        await _set(w, "ada", "disabled")
        assert (await _next(host))["type"] == contract.TYPE_LEFT
        assert (await _next(client))["code"] == contract.CODE_NOT_SHARED
        await client.send_json(prompt(2))
        assert (await _next(client))["code"] == contract.CODE_NOT_SHARED
        # Nothing but this reached the host since.
        channel = w.leases.sessions
        await channel._host_left(channel._leases[lease["id"]], "k-mark")
        assert (await _next(host)) == {"type": contract.TYPE_LEFT, "client": "k-mark"}


@pytest.mark.asyncio
async def test_a_shared_folder_goes_on_for_the_others(chat: _Chat) -> None:  # noqa: F811
    w = chat.w
    ada, bea = chat.computer("ada"), chat.computer("bea")
    await ada.open()
    await bea.open()
    await bea.say("one")
    [session] = chat.host.sessions.values()
    theirs = session.proc
    assert theirs is not None and theirs.returncode is None
    bea.prompt("slow two")
    await async_wait_until(lambda: "wait:" in bea.heard())

    await _set(w, "bea", "disabled")
    w.leases.sweep()
    lease = w.ctx.store.runner_lease(chat.lease)
    assert lease is not None and lease.state == "active"
    [stop] = _stops(w)
    assert json.loads(stop["payload_json"])["alone"] is False
    await chat.host.stop_member(_member(w, "bea").id)
    assert theirs.returncode is not None
    assert session.env == {} and not session.queue

    await ada.say("three")
    assert "re:three" in ada.heard()


@pytest.mark.asyncio
async def test_stored_sign_ins_and_secrets_go_after_the_days_and_not_before(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        await _store_sign_in(w)
        store = w.ctx.store
        await _set(w, "ada", "disabled")
        w.pass_time(KEPT_SECONDS - 60)
        assert store.forget_disabled_members() == [] and _stored(w) == (1, 1)
        # Enabled in time, they keep them, however long ago that was.
        await _set(w, "ada", "active")
        w.pass_time(KEPT_SECONDS * 2)
        assert store.forget_disabled_members() == [] and _stored(w) == (1, 1)

        await _set(w, "ada", "disabled")
        assert store.forget_disabled_members() == []
        w.pass_time(KEPT_SECONDS + 1)
        assert store.forget_disabled_members() == [_member(w, "ada").id]
        assert _stored(w) == (0, 0)
