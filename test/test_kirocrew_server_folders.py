"""Shared folders: a folder on a runner pool that several people open together.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, "Shared folders".
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from kirocrew_server_helpers import Browser
from kirocrew_server_pool_helpers import (
    LINUX,
    World,
    default_group,
    enroll_token,
    pool_of,
    share_with,
    world,
)

from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until


async def _runner(w: World) -> tuple[dict[str, Any], dict[str, Any]]:
    pool = await pool_of(w, everyone=True)
    token = await enroll_token(w, pool["id"])
    runner = await w.enroll(token["secret"], "linux-1", LINUX)
    return pool, runner


async def _start(w: World, runner: dict[str, Any]) -> None:
    """The runner takes every lease placed on it."""
    work = (await w.poll(runner["runner_token"]))["work"]
    if work:
        await w.runner_call(
            "/runner/v1/report",
            runner["runner_token"],
            {"results": [{"id": i["id"], "ok": True} for i in work]},
        )


async def _bea(w: World) -> Browser:
    bea = Browser(w.client)
    await bea.dev_login("bea@corp.example", "Bea")
    return bea


async def _token(browser: Browser) -> str:
    status, body, _ = await browser.post("/api/v1/me/tokens", {"name": "test"})
    assert status == 201, body
    return str(body.get("secret") or body.get("token"))


async def _next(ws: Any) -> dict[str, Any]:
    msg = await asyncio.wait_for(ws.receive(), timeout=FALLBACK_TIMEOUT_SECS)
    return dict(json.loads(msg.data))


def _acp(session: str, msg: dict[str, Any], **extra: Any) -> str:
    return json.dumps({"type": "acp", "session": session, "harness": "claude", "msg": msg, **extra})


@pytest.mark.asyncio
async def test_a_folder_is_shared_and_only_its_owner_changes_who_with(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool, runner = await _runner(w)
        bea = await _bea(w)
        status, body, _ = await w.ada.post(
            "/api/v1/folders", {"name": "Launch site", "pool_id": pool["id"]}
        )
        assert status == 201, body
        folder = body["folder"]
        assert folder["mine"] and folder["can_manage"] and folder["shares"] == []
        assert folder["lease_id"] and folder["pool_name"] == "Build"
        await _start(w, runner)

        # Not shared yet: Bea sees nothing and cannot reach it.
        _s, listed, _ = await bea.get("/api/v1/folders")
        assert listed["folders"] == []
        status, _b, _ = await bea.get(f"/api/v1/folders/{folder['id']}")
        assert status == 404

        status, body, _ = await w.ada.request(
            "PUT",
            f"/api/v1/folders/{folder['id']}/shares",
            json_body={"shares": [{"type": "email", "id": "bea@corp.example"}]},
        )
        assert status == 200, body
        assert [s["name"] for s in body["folder"]["shares"]] == ["Bea"]

        _s, listed, _ = await bea.get("/api/v1/folders")
        (seen,) = listed["folders"]
        assert seen["name"] == "Launch site" and not seen["mine"] and not seen["can_manage"]
        assert "shares" not in seen and seen["owner"]["name"] == "Ada"
        # A teammate opens it but does not rename, share or delete it.
        status, body, _ = await bea.post(f"/api/v1/folders/{folder['id']}/open", {})
        assert status == 200, body
        status, _b, _ = await bea.request(
            "PATCH", f"/api/v1/folders/{folder['id']}", json_body={"name": "Mine now"}
        )
        assert status == 403
        status, _b, _ = await bea.request(
            "PUT", f"/api/v1/folders/{folder['id']}/shares", json_body={"shares": []}
        )
        assert status == 403
        status, _b, _ = await bea.request("DELETE", f"/api/v1/folders/{folder['id']}")
        assert status == 403

        # A share to an email nobody has signed in with is kept as that email, and
        # whoever later signs in with it verified is shared on the folder.
        status, body, _ = await w.ada.request(
            "PUT",
            f"/api/v1/folders/{folder['id']}/shares",
            json_body={"shares": [{"type": "email", "id": "Cy@Corp.example"}]},
        )
        assert status == 200, body
        assert body["folder"]["shares"] == [{"type": "email", "id": "cy@corp.example"}]
        cy = Browser(w.client)
        await cy.dev_login("cy@corp.example", "Cy")
        _s, listed, _ = await cy.get("/api/v1/folders")
        assert [f["id"] for f in listed["folders"]] == [folder["id"]]
        status, _b, _ = await cy.post(f"/api/v1/folders/{folder['id']}/open", {})
        assert status == 200
        # Bea is not named, so she is out.
        _s, listed, _ = await bea.get("/api/v1/folders")
        assert listed["folders"] == []

        # Text that is not an email is refused, not kept.
        status, body, _ = await w.ada.request(
            "PUT",
            f"/api/v1/folders/{folder['id']}/shares",
            json_body={"shares": [{"type": "email", "id": "nobody"}]},
        )
        assert status == 400 and body["error"]["code"] == "invalid_share"
    actions = [e.action for e in w.ctx.store.audit_entries()]
    assert {"folder.create", "folder.lease", "folder.share"} <= set(actions)


@pytest.mark.asyncio
async def test_whoever_may_open_a_folder_reads_its_lease_and_nobody_else(tmp_path: Path) -> None:
    # A teammate's client waits for the folder's lease to be placed before it
    # attaches (``folder_choices.prepare_folder_session``), so it reads the lease;
    # without that read a shared chat could never be continued by anyone but its owner.
    async with world(tmp_path) as w:
        pool, runner = await _runner(w)
        bea = await _bea(w)
        status, body, _ = await w.ada.post(
            "/api/v1/folders", {"name": "Launch site", "pool_id": pool["id"]}
        )
        assert status == 201, body
        folder = body["folder"]
        await _start(w, runner)
        lease_path = f"/api/v1/leases/{folder['lease_id']}"

        status, _b, _ = await bea.get(lease_path)
        assert status == 404

        status, body, _ = await w.ada.request(
            "PUT",
            f"/api/v1/folders/{folder['id']}/shares",
            json_body={"shares": [{"type": "email", "id": "bea@corp.example"}]},
        )
        assert status == 200, body
        status, body, _ = await bea.get(lease_path)
        assert status == 200, body
        assert body["lease"]["id"] == folder["lease_id"] and body["lease"]["state"] == "active"
        # Reading is all the share gives: the lease stays its owner's to change.
        status, _b, _ = await bea.post(f"{lease_path}/release", {})
        assert status == 404
        status, _b, _ = await bea.request("DELETE", lease_path)
        assert status == 404

        # A lease that is no folder's stays its owner's alone.
        status, body, _ = await w.ada.post(
            "/api/v1/leases", {"kind": "workspace", "pools": [pool["id"]]}
        )
        assert status in (200, 201), body
        status, _b, _ = await bea.get(f"/api/v1/leases/{body['lease']['id']}")
        assert status == 404


@pytest.mark.asyncio
async def test_a_refused_create_leaves_no_folder_behind(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool, _held = await _runner(w)
        await _bea(w)
        status, body, _ = await w.ada.post(
            "/api/v1/folders",
            {
                "name": "Launch site",
                "pool_id": pool["id"],
                "shares": [{"type": "email", "id": "nobody"}],
            },
        )
        assert status == 400 and body["error"]["code"] == "invalid_share"
        _s, listed, _ = await w.ada.get("/api/v1/folders")
        assert listed["folders"] == []
    assert "folder.create" not in {e.action for e in w.ctx.store.audit_entries()}


@pytest.mark.asyncio
async def test_a_folder_needs_a_pool_its_maker_may_use(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w)
        # No group shares it with Ada: only admins may use it.
        await share_with(w, (await default_group(w))["id"], everyone=False)
        status, body, _ = await w.ada.post("/api/v1/folders", {"name": "X", "pool_id": pool["id"]})
        assert status == 404 and body["error"]["code"] == "pool_not_found"
        assert w.ctx.store.all_folders() == []


@pytest.mark.asyncio
async def test_everyone_shared_attaches_but_only_to_the_folders_sessions(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool, runner = await _runner(w)
        bea = await _bea(w)
        _s, body, _ = await w.ada.post(
            "/api/v1/folders",
            {
                "name": "Site",
                "pool_id": pool["id"],
                "shares": [{"type": "email", "id": "bea@corp.example"}],
            },
        )
        folder = body["folder"]
        await _start(w, runner)
        status, body, _ = await bea.post(
            f"/api/v1/folders/{folder['id']}/sessions", {"title": "Fix the header"}
        )
        assert status == 201, body
        session = body["session"]
        assert session["id"].startswith("fs-") and session["created_by"]["name"] == "Bea"

        lease_id = folder["lease_id"]
        host = await w.client.ws_connect(
            contract.HOST_PATH.format(lease_id=lease_id),
            headers={
                "Authorization": f"Bearer {runner['runner_token']}",
                contract.RELAYS_HEADER: "1",
            },
        )
        bea_token = await _token(bea)
        client = await w.client.ws_connect(
            contract.CLIENT_PATH.format(lease_id=lease_id),
            headers={"Authorization": f"Bearer {bea_token}"},
        )
        # A session the folder does not list is refused before the host.
        await client.send_str(
            _acp("s-private", {"jsonrpc": "2.0", "id": 1, "method": "session/new"})
        )
        assert (await _next(client))["code"] == contract.CODE_BAD_FRAME
        prompt = {"jsonrpc": "2.0", "id": 2, "method": "session/prompt", "params": {}}
        await client.send_str(_acp(session["id"], prompt, mode="ask"))
        got = await _next(host)
        bea_id = w.ctx.store.members_by_email("bea@corp.example")[0].id
        assert got["session"] == session["id"] and got["member"] == bea_id
        # The prompt is counted in the folder's index, with who sent it.
        _s, listed, _ = await w.ada.get(f"/api/v1/folders/{folder['id']}/sessions")
        (row,) = listed["sessions"]
        assert row["turns"] == 1 and row["last_sender"]["name"] == "Bea"
        await client.close()

        # Unshared, Bea cannot attach again.
        await w.ada.request(
            "PUT", f"/api/v1/folders/{folder['id']}/shares", json_body={"shares": []}
        )
        async with w.client.get(
            contract.CLIENT_PATH.format(lease_id=lease_id),
            headers={"Authorization": f"Bearer {bea_token}"},
        ) as response:
            assert response.status == 404
        status, _b, _ = await bea.get(f"/api/v1/folders/{folder['id']}/sessions")
        assert status == 404
        await host.close()
    assert "folder.turn" in [e.action for e in w.ctx.store.audit_entries()]


async def _attached(w: World) -> tuple[dict[str, Any], str, Any, Any, Browser]:
    """A chat Ada shared with Bea: its folder, session key, host leg, Bea's leg, and Bea."""
    pool, runner = await _runner(w)
    bea = await _bea(w)
    _s, body, _ = await w.ada.post(
        "/api/v1/folders",
        {
            "name": "Plan",
            "pool_id": pool["id"],
            "kind": "session",
            "shares": [{"type": "email", "id": "bea@corp.example"}],
        },
    )
    folder = body["folder"]
    await _start(w, runner)
    host = await w.client.ws_connect(
        contract.HOST_PATH.format(lease_id=folder["lease_id"]),
        headers={"Authorization": f"Bearer {runner['runner_token']}", contract.RELAYS_HEADER: "1"},
    )
    client = await w.client.ws_connect(
        contract.CLIENT_PATH.format(lease_id=folder["lease_id"]),
        headers={"Authorization": f"Bearer {await _token(bea)}"},
    )
    await client.send_str(json.dumps({"type": "hello", "since": 0}))
    assert (await _next(host))["type"] == "hello"
    return folder, folder["session"]["id"], host, client, bea


_PROMPT = {"jsonrpc": "2.0", "id": 2, "method": "session/prompt", "params": {}}


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["removed", "stopped"])
async def test_whoever_loses_the_share_is_told_at_once_and_sees_no_more(
    tmp_path: Path, how: str
) -> None:
    async with world(tmp_path) as w:
        folder, key, host, client, _bea_browser = await _attached(w)
        path = f"/api/v1/folders/{folder['id']}"
        if how == "removed":
            await w.ada.request("PUT", path + "/shares", json_body={"shares": []})
        else:
            await w.ada.request("DELETE", path)
        # Told when the share ends, so a turn already waiting stops waiting.
        told = await _next(client)
        assert (told["code"], told["message"]) == (
            contract.CODE_NOT_SHARED,
            contract.NOT_SHARED_MESSAGE,
        )
        assert (await _next(host))["type"] == contract.TYPE_LEFT
        # What the agent says from now on is not theirs to read: the next frame they
        # get is the answer to their own message, not this one.
        update = {"type": "acp", "session": key, "seq": 1, "msg": {"method": "session/update"}}
        await host.send_str(json.dumps(update))
        await host.send_str(json.dumps({**update, "seq": 2}))
        await client.send_str(_acp(key, _PROMPT))
        assert (await _next(client))["code"] == contract.CODE_NOT_SHARED
        await client.send_str(json.dumps({"type": "hello", "since": 0}))
        assert (await _next(client))["code"] == contract.CODE_NOT_SHARED
        # Nothing they sent reached the runner or was counted as a turn.
        await client.close()
        assert (await _next(host))["type"] == contract.TYPE_LEFT
        assert "shared_session.turn" not in [e.action for e in w.ctx.store.audit_entries()]
        await host.close()


@pytest.mark.asyncio
async def test_a_member_disabled_while_attached_is_refused_on_their_next_message(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        _folder, key, host, client, _bea_browser = await _attached(w)
        bea_id = w.ctx.store.members_by_email("bea@corp.example")[0].id
        status, body, _ = await w.admin.request(
            "PATCH", f"/api/v1/admin/members/{bea_id}", json_body={"status": "disabled"}
        )
        assert status == 200, body
        await client.send_str(_acp(key, _PROMPT))
        assert (await _next(client))["code"] == contract.CODE_NOT_SHARED
        await client.close()
        await host.close()


@pytest.mark.asyncio
async def test_sharing_again_reconnects_a_leg_that_was_shut_out(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        folder, _key, host, client, _bea_browser = await _attached(w)
        path = f"/api/v1/folders/{folder['id']}/shares"
        await w.ada.request("PUT", path, json_body={"shares": []})
        assert (await _next(client))["code"] == contract.CODE_NOT_SHARED
        again = {"shares": [{"type": "email", "id": "bea@corp.example"}]}
        await w.ada.request("PUT", path, json_body=again)
        # Closed, so the client dials back in and is replayed what it missed.
        assert (await asyncio.wait_for(client.receive(), FALLBACK_TIMEOUT_SECS)).type.name in (
            "CLOSE",
            "CLOSED",
        )
        await host.close()


@pytest.mark.asyncio
async def test_a_message_to_an_ended_runner_says_so_and_not_that_sharing_ended(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        folder, key, host, client, _bea_browser = await _attached(w)
        await w.ada.request("DELETE", f"/api/v1/leases/{folder['lease_id']}")
        await client.send_str(_acp(key, _PROMPT))
        assert (await _next(client))["code"] == contract.CODE_NOT_RUNNING
        # Opened on a new lease, the folder is still shared with them.
        await w.ada.post(f"/api/v1/folders/{folder['id']}/open", {})
        await client.send_str(_acp(key, _PROMPT))
        assert (await _next(client))["code"] == contract.CODE_NOT_RUNNING
        await client.close()
        await host.close()


@pytest.mark.asyncio
async def test_opening_a_folder_whose_lease_ended_starts_a_new_one(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool, runner = await _runner(w)
        _s, body, _ = await w.ada.post("/api/v1/folders", {"name": "Site", "pool_id": pool["id"]})
        folder = body["folder"]
        await _start(w, runner)
        status, _b, _ = await w.ada.request("DELETE", f"/api/v1/leases/{folder['lease_id']}")
        assert status == 204
        status, body, _ = await w.ada.post(f"/api/v1/folders/{folder['id']}/open", {})
        assert status == 200, body
        new_lease = body["folder"]["lease_id"]
        assert new_lease not in (None, folder["lease_id"])

        # Deleting the folder ends its lease with it.
        status, body, _ = await w.ada.request("DELETE", f"/api/v1/folders/{folder['id']}")
        assert status == 204
        lease = w.ctx.store.runner_lease(new_lease)
        assert lease is not None and not lease.live
        _s, listed, _ = await w.ada.get("/api/v1/folders")
        assert listed["folders"] == []


# -- joining one conversation on the runner's session host ---------------------------------

_FAKE_HARNESS = r"""
import json, sys

def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()

made = 0
for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1}})
    elif method == "session/new":
        made += 1
        send({"id": msg["id"], "result": {"sessionId": "acp-%d" % made}})
"""


@pytest.mark.asyncio
async def test_a_second_member_joins_the_conversation_the_host_holds(tmp_path: Path) -> None:
    import aiohttp

    from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
    from kiro_crew.kirocrew_server.sandboxes.session_host import SessionHost

    script = tmp_path / "fake_harness.py"
    script.write_text(_FAKE_HARNESS, encoding="utf-8")
    async with world(tmp_path) as w:
        pool, runner = await _runner(w)
        bea = await _bea(w)
        _s, body, _ = await w.ada.post(
            "/api/v1/folders",
            {
                "name": "Site",
                "pool_id": pool["id"],
                "shares": [{"type": "email", "id": "bea@corp.example"}],
            },
        )
        folder = body["folder"]
        await _start(w, runner)
        _s, body, _ = await w.ada.post(f"/api/v1/folders/{folder['id']}/sessions", {})
        key = body["session"]["id"]
        work = tmp_path / "lease"
        work.mkdir()
        url = str(w.client.make_url(contract.HOST_PATH.format(lease_id=folder["lease_id"])))
        host = SessionHost(
            folder["lease_id"],
            LeaseShell(folder["lease_id"], work),
            "ws" + url[4:],
            lambda: str(runner["runner_token"]),
            argv_for=lambda _h: [sys.executable, "-I", str(script)],
        )
        path = contract.CLIENT_PATH.format(lease_id=folder["lease_id"])
        async with aiohttp.ClientSession() as http:
            host.start(http)
            try:
                await async_wait_until(lambda: host.ws is not None)
                answers = []
                for browser in (w.ada, bea):
                    token = await _token(browser)
                    ws = await w.client.ws_connect(
                        path, headers={"Authorization": f"Bearer {token}"}
                    )
                    await ws.send_str(json.dumps({"type": "hello", "since": 0}))
                    await ws.send_str(
                        _acp(key, {"jsonrpc": "2.0", "id": 7, "method": "session/new"}, join=True)
                    )
                    while True:
                        frame = await _next(ws)
                        if frame.get("msg", {}).get("id") == 7:
                            answers.append(frame["msg"]["result"]["sessionId"])
                            break
                    await ws.close()
            finally:
                await host.stop()
        # Bea joined Ada's conversation rather than starting a second one.
        assert answers == ["acp-1", "acp-1"]


@pytest.mark.asyncio
async def test_a_shared_session_is_its_own_kind_and_holds_one_chat(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool, _held = await _runner(w)
        bea = await _bea(w)
        status, body, _ = await w.ada.post(
            "/api/v1/folders",
            {
                "name": "Plan the launch",
                "pool_id": pool["id"],
                "kind": "session",
                "shares": [{"type": "email", "id": "bea@corp.example"}],
            },
        )
        assert status == 201, body
        shared = body["folder"]
        assert shared["kind"] == "session"
        assert shared["session"]["title"] == "Plan the launch"
        assert shared["session"]["folder_id"] == shared["id"]
        _s, leases, _ = await w.ada.get("/api/v1/leases")
        assert [r["label"] for r in leases["leases"]] == ["Session Plan the launch"]

        # Whoever it is shared with sees the chat itself, and cannot add another.
        _s, listed, _ = await bea.get("/api/v1/folders")
        assert [(f["kind"], f["session"]["id"]) for f in listed["folders"]] == [
            ("session", shared["session"]["id"])
        ]
        path = f"/api/v1/folders/{shared['id']}"
        status, body, _ = await bea.post(f"{path}/sessions", {"title": "Another"})
        assert status == 409 and body["error"]["code"] == "one_session"
        status, body, _ = await bea.request(
            "PATCH", f"{path}/sessions/{shared['session']['id']}", json_body={"title": "X"}
        )
        assert status == 409 and body["error"]["code"] == "one_session"

        # One name: renaming it renames its chat.
        status, body, _ = await w.ada.request("PATCH", path, json_body={"name": "Launch"})
        assert status == 200 and body["folder"]["session"]["title"] == "Launch"

        status, body, _ = await bea.post(
            f"{path}/sessions/{shared['session']['id']}/entries",
            {"entries": [{"role": "user", "text": "Hi"}]},
        )
        assert status == 201, body
        status, _b, _ = await w.ada.request("DELETE", path)
        assert status == 204
        # A plain folder stays one.
        status, body, _ = await w.ada.post(
            "/api/v1/folders", {"name": "Site", "pool_id": pool["id"]}
        )
        assert status == 201 and body["folder"]["kind"] == "folder"
        assert body["folder"]["session"] is None
        actions = {e.action for e in w.ctx.store.audit_entries() if e.target == shared["id"]}
    assert actions == {
        f"shared_session.{v}" for v in ("create", "lease", "rename", "turn", "delete")
    }
