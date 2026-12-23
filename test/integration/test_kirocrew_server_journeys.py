"""Connect to a Kiro Crew Server and work on its runners, end to end.

The gateway is booted here as every test in this layer boots it. The server, its
runners and the sandbox service are processes of their own
(:mod:`kirocrew_server_rig`), reached over HTTP the way a person's computer reaches
them. The seam under test is the one between those programs: a sign-in one mints
and another presents, a chat whose agent runs in a third, and what each still
knows after a restart, a suspension or a share that ended. The model is the
packaged fake, so an answer proves the path and not its words.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from kirocrew_server_rig import Person, Rig, kirocrew_server_rig

from kiro_crew.testing.fake_acp_backend import REPLY_TEXT
from kiro_crew.testing.wait import async_wait_until

ITEM_SECS = 300
#: The first turn also waits for its runner, which in a sandbox has to start.
TURN_SECS = ITEM_SECS / 3
pytestmark = [
    pytest.mark.integration,
    pytest.mark.timeout(ITEM_SECS),
    pytest.mark.skipif(sys.platform != "linux", reason="the sandbox stand-in reads /proc"),
]


@pytest.fixture
def rig(integration_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The server, and a gateway home that may use it: Session Environments are on."""
    monkeypatch.setenv("KIROCREW_DEV_MODE", "1")
    path = integration_home / "config.local.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config["dashboard"] = {"feature_previews": {"session_environments": True}}
    path.write_text(json.dumps(config), encoding="utf-8")
    with kirocrew_server_rig(tmp_path / "rig") as running:
        yield running


async def _connect(gw: Any, rig: Rig, person: Person) -> str:
    """Sign ``gw`` in to the server as ``person``, in their browser; the server's id."""
    origin = f"http://127.0.0.1:{gw.port}"
    begun = await gw.post_json("/api/connected-servers/connect", {"url": rig.url, "origin": origin})
    back = await asyncio.to_thread(person.allow, begun["authorizeUrl"])
    assert back.startswith(origin + "/"), back
    landed = urlsplit(back)
    page = await gw.get(f"{landed.path}?{landed.query}", auth=False)
    assert page.status == 200, await page.text()
    ended = await gw.get_json(f"/api/connected-servers/connect/status?state={begun['state']}")
    assert ended["status"] == "connected", ended
    return str(ended["server"]["id"])


async def _chat_on(gw: Any, server_id: str) -> str:
    """A new chat on the server's runners, picked by the one row the composer offers."""
    slot = str((await gw.post_json("/api/chat/slots", {}))["key"])
    offered = await gw.get_json(f"/api/chat/slots/{slot}/environment")
    (row,) = [r for r in offered["profiles"] if r.get("server_id") == server_id]
    picked = await gw.put(f"/api/chat/slots/{slot}/environment", {"profile": row["id"]})
    assert picked.status == 200, await picked.text()
    return slot


async def _say(gw: Any, slot: str, message: str) -> str:
    """One turn of the chat; what the agent answered."""
    resp = await gw.post(
        "/api/chat",
        {"message": message, "slot": slot},
        timeout=TURN_SECS,  # flake-ok: a ceiling on one turn
    )
    assert resp.status == 200, await resp.text()
    said = ""
    async for raw in resp.content:
        line = raw.decode("utf-8").strip()
        if not line.startswith("data: ") or line == "data: [DONE]":
            continue
        event = json.loads(line[len("data: ") :])
        assert "error" not in event, event
        said += str(event.get("text") or event.get("content") or "")
    return said


async def _lease(person: Person) -> dict[str, Any]:
    """The one lease ``person`` has."""
    found = await asyncio.to_thread(person.api, "GET", "/leases")
    (lease,) = found["leases"]
    return dict(lease)


@pytest.mark.asyncio
async def test_a_connected_server_signs_in_and_out(gateway_boot, rig: Rig) -> None:
    ada = await asyncio.to_thread(rig.person, "ada@example.com", "Ada")
    async with gateway_boot() as gw:
        assert (await gw.get("/api/connected-servers", auth=False)).status in (401, 403)
        refused = await gw.post("/api/connected-servers/connect", {"url": "ftp://nowhere"})
        assert refused.status == 400

        server_id = await _connect(gw, rig, ada)

        (row,) = (await gw.get_json("/api/connected-servers"))["servers"]
        assert row["id"] == server_id and row["signedIn"]
        assert row["member"] == {"name": "Ada", "email": "ada@example.com"}
        held = await asyncio.to_thread(ada.api, "GET", "/me/tokens")
        assert [t["source"] for t in held["tokens"]] == ["connect"]

        gone = await gw.delete(f"/api/connected-servers/{server_id}")
        assert gone.status == 200, await gone.text()
        assert (await gw.get_json("/api/connected-servers"))["servers"] == []
        # What the gateway forgot, the server refuses.
        held = await asyncio.to_thread(ada.api, "GET", "/me/tokens")
        assert held["tokens"] == []


@pytest.mark.asyncio
async def test_a_chat_on_a_runner_goes_on_there_after_the_gateway_restarts(
    gateway_boot, rig: Rig
) -> None:
    pool = await asyncio.to_thread(rig.pool, "Linux")
    await asyncio.to_thread(rig.runner, pool, "linux-1")
    ada = await asyncio.to_thread(rig.person, "ada@example.com", "Ada")
    async with gateway_boot() as gw:
        slot = await _chat_on(gw, await _connect(gw, rig, ada))
        assert REPLY_TEXT in await _say(gw, slot, "hello")
        before = await _lease(ada)
        assert (before["state"], before["runner_name"]) == ("active", "linux-1")

        await gw.restart()

        assert REPLY_TEXT in await _say(gw, slot, "still there?")
        after = await _lease(ada)
        assert (after["id"], after["state"]) == (before["id"], "active")


@pytest.mark.asyncio
async def test_a_shared_chat_is_read_by_who_it_names_until_it_is_stopped(
    gateway_boot, rig: Rig
) -> None:
    pool = await asyncio.to_thread(rig.pool, "Linux")
    await asyncio.to_thread(rig.runner, pool, "linux-1")
    ada = await asyncio.to_thread(rig.person, "ada@example.com", "Ada")
    bo = await asyncio.to_thread(rig.person, "bo@example.com", "Bo")
    cy = await asyncio.to_thread(rig.person, "cy@example.com", "Cy")
    async with gateway_boot() as gw:
        server_id = await _connect(gw, rig, ada)
        slot = await _chat_on(gw, server_id)
        await _say(gw, slot, "the first message")
        shared = await gw.put(
            "/api/connected-servers/shares/one",
            {
                "kind": "session",
                "id": slot,
                "serverId": server_id,
                "people": [{"type": "email", "id": "bo@example.com"}],
            },
        )
        assert shared.status == 200, await shared.text()
        folder_id = (await shared.json())["share"]["folderId"]
        await _say(gw, slot, "said after sharing")

        (folder,) = (await asyncio.to_thread(bo.api, "GET", "/folders"))["folders"]
        assert folder["id"] == folder_id and folder["kind"] == "session"
        entries = f"/folders/{folder_id}/sessions/{folder['session']['id']}/entries"

        async def bo_reads_both() -> bool:
            text = json.dumps(await asyncio.to_thread(bo.api, "GET", entries))
            return "the first message" in text and "said after sharing" in text

        await async_wait_until(bo_reads_both)
        assert (await asyncio.to_thread(cy.api, "GET", "/folders"))["folders"] == []
        await asyncio.to_thread(cy.send, "GET", "/api/v1" + entries, ok=(403, 404))

        stopped = await gw.delete(f"/api/connected-servers/shares/one?kind=session&id={slot}")
        assert (await stopped.json()) == {"stopped": True}
        assert (await asyncio.to_thread(bo.api, "GET", "/folders"))["folders"] == []
        # The chat itself goes on where it ran.
        assert REPLY_TEXT in await _say(gw, slot, "after stopping")


@pytest.mark.asyncio
async def test_a_message_brings_a_suspended_chat_back_with_its_sandbox(
    gateway_boot, rig: Rig
) -> None:
    # Nothing is held first, so a chat let go of is suspended at once.
    hold = {"minutes": 0, "max_minutes": 0}
    pool = await asyncio.to_thread(rig.pool, "Cloud", autoscale={"max": 2}, hold=hold)
    await asyncio.to_thread(rig.cloud, pool)
    ada = await asyncio.to_thread(rig.person, "ada@example.com", "Ada")
    async with gateway_boot() as gw:
        slot = await _chat_on(gw, await _connect(gw, rig, ada))
        await _say(gw, slot, "hello")
        lease = await _lease(ada)

        await asyncio.to_thread(ada.api, "POST", f"/leases/{lease['id']}/release", {})

        async def parked() -> bool:
            return (await _lease(ada))["state"] == "parked"

        await async_wait_until(parked)
        (box,) = await asyncio.to_thread(rig.sandboxes)
        assert box["state"] == "paused"

        assert REPLY_TEXT in await _say(gw, slot, "wake up")

        assert (await _lease(ada))["id"] == lease["id"]
        (box,) = await asyncio.to_thread(rig.sandboxes)
        assert box["seen"] == ["running", "paused", "running"]
