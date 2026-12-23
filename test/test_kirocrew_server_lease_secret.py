"""A lease's secret (``pcs_lx_``): the server checks it, the gateway keeps and sends it.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, Runner pools, "A lease's secret".
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from aiohttp import WSMsgType
from kirocrew_server_helpers import Browser
from kirocrew_server_pool_helpers import (
    LINUX,
    World,
    enroll_token,
    lease_secret,
    pool_of,
    world,
)

from kiro_crew.connected_servers import (
    lease_secrets,
    pool_client,
    runner_run,
    runner_session,
    session_host_contract,
    store,
)
from kiro_crew.connected_servers.lease_secret_contract import (
    CODE_SECRET_REQUIRED,
    LEASE_SECRET_HEADER,
)
from kiro_crew.session_environment import SessionEnvironmentUnavailable
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

URL = "https://crews.example"


async def _token(browser: Browser) -> str:
    status, body, _ = await browser.post("/api/v1/me/tokens", {"name": "gateway"})
    assert status == 201, body
    return str(body["secret"])


async def _place(w: World, runner_token: str) -> None:
    work = (await w.poll(runner_token))["work"]
    await w.runner_call(
        "/runner/v1/report", runner_token, {"results": [{"id": i["id"], "ok": True} for i in work]}
    )


async def _asked(w: World, kind: str = "workspace") -> dict[str, Any]:
    """Ada's active lease, as its request answered it."""
    pool = await pool_of(w, everyone=True, hold={"minutes": 30})
    enroll = await enroll_token(w, pool["id"])
    runner = await w.enroll(enroll["secret"], "linux-1", LINUX)
    status, body, _ = await w.ada.post("/api/v1/leases", {"kind": kind, "pools": [pool["id"]]})
    assert status == 201, body
    await _place(w, runner["runner_token"])
    return dict(body)


# -- the server ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_working_in_a_lease_takes_its_own_secret(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        asked = await _asked(w)
        lease, secret = asked["lease"], lease_secret(asked)
        assert lease["needs_secret"] is True and "exec_digest" not in lease
        other = w.ctx.store.create_lease(
            kind="workspace",
            owner_id=lease["owner_id"],
            pools=tuple(lease["pools"]),
            requires={},
            class_key="any",
            exec_secret="pcs_lx_other",
        )
        assert other.needs_secret
        base = f"/api/v1/leases/{lease['id']}"
        ran = {"command": "true", "wait_seconds": 0}
        status, made, _ = await w.ada.post(base + "/exec", ran, headers=secret)
        assert status == 202, made
        exec_id = made["exec"]["id"]
        calls: list[tuple[str, str, Any]] = [
            ("POST", base + "/exec", ran),
            ("GET", f"{base}/exec/{exec_id}", None),
            ("GET", f"{base}/exec/{exec_id}/collected", None),
            ("POST", base + "/uploads", None),
        ]
        # The owner without the secret, with a wrong one, and with another lease's.
        for shown in ({}, {LEASE_SECRET_HEADER: "nope"}, {LEASE_SECRET_HEADER: "pcs_lx_other"}):
            for method, path, sent in calls:
                status, body, _ = await w.ada.request(method, path, json_body=sent, headers=shown)
                assert status == 403, (method, path, shown, body)
                assert body["error"]["code"] == CODE_SECRET_REQUIRED
        # The secret is no pass for anyone else: an admin still finds nothing there.
        for method, path, sent in calls:
            status, body, _ = await w.admin.request(method, path, json_body=sent, headers=secret)
            assert status == 404, (method, path, body)
        # Only the one command that showed the secret was ever queued.
        assert [e.action for e in w.ctx.store.audit_entries()].count("lease.exec") == 1


@pytest.mark.asyncio
async def test_seeing_and_ending_a_lease_takes_no_secret(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        lease = (await _asked(w))["lease"]
        path = f"/api/v1/leases/{lease['id']}"
        for browser in (w.ada, w.admin):
            status, body, _ = await browser.get(path)
            assert status == 200 and body["lease"]["needs_secret"] is True
        status, body, _ = await w.ada.post(path + "/release", {})
        assert status == 200 and body["lease"]["state"] == "held"
        status, body, _ = await w.ada.post(path + "/resume", {})
        assert status == 200 and body["lease"]["state"] == "active"
        status, _b, _ = await w.admin.request("DELETE", path)
        assert status == 204


@pytest.mark.asyncio
async def test_a_socket_without_the_secret_is_told_so_and_closed(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        asked = await _asked(w)
        lease_id = asked["lease"]["id"]
        # Held: a refused socket must not take the runner back either.
        await w.ada.post(f"/api/v1/leases/{lease_id}/release", {})
        token = await _token(w.ada)
        for shown in ({}, {LEASE_SECRET_HEADER: "pcs_lx_wrong"}):
            ws = await w.client.ws_connect(
                session_host_contract.CLIENT_PATH.format(lease_id=lease_id),
                headers={"Authorization": f"Bearer {token}", **shown},
            )
            frame = json.loads((await asyncio.wait_for(ws.receive(), FALLBACK_TIMEOUT_SECS)).data)
            assert frame["code"] == CODE_SECRET_REQUIRED and frame["message"]
            assert (await asyncio.wait_for(ws.receive(), FALLBACK_TIMEOUT_SECS)).type in (
                WSMsgType.CLOSE,
                WSMsgType.CLOSED,
            )
        stored = w.ctx.store.runner_lease(lease_id)
        assert stored is not None and stored.state == "held"
        actions = {e.action for e in w.ctx.store.audit_entries()}
        assert not actions & {"lease.session_attach", "lease.stream", "lease.resume"}


@pytest.mark.asyncio
async def test_a_shared_folders_lease_keeps_the_folders_own_rule(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        enroll = await enroll_token(w, pool["id"])
        await w.enroll(enroll["secret"], "linux-1", LINUX)
        status, body, _ = await w.ada.post(
            "/api/v1/folders", {"name": "Site", "pool_id": pool["id"]}
        )
        assert status == 201, body
        lease = w.ctx.store.runner_lease(body["folder"]["lease_id"])
        assert lease is not None and not lease.needs_secret


# -- the gateway ---------------------------------------------------------------------------


def test_secrets_are_kept_per_server_and_dropped_with_the_lease(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lease_secrets.remember(URL, "l-1", "pcs_lx_one")
    lease_secrets.remember(URL, "l-2", "pcs_lx_two")
    assert lease_secrets.recall(URL, "l-1") == "pcs_lx_one"
    assert lease_secrets.recall("https://other.example", "l-1") == ""
    lease_secrets.forget(URL, "l-1")
    lease_secrets.forget(URL, "l-gone")
    assert lease_secrets.recall(URL, "l-1") == ""
    assert lease_secrets.recall(URL, "l-2") == "pcs_lx_two"
    # The oldest go first once the entry is full.
    monkeypatch.setattr(lease_secrets, "MAX_SECRETS", 2)
    lease_secrets.remember(URL, "l-3", "pcs_lx_three")
    lease_secrets.remember(URL, "l-4", "pcs_lx_four")
    assert [lease_secrets.recall(URL, i) for i in ("l-2", "l-3", "l-4")] == [
        "",
        "pcs_lx_three",
        "pcs_lx_four",
    ]


@pytest.mark.asyncio
async def test_the_gateway_works_in_the_lease_it_asked_for_and_no_other_does(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        enroll = await enroll_token(w, pool["id"])
        runner = await w.enroll(enroll["secret"], "linux-1", LINUX)
        url = str(w.client.make_url("")).rstrip("/")
        token = await _token(w.ada)
        lease = await pool_client.request_lease(url, token, {"kind": "aux", "pools": [pool["id"]]})
        assert "exec_secret" not in lease
        await _place(w, runner["runner_token"])
        ran = {"command": "true", "wait_seconds": 0}
        found = await pool_client.run(url, token, lease["id"], ran)
        assert (await pool_client.wait_exec(url, token, lease["id"], found["id"], 0))["id"] == (
            found["id"]
        )
        assert (await pool_client.upload(url, token, lease["id"], b"x")).startswith("u-")
        kept = lease_secrets.recall(url, lease["id"])
        # The same person's token on a computer that never held the secret.
        lease_secrets.forget(url, lease["id"])
        with pytest.raises(pool_client.ServerRefused) as refused:
            await pool_client.run(url, token, lease["id"], ran)
        assert refused.value.status == 403
        lease_secrets.remember(url, lease["id"], kept)
        await pool_client.end_lease(url, token, lease["id"])
        assert lease_secrets.recall(url, lease["id"]) == ""


@pytest.mark.asyncio
async def test_a_runner_is_given_back_when_its_secret_cannot_be_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_a: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(lease_secrets, "remember", full)
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True, autoscale={"min": 0, "max": 2})
        url = str(w.client.make_url("")).rstrip("/")
        token = await _token(w.ada)
        with pytest.raises(OSError):
            await pool_client.request_lease(url, token, {"kind": "aux", "pools": [pool["id"]]})
        assert await pool_client.list_leases(url, token) == []


@pytest.mark.asyncio
async def test_a_step_skips_a_held_runner_it_has_no_secret_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = [
        {"id": "l-theirs", "kind": "aux", "label": "mine", "needs_secret": True},
        {"id": "l-mine", "kind": "aux", "label": "mine", "needs_secret": True},
    ]
    lease_secrets.remember(URL, "l-mine", "pcs_lx_mine")

    async def leases(*_a: object) -> list[dict[str, Any]]:
        return held

    async def change(_u: str, _t: str, lease_id: str, action: str) -> dict[str, Any]:
        return {"id": lease_id, "action": action}

    monkeypatch.setattr(pool_client, "list_leases", leases)
    monkeypatch.setattr(pool_client, "change_lease", change)
    request = runner_run.RunRequest(command="true")
    job = runner_run._Run(URL, "pcs_pat_x", request, "mine", lambda: 0.0, asyncio.sleep)
    assert await job._held() == {"id": "l-mine", "action": "resume"}


class _Choices:
    def placement(self, _owner_key: str) -> dict[str, str]:
        return {"lease": "l-1"}


@pytest.mark.asyncio
async def test_a_chat_attaches_with_its_leases_secret_or_says_why_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = {"id": "ps-0123456789ab", "url": URL, "name": "Corp"}

    async def token(_server_id: str) -> str:
        return "pcs_pat_x"

    async def lease(*_a: object) -> dict[str, Any]:
        return {"id": "l-1", "state": "active", "needs_secret": True}

    monkeypatch.setattr(store, "server", lambda _id: row)
    monkeypatch.setattr(runner_session, "_token", token)
    monkeypatch.setattr(pool_client, "get_lease", lease)
    choice = "ps-0123456789ab_p-" + "a" * 16

    async def prepare() -> runner_session.PreparedRunnerSession:
        return await runner_session.prepare_runner_session(_Choices(), "chat", "chat", choice)

    with pytest.raises(SessionEnvironmentUnavailable, match="asked for it"):
        await prepare()
    lease_secrets.remember(URL, "l-1", "pcs_lx_one")
    prepared = await prepare()
    assert prepared.lease_secret == "pcs_lx_one" and "pcs_lx_one" not in repr(prepared)
