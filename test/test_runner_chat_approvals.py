"""A chat's Trust and YOLO on the runner it works on, as they change on the computer.

The claims, over a real server and session host: a YOLO reaches the lease with the time
it has left, however often its chat says so; one turned off on the computer ends in the
lease with no prompt sent; a runner that cannot be reached is told again, and one that is
asleep is not woken; and the server, never a client, says a sandbox can be copied.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from test_kirocrew_server_runner_own_crew import (  # noqa: F401 -- fixtures
    _acp,
    _start_chat,
    gateway,
    signed_in,
    trial,
)

from kiro_crew import session_environment
from kiro_crew.coder.session_launch import SessionEnvironmentChoices
from kiro_crew.connected_servers import runner_crew, runner_session
from kiro_crew.dashboard import runner_approvals
from kiro_crew.dashboard.runner_approvals import RunnerApprovals
from kiro_crew.kirocrew_server.pools import fork_leases
from kiro_crew.kirocrew_server.sandboxes import session_crew
from kiro_crew.testing.wait import async_wait_until

CHAT = "dashboard:chat-1"


def _about(mode: str = "normal", yolo: int = 0) -> dict[str, Any]:
    return {"title": "Plan", "agent": "kirocrew", "mode": mode, "yolo": yolo}


@pytest.fixture
def computer(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The computer's side: one chat on ``srv``'s lease ``place(ref)`` and what it holds."""
    choices = SessionEnvironmentChoices(tmp_path / "choices.json")
    monkeypatch.setattr(session_environment, "_choices", lambda: choices)
    monkeypatch.setattr(runner_approvals, "RETRY_SECONDS", (0.0, 0.0))

    def place(ref: str, tools: str = "runner") -> None:
        server, _, lease = ref.partition("/")
        row = {"server": server, "pool": "p", "lease": lease, "tools": tools}
        choices.set(CHAT, "srv--p", "connected_server_pool", placement=row)

    state = SimpleNamespace(_background_tasks=set())
    holds = {"about": _about()}
    runner_crew.install(lambda key: holds["about"] if key == CHAT else None, None)

    async def settle() -> None:
        await asyncio.sleep(0)
        while state._background_tasks:
            await asyncio.gather(*state._background_tasks)

    return SimpleNamespace(place=place, holds=holds, state=state, settle=settle)


@pytest.mark.asyncio
async def test_a_yolo_reaches_the_lease_and_ends_there_with_no_prompt(
    trial: Any, gateway: Any, signed_in: str, computer: Any, monkeypatch: Any  # noqa: F811
) -> None:
    wire = runner_session.session_key_wire(CHAT)
    monkeypatch.setattr(runner_session, "session_key_wire", lambda key: "s-1")
    assert wire != "s-1"
    ws = await trial.leg()
    await _start_chat(ws)
    assert gateway.adopted[-1]["yolo"] == 0
    computer.place(signed_in)
    RunnerApprovals(computer.state).install()

    computer.holds["about"] = _about(yolo=600)
    runner_crew.approvals_changed()
    await computer.settle()
    told = len(gateway.adopted)
    assert 590 <= gateway.adopted[-1]["yolo"] <= 600
    # Said again with the same deadline, the gateway is not asked again.
    runner_crew.approvals_changed()
    await computer.settle()
    assert len(gateway.adopted) == told

    computer.holds["about"] = _about("trust", yolo=-1)
    runner_crew.approvals_changed()
    await computer.settle()
    assert (gateway.adopted[-1]["mode"], gateway.adopted[-1]["yolo"]) == ("trust", -1)

    computer.holds["about"] = _about()
    runner_crew.approvals_changed()
    await computer.settle()
    assert (gateway.adopted[-1]["mode"], gateway.adopted[-1]["yolo"]) == ("normal", 0)
    # A client that only said so is nobody to ask.
    assert len(trial.host.clients) == 1
    await ws.close()


def test_a_yolo_ends_on_the_runners_own_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(session_crew.platform_compat, "deadline_now", lambda: now[0])
    until = session_crew.yolo_until(600)
    now[0] += 590
    assert session_crew.yolo_seconds(until) == 10
    now[0] += 60
    assert session_crew.yolo_seconds(until) == 0
    assert session_crew.yolo_seconds(session_crew.yolo_until(-1)) == -1
    for nothing in (None, 0, True, "600", -5):
        assert session_crew.yolo_until(nothing) == 0.0


class _Channel:
    """A runner's channel that fails as ``fails`` says, then takes what it is told."""

    fails: list[Exception] = []
    told: list[dict[str, Any]] = []
    opened = 0

    def __init__(self, ref: str) -> None:
        assert ref == "srv/l-1"

    async def open(self) -> None:
        type(self).opened += 1
        if self.fails:
            raise self.fails.pop(0)

    async def tell(self, session: str, about: dict[str, Any]) -> None:
        assert session == runner_session.session_key_wire(CHAT)
        self.told.append(about)

    async def close(self) -> None:
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fails, opened, told",
    [
        ([ConnectionError("down")], 2, 1),
        ([ConnectionError("down")] * 3, 3, 0),
        ([runner_crew.LeaseAsleep()], 1, 0),
        ([runner_crew.LeaseEnded()], 1, 0),
    ],
)
async def test_a_runner_out_of_reach_is_told_again_and_a_sleeping_one_is_let_be(
    computer: Any, monkeypatch: pytest.MonkeyPatch, fails: Any, opened: int, told: int
) -> None:
    monkeypatch.setattr(_Channel, "fails", list(fails))
    monkeypatch.setattr(_Channel, "told", [])
    monkeypatch.setattr(_Channel, "opened", 0)
    monkeypatch.setattr(runner_crew, "CrewChannel", _Channel)
    computer.place("srv/l-1")
    RunnerApprovals(computer.state).install()
    # Several changes of one press are one message.
    runner_crew.approvals_changed()
    runner_crew.approvals_changed()
    await computer.settle()
    assert (_Channel.opened, len(_Channel.told)) == (opened, told)


@pytest.mark.asyncio
async def test_a_chat_whose_tools_are_here_tells_no_runner(
    computer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_Channel, "opened", 0)
    monkeypatch.setattr(runner_crew, "CrewChannel", _Channel)
    computer.place("srv/l-1", tools="")
    RunnerApprovals(computer.state).install()
    runner_crew.approvals_changed()
    await computer.settle()
    assert _Channel.opened == 0


@pytest.mark.asyncio
async def test_a_mode_change_in_the_dashboard_is_word_for_the_runners(tmp_path: Any) -> None:
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.chat_handlers import apply_approval_mode

    said: list[int] = []
    runner_crew.on_approvals_changed(lambda: said.append(1))
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1", agent="kirocrew")
    for mode in ("yolo", "trust", "normal"):
        said.clear()
        answer = await apply_approval_mode(
            state,
            mode=mode,
            slot=slot,
            slot_key=slot.key,
            request_app="",
            cron_creator="",
            audit_caller=str,
            owner_set=True,
        )
        assert answer.status == 200 and said


@pytest.mark.asyncio
@pytest.mark.parametrize("cloud", [True, False])
async def test_only_the_server_says_a_sandbox_can_be_copied(
    trial: Any, gateway: Any, monkeypatch: pytest.MonkeyPatch, cloud: bool  # noqa: F811
) -> None:
    if cloud:
        monkeypatch.setattr(fork_leases, "_source_sandbox", lambda _store, lease: "sbx-1")
    ws = await trial.leg()
    await _start_chat(ws)
    frame = json.loads(_acp(3, "session/prompt", {}))
    seen = len(gateway.adopted)
    # The client's own word is dropped; a new title has the gateway handed the chat again.
    frame["crew"]["title"] = "Other"
    await ws.send_str(json.dumps({**frame, "copies": not cloud}))
    await async_wait_until(lambda: len(gateway.adopted) > seen)
    assert [body["copies"] for body in gateway.adopted] == [cloud] * len(gateway.adopted)
    await ws.close()
