"""An idle chat's cloud sandbox is suspended, and its next message brings it back.

The whole path runs against a fake provider: a real server, the real runner agent
standing in the sandbox (a paused one is simply not cycled) and a stand-in harness.
Spec: ``docs/system-specs/modules/kirocrew-server.md``, "Cloud sandbox pools".
"""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator

import aiohttp
import pytest
from kirocrew_server_cloud_helpers import FakeProvider, cloud_service, put_cloud
from kirocrew_server_pool_helpers import LINUX, World, lease_secret, pool_of, run_out, world
from test_kirocrew_server_runner_sessions import _ada_token, _until

from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.kirocrew_server.pools import cloud_sandboxes as cloud
from kiro_crew.kirocrew_server.pools import suspend
from kiro_crew.kirocrew_server.pools.cloud_e2b import ProviderError
from kiro_crew.kirocrew_server.pools.cloud_runners import ENROLLMENT_TOKEN_ENV, CloudRunners
from kiro_crew.kirocrew_server.pools.store_pools import RunnerLease
from kiro_crew.kirocrew_server.sandboxes import runner_suspend, session_host
from kiro_crew.kirocrew_server.sandboxes.runner_agent import RunnerAgent
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import LEASES_ONLY_ENGINE
from kiro_crew.kirocrew_server.sign_in_relay import PLACEHOLDER
from kiro_crew.testing.wait import async_wait_until

DAY = 86400.0
KEY = "e2b_secretkey1234"

#: Says who it is signed in as and whether it holds a conversation, for each prompt.
_HARNESS = r"""
import json, os, sys

def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()

held = None
for line in sys.stdin:
    msg = json.loads(line)
    method, params = msg.get("method"), msg.get("params", {})
    if method == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1}})
    elif method == "session/new":
        held = "acp-1"
        send({"id": msg["id"], "result": {"sessionId": held}})
    elif method == "session/load":
        held = params["sessionId"]
        send({"id": msg["id"], "result": {}})
    elif method == "session/prompt" and params.get("hang"):
        pass
    elif method == "session/prompt":
        key = os.environ.get("ANTHROPIC_API_KEY", "none")
        send({"id": msg["id"], "result": {"stopReason": f"{held} as {key}"}})
"""


@dataclass
class Cloud:
    """A pool on the fake provider, with one runner agent per sandbox started."""

    w: World
    fake: FakeProvider
    service: CloudRunners
    pool_id: str
    http: aiohttp.ClientSession
    tmp: Path
    agents: dict[str, RunnerAgent] = field(default_factory=dict)

    async def pass_once(self) -> None:
        await self.service.pass_once()
        for box_id, _command, env in self.fake.runs[len(self.agents) :]:
            agent = RunnerAgent(
                server=str(self.w.client.make_url("")).rstrip("/"),
                token=env[ENROLLMENT_TOKEN_ENV],
                name=box_id,
                labels=[],
                capacity=1,
                state_dir=self.tmp / box_id,
                engine=LEASES_ONLY_ENGINE,
                facts=LINUX,
                ephemeral=True,
            )
            await agent.register(self.http)
            self.agents[box_id] = agent

    async def passes(self, seconds: float) -> None:
        """The loop's passes over ``seconds``, the first of them now."""
        await self.service.pass_once()
        for _ in range(int(seconds // 30)):
            self.w.pass_time(30)
            await self.service.pass_once()

    async def cycle(self, box_id: str) -> None:
        await self.agents[box_id].cycle(self.http, wait=0)

    async def ask(self, **extra: Any) -> tuple[str, dict[str, str]]:
        """A new chat's lease, active in its own sandbox: its id and its secret's header."""
        before = set(self.agents)
        status, body, _ = await self.w.ada.post(
            "/api/v1/leases", {"kind": "workspace", "pools": [self.pool_id], **extra}
        )
        assert status == 201, body
        await self.pass_once()
        (box_id,) = set(self.agents) - before
        await self.cycle(box_id)
        self.w.leases.sweep()
        await self.cycle(box_id)
        lease_id = str(body["lease"]["id"])
        assert self.lease(lease_id).state == "active"
        return lease_id, lease_secret(body)

    def lease(self, lease_id: str) -> RunnerLease:
        lease = self.w.ctx.store.runner_lease(lease_id)
        assert lease is not None
        return lease

    async def go_idle(self, lease_id: str) -> None:
        """Release the chat's lease and let its hold run out."""
        box_id = self.box_of(lease_id)
        await self.w.ada.post(f"/api/v1/leases/{lease_id}/release", {})
        self.w.pass_time(31 * 60)
        await self.cycle(box_id)
        self.w.leases.sweep()

    async def suspend(self, lease_id: str) -> None:
        box_id = self.box_of(lease_id)
        await self.go_idle(lease_id)
        await self.cycle(box_id)
        await self.service.pass_once()
        assert self.lease(lease_id).state == "parked"

    def box_of(self, lease_id: str) -> str:
        runner = self.w.ctx.store.runner(self.lease(lease_id).runner_id)
        assert runner is not None
        return str(runner.name)


@asynccontextmanager
async def cloud_pool(tmp_path: Path, *, most: int = 5, **setting: Any) -> AsyncIterator[Cloud]:
    """``snapshot_days`` is 0 unless given: ``test_kirocrew_server_cloud_snapshots`` has the default."""
    async with world(tmp_path) as w:
        fake = FakeProvider()
        service = await cloud_service(w, fake)
        pool = await pool_of(
            w,
            everyone=True,
            hold={"minutes": 30, "per_person": 9},
            autoscale={"min": 0, "max": most},
        )
        setting = {"max_lifetime_minutes": 24 * 60, "snapshot_days": 0, **setting}
        status, body = await put_cloud(w, pool["id"], template="t", api_key=KEY, **setting)
        assert status == 200, body
        async with aiohttp.ClientSession() as http:
            made = Cloud(w, fake, service, pool["id"], http, tmp_path)
            try:
                yield made
            finally:
                for agent in made.agents.values():
                    for host in agent._hosts.values():
                        await host.stop()


@pytest.fixture(autouse=True)
def _stand_in_harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "harness.py"
    script.write_text(_HARNESS, encoding="utf-8")
    monkeypatch.setitem(
        session_host.SessionHost.__init__.__kwdefaults__,
        "argv_for",
        lambda _harness: [sys.executable, "-I", str(script)],
    )


async def _sign_in(w: World, key: str) -> None:
    status, body, _ = await w.ada.request(
        "PUT",
        "/api/v1/me/harness-sign-ins/claude",
        json_body={"env": {"ANTHROPIC_API_KEY": key}},
    )
    assert status == 200, body


def _acp(msg_id: int, method: str, **params: Any) -> str:
    msg = {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params}
    return json.dumps({"type": "acp", "session": "s-1", "harness": "claude", "msg": msg})


async def _open_chat(c: Cloud, lease_id: str, secret: dict[str, str]) -> Any:
    """A client on the lease with a conversation started."""
    host = c.agents[c.box_of(lease_id)]._hosts[lease_id]
    await async_wait_until(lambda: host.ws is not None)
    client = await c.w.client.ws_connect(
        contract.CLIENT_PATH.format(lease_id=lease_id),
        headers={"Authorization": f"Bearer {await _ada_token(c.w)}", **secret},
    )
    await client.send_str(json.dumps({"type": "hello", "since": 0}))
    await client.send_str(_acp(1, "session/new"))
    await _until(client, lambda f: f.get("msg", {}).get("id") == 1)
    return client


@pytest.mark.asyncio
async def test_a_chat_left_open_comes_back_with_its_files_and_the_sign_in_of_now(
    tmp_path: Path,
) -> None:
    async with cloud_pool(tmp_path) as c:
        await _sign_in(c.w, "sk-old")
        lease_id, secret = await c.ask()
        box_id = c.box_of(lease_id)
        agent = c.agents[box_id]
        client = await _open_chat(c, lease_id, secret)
        await client.send_str(_acp(2, "session/prompt"))
        said = await _until(client, lambda f: f.get("msg", {}).get("id") == 2)
        assert said["msg"]["result"]["stopReason"] == f"acp-1 as {PLACEHOLDER}"
        signed_in = agent._hosts[lease_id].sessions["s-1"].env
        folder = agent.workspaces.path(lease_id)
        (folder / "work.txt").write_text("kept", encoding="utf-8")

        await c.go_idle(lease_id)
        assert c.lease(lease_id).state == "saving"
        # Not paused until the runner has stopped the agents: their environment may
        # hold the person's sign-in.
        await c.service.pass_once()
        assert c.fake.calls == []
        (session,) = agent._hosts[lease_id].sessions.values()
        harness = session.proc
        await c.cycle(box_id)
        assert harness is not None and harness.returncode is not None
        assert agent._hosts == {} and agent._quiet
        await c.service.pass_once()
        # Retention is a paused sandbox's setting, so it follows the pause.
        assert c.fake.calls == [("pause", box_id), ("keep", box_id)]
        lease = c.lease(lease_id)
        assert (lease.state, lease.runner_id) == ("parked", "")
        assert lease.parked_until == c.w.clock() + 3 * DAY
        assert c.service.status[c.pool_id].suspended == 1

        # A day asleep: neither the silent runner nor its sandbox is cleaned up.
        c.w.pass_time(DAY)
        c.w.leases.sweep()
        await c.service.pass_once()
        assert c.fake.killed == [] and len(c.fake.runs) == 1

        await _sign_in(c.w, "sk-new")
        await client.send_str(_acp(3, "session/prompt"))
        await async_wait_until(lambda: c.lease(lease_id).state == "starting")
        await c.service.pass_once()
        assert c.fake.calls[-1] == ("connect", box_id)
        await c.cycle(box_id)
        said = await _until(client, lambda f: f.get("msg", {}).get("id") == 3)
        # The same conversation, on what the server holds now.
        assert said["msg"]["result"]["stopReason"] == f"acp-1 as {PLACEHOLDER}"
        assert agent._hosts[lease_id].sessions["s-1"].env != signed_in
        assert (folder / "work.txt").read_text(encoding="utf-8") == "kept"
        assert c.lease(lease_id).state == "active" and not agent._quiet
        await c.service.pass_once()
        assert c.fake.killed == [] and len(c.fake.runs) == 1
        await client.close()


@pytest.mark.asyncio
async def test_a_chat_reopened_resumes_and_one_asked_for_too_soon_waits_its_turn(
    tmp_path: Path,
) -> None:
    async with cloud_pool(tmp_path) as c:
        lease_id, _secret = await c.ask()
        box_id = c.box_of(lease_id)
        await c.go_idle(lease_id)
        # Asked for while it is still being suspended: it comes back right after.
        status, _body, _ = await c.w.ada.post(f"/api/v1/leases/{lease_id}/resume", {})
        assert status == 200 and c.lease(lease_id).state == "saving"
        await c.cycle(box_id)
        await c.service.pass_once()
        assert c.lease(lease_id).state == "starting"
        await c.service.pass_once()
        await c.cycle(box_id)
        assert c.lease(lease_id).state == "active"
        assert [name for name, _box in c.fake.calls] == ["pause", "keep", "connect"]
        # And again, from the button.
        await c.suspend(lease_id)
        await c.w.ada.post(f"/api/v1/leases/{lease_id}/resume", {})
        await c.service.pass_once()
        await c.cycle(box_id)
        assert c.lease(lease_id).state == "active"


@pytest.mark.asyncio
async def test_a_suspended_chat_is_purged_after_its_days_or_when_it_is_ended(
    tmp_path: Path,
) -> None:
    async with cloud_pool(tmp_path, suspend_days=2) as c:
        first, _ = await c.ask()
        box_id = c.box_of(first)
        await c.suspend(first)
        c.w.pass_time(2 * DAY + 1)
        c.w.leases.sweep()
        assert c.lease(first).end_reason == suspend.END_SUSPEND_EXPIRED
        await c.service.pass_once()
        assert c.fake.killed == [box_id]
        # Its runner's token is in the memory the provider kept, so it opens nothing now.
        token = c.agents[box_id]._runner_token
        assert c.w.ctx.store.runner_for_token(token) is None

        second, _ = await c.ask()
        box_id = c.box_of(second)
        await c.suspend(second)
        await c.w.ada.request("DELETE", f"/api/v1/leases/{second}")
        await c.service.pass_once()
        assert c.fake.killed[-1] == box_id
        assert c.w.ctx.store.suspensions() == []


@pytest.mark.asyncio
async def test_a_persons_oldest_suspended_chat_makes_room_for_another(tmp_path: Path) -> None:
    async with cloud_pool(tmp_path, suspend_per_person=2) as c:
        chats = []
        for _ in range(3):
            lease_id, _secret = await c.ask()
            await c.suspend(lease_id)
            chats.append(lease_id)
        assert [c.lease(i).state for i in chats] == ["ended", "parked", "parked"]
        assert c.lease(chats[0]).end_reason == suspend.END_SUSPEND_LIMIT


@pytest.mark.asyncio
async def test_suspending_is_off_at_zero_days(tmp_path: Path) -> None:
    async with cloud_pool(tmp_path, suspend_days=0) as c:
        lease_id, _ = await c.ask()
        await c.go_idle(lease_id)
        assert c.lease(lease_id).end_reason == "hold_expired"


@pytest.mark.asyncio
async def test_a_runner_that_cannot_suspend_ends_or_saves_its_lease_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _refuse(_self: Any, _lease_id: str) -> str:
        raise OSError("unknown work")

    monkeypatch.setattr(RunnerAgent, "_quiesce", _refuse)
    async with cloud_pool(tmp_path / "plain") as c:
        lease_id, _ = await c.ask()
        box_id = c.box_of(lease_id)
        await c.go_idle(lease_id)
        await c.cycle(box_id)
        assert c.lease(lease_id).end_reason == "hold_expired"
        await c.service.pass_once()
        assert c.fake.killed == [box_id] and c.fake.calls == []
    async with cloud_pool(tmp_path / "snapshots", snapshot_days=14) as c:
        lease_id, _ = await c.ask()
        box_id = c.box_of(lease_id)
        await c.go_idle(lease_id)
        await c.cycle(box_id)
        await run_out(c.agents[box_id], c.http)
        assert c.lease(lease_id).state == "parked" and c.lease(lease_id).snapshot_id


@pytest.mark.asyncio
async def test_a_provider_that_does_not_answer_is_asked_again_and_loses_no_files(
    tmp_path: Path,
) -> None:
    async with cloud_pool(tmp_path) as c:
        lease_id, _ = await c.ask()
        box_id = c.box_of(lease_id)
        c.fake.fails["pause"] = ProviderError("busy", 503)
        await c.go_idle(lease_id)
        await c.cycle(box_id)
        await c.service.pass_once()
        assert c.lease(lease_id).state == "saving"
        assert "busy" in c.service.status[c.pool_id].error
        c.fake.fails.clear()
        await c.service.pass_once()
        assert c.lease(lease_id).state == "parked" and not c.service.status[c.pool_id].error

        c.fake.fails["connect"] = aiohttp.ClientConnectionError("down")
        await c.w.ada.post(f"/api/v1/leases/{lease_id}/resume", {})
        await c.service.pass_once()
        assert c.lease(lease_id).state == "starting"
        c.w.pass_time(suspend.PROVIDER_SECONDS + 1)
        c.w.leases.sweep()
        await c.service.pass_once()
        # Parked again with its sandbox, to be tried again later.
        lease = c.lease(lease_id)
        assert lease.state == "parked" and "did not come back" in lease.detail
        c.fake.fails.clear()
        await c.w.ada.post(f"/api/v1/leases/{lease_id}/resume", {})
        await c.service.pass_once()
        await c.cycle(box_id)
        assert c.lease(lease_id).state == "active" and c.fake.killed == []


@pytest.mark.asyncio
async def test_a_sandbox_the_provider_lost_says_so(tmp_path: Path) -> None:
    async with cloud_pool(tmp_path) as c:
        lease_id, secret = await c.ask()
        client = await _open_chat(c, lease_id, secret)
        await c.suspend(lease_id)
        c.fake.boxes.clear()
        await client.send_str(_acp(2, "session/prompt"))
        await async_wait_until(lambda: c.lease(lease_id).state == "starting")
        await c.passes(cloud.ABSENT_SECONDS)
        lease = c.lease(lease_id)
        assert (lease.state, lease.end_reason) == ("failed", suspend.END_SANDBOX_GONE)
        told = await _until(
            client,
            lambda f: f.get("code") == contract.CODE_NOT_RUNNING and "gone" in f["message"],
        )
        assert told["message"] == suspend.GONE_DETAIL
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("resumed", [False, True])
async def test_a_sandbox_wrongly_said_to_be_gone_keeps_its_chat(
    tmp_path: Path, resumed: bool
) -> None:
    async with cloud_pool(tmp_path) as c:
        lease_id, _ = await c.ask()
        box_id = c.box_of(lease_id)
        await c.suspend(lease_id)
        c.w.pass_time(3600)
        if resumed:
            await c.w.ada.post(f"/api/v1/leases/{lease_id}/resume", {})
        # The service restarts, and denies it twice with a longer outage between.
        c.fake.denied.add(box_id)
        await c.passes(cloud.ABSENT_SECONDS / 2)
        c.fake.fails["list"] = ProviderError("down", 502)
        await c.passes(cloud.ABSENT_SECONDS)
        del c.fake.fails["list"]
        await c.passes(cloud.ABSENT_SECONDS / 2)
        assert c.lease(lease_id).state == ("starting" if resumed else "parked")
        c.fake.denied.clear()
        if not resumed:
            await c.w.ada.post(f"/api/v1/leases/{lease_id}/resume", {})
        await c.service.pass_once()
        await c.cycle(box_id)
        assert c.lease(lease_id).state == "active" and c.fake.killed == []


@pytest.mark.asyncio
async def test_a_chat_coming_back_outlives_a_service_that_stays_unreachable(
    tmp_path: Path,
) -> None:
    async with cloud_pool(tmp_path) as c:
        lease_id, _ = await c.ask()
        box_id = c.box_of(lease_id)
        await c.suspend(lease_id)
        c.w.pass_time(3600)
        await c.w.ada.post(f"/api/v1/leases/{lease_id}/resume", {})
        c.fake.fails["list"] = ProviderError("listing sandboxes: not the service", 404)
        for _ in range(4):
            c.w.pass_time(suspend.EXCUSED_SECONDS / 3)
            await c.service.pass_once()
            c.w.leases.sweep()
        lease = c.lease(lease_id)
        assert lease.state == "parked" and "not the service" in lease.detail
        c.fake.fails.clear()
        await c.w.ada.post(f"/api/v1/leases/{lease_id}/resume", {})
        await c.service.pass_once()
        await c.cycle(box_id)
        assert c.lease(lease_id).state == "active" and c.fake.killed == []


@pytest.mark.asyncio
async def test_a_time_paused_that_a_wrong_answer_left_unset_is_set_again(tmp_path: Path) -> None:
    async with cloud_pool(tmp_path) as c:
        lease_id, _ = await c.ask()
        c.fake.fails["keep"] = ProviderError("no such sandbox", 404)
        await c.suspend(lease_id)
        c.fake.fails.clear()
        c.fake.calls.clear()
        # Unset, the provider would drop the sandbox long before the chat's days are over.
        for _ in range(2):
            await c.service.pass_once()
        assert [name for name, _box in c.fake.calls] == ["keep"]


@pytest.mark.asyncio
async def test_turning_the_pool_off_ends_what_is_suspended_in_it(tmp_path: Path) -> None:
    async with cloud_pool(tmp_path) as c:
        lease_id, _ = await c.ask()
        await c.suspend(lease_id)
        await put_cloud(c.w, c.pool_id, template="t", enabled=False)
        await c.service.pass_once()
        assert c.fake.boxes == {} and c.lease(lease_id).end_reason == suspend.END_SANDBOX_GONE


@pytest.mark.asyncio
async def test_time_the_server_was_off_costs_a_suspended_chat_nothing(tmp_path: Path) -> None:
    async with cloud_pool(tmp_path) as c:
        asleep, _ = await c.ask()
        await c.suspend(asleep)
        going, _ = await c.ask()
        box_id = c.box_of(going)
        await c.go_idle(going)
        await c.w.leases.tick()
        await c.service.tick()
        until = c.lease(asleep).parked_until
        c.fake.calls.clear()

        # Off for a day, or a computer that slept.
        c.w.clock.now += DAY
        await c.w.leases.tick()
        await c.service.tick()
        assert c.lease(asleep).parked_until > until + DAY - 600
        # The provider is told of the longer wait, once.
        assert c.fake.calls == [("keep", c.fake.runs[0][0])]
        await c.service.tick()
        assert len(c.fake.calls) == 1
        # The chat being suspended still has its minutes to stop its agents.
        assert c.lease(going).state == "saving"
        await c.cycle(box_id)
        await c.service.tick()
        assert c.lease(going).state == "parked" and c.fake.killed == []


@pytest.mark.asyncio
async def test_a_chat_in_use_at_its_sandboxes_lifetime_is_suspended_not_killed(
    tmp_path: Path,
) -> None:
    async with cloud_pool(tmp_path, max_lifetime_minutes=60) as c:
        lease_id, secret = await c.ask()
        box_id = c.box_of(lease_id)
        client = await _open_chat(c, lease_id, secret)
        await client.send_str(_acp(2, "session/prompt", hang=True))
        c.w.pass_time(3600 - suspend.LIFETIME_MARGIN_SECONDS + 1)
        await c.cycle(box_id)
        await c.service.pass_once()
        assert c.lease(lease_id).state == "saving"
        await c.cycle(box_id)
        # The turn it cut short is answered, not left waiting.
        await _until(client, lambda f: f.get("code") == contract.CODE_NOT_RUNNING)
        await c.service.pass_once()
        assert c.lease(lease_id).state == "parked"
        # Back, it runs a lifetime of its own, whatever the provider says it started at.
        c.w.pass_time(3600)
        await c.w.ada.post(f"/api/v1/leases/{lease_id}/resume", {})
        await c.service.pass_once()
        await c.cycle(box_id)
        c.w.pass_time(60)
        await c.cycle(box_id)
        await c.service.pass_once()
        assert c.lease(lease_id).state == "active" and c.fake.killed == []
        await client.close()


@pytest.mark.asyncio
async def test_a_chat_coming_back_waits_while_the_pool_is_full(tmp_path: Path) -> None:
    async with cloud_pool(tmp_path, most=1) as c:
        first, _ = await c.ask()
        box_id = c.box_of(first)
        await c.suspend(first)
        second, _ = await c.ask()
        await c.w.ada.post(f"/api/v1/leases/{first}/resume", {})
        await c.service.pass_once()
        assert ("connect", box_id) not in c.fake.calls
        lease = c.lease(first)
        assert lease.state == "starting" and "all the sandboxes it may (1)" in lease.detail
        await c.w.ada.request("DELETE", f"/api/v1/leases/{second}")
        await c.service.pass_once()
        await c.service.pass_once()
        assert c.fake.calls[-1] == ("connect", box_id) and len(c.fake.runs) == 2
        await c.cycle(box_id)
        assert (c.lease(first).state, c.lease(first).detail) == ("active", "")


@pytest.mark.asyncio
async def test_a_chat_the_pool_has_no_room_for_is_parked_again_and_says_why(
    tmp_path: Path,
) -> None:
    async with cloud_pool(tmp_path, most=1) as c:
        first, _ = await c.ask()
        box_id = c.box_of(first)
        await c.suspend(first)
        second, _ = await c.ask()
        await c.w.ada.post(f"/api/v1/leases/{first}/resume", {})
        for _ in range(int(suspend.FULL_WAIT_SECONDS // 30) + 1):
            await c.service.pass_once()
            assert c.lease(first).state == "starting"
            c.w.pass_time(30)
            await c.cycle(c.box_of(second))
        await c.service.pass_once()
        lease = c.lease(first)
        assert lease.state == "parked" and "files are kept" in lease.detail
        assert ("connect", box_id) not in c.fake.calls and c.fake.killed == []
        await c.w.ada.request("DELETE", f"/api/v1/leases/{second}")
        await c.service.pass_once()
        await c.w.ada.post(f"/api/v1/leases/{first}/resume", {})
        await c.service.pass_once()
        await c.cycle(box_id)
        assert c.lease(first).state == "active"


@pytest.mark.asyncio
async def test_a_connect_that_failed_but_brought_the_sandbox_back_is_made_again(
    tmp_path: Path,
) -> None:
    async with cloud_pool(tmp_path, most=2) as c:
        lease_id, _ = await c.ask()
        box_id = c.box_of(lease_id)
        await c.suspend(lease_id)
        await c.ask()
        await c.w.ada.post(f"/api/v1/leases/{lease_id}/resume", {})
        c.fake.calls.clear()
        c.fake.fails["connect"] = ProviderError("the provider answered 502", 502)
        c.fake.late = True
        await c.service.pass_once()
        c.fake.fails.clear()
        await c.service.pass_once()
        assert c.fake.calls == [("connect", box_id)] * 2
        await c.cycle(box_id)
        assert c.lease(lease_id).state == "active" and c.fake.killed == []


@pytest.mark.asyncio
async def test_a_sandbox_that_may_be_coming_up_takes_its_place_in_the_pool(
    tmp_path: Path,
) -> None:
    async with cloud_pool(tmp_path, most=2) as c:
        chats = []
        for _ in range(2):
            lease_id, _ = await c.ask()
            chats.append((lease_id, c.box_of(lease_id)))
            await c.suspend(lease_id)
        await c.ask()
        for lease_id, _box in chats:
            await c.w.ada.post(f"/api/v1/leases/{lease_id}/resume", {})
        c.fake.calls.clear()
        c.fake.fails["connect"] = ProviderError("the provider answered 502", 502)
        c.fake.late = True
        await c.service.pass_once()
        # One was asked for, and may be coming up: the other waits.
        ((_name, up),) = c.fake.calls
        del c.fake.fails["connect"]
        c.fake.late = False
        await c.service.pass_once()
        assert c.fake.calls == [("connect", up)] * 2
        await c.cycle(up)
        states = {box: c.lease(lease_id).state for lease_id, box in chats}
        assert states.pop(up) == "active" and list(states.values()) == ["starting"]
        assert c.fake.killed == []


@pytest.mark.asyncio
async def test_a_chat_whose_owner_lost_the_pool_does_not_come_back(tmp_path: Path) -> None:
    async with cloud_pool(tmp_path) as c:
        lease_id, _ = await c.ask()
        await c.suspend(lease_id)
        store = c.w.ctx.store
        store.set_member_status(store.members_by_email("ada@corp.example")[0].id, "disabled")
        with pytest.raises(Exception, match="may no longer use"):
            await c.w.leases.resume(c.lease(lease_id), "leases")
        assert c.lease(lease_id).state == "parked"


def test_a_leases_leftover_processes_are_found_by_its_id(tmp_path: Path) -> None:
    for pid, env in (("71", b"A=1\0KIROCREW_LEASE_ID=l-1\0"), ("72", b"KIROCREW_LEASE_ID=l-12\0")):
        (tmp_path / pid).mkdir()
        (tmp_path / pid / "environ").write_bytes(env)
    (tmp_path / "self").mkdir()
    assert runner_suspend.leftovers("l-1", tmp_path) == [71]


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
@pytest.mark.asyncio
async def test_a_dev_server_left_running_is_stopped_even_if_it_ignores_being_asked() -> None:
    lease_id = "l-leftover-test"
    code = "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1, flush=True); time.sleep(60)"
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-c",
        code,
        env={"KIROCREW_LEASE_ID": lease_id},
        stdout=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        assert proc.stdout is not None
        await proc.stdout.readline()
        await runner_suspend.kill_leftovers(lease_id)
        assert await asyncio.wait_for(proc.wait(), 30) != 0
    finally:
        if proc.returncode is None:
            proc.kill()


def test_a_setting_saved_before_suspending_existed_suspends_for_three_days_and_saves() -> None:
    settings = cloud.parse_settings({"template": "t"})
    assert (settings.suspend_days, settings.suspend_per_person) == (3, 3)
    assert settings.snapshot_days == 14
    for bad in (
        {"snapshot_days": -1},
        {"snapshot_days": 366},
        {"suspend_days": 31},
        {"suspend_days": -1},
        {"suspend_per_person": 0},
    ):
        with pytest.raises(cloud.CloudError):
            cloud.parse_settings({"template": "t", **bad})
