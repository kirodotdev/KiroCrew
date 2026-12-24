"""This computer's desktop runner when its server refuses it, or its agent ends.

``test_connected_server_desktop_runner`` covers it at work, end to end. Here the server
and the agent are stand-ins, so each can fail when the test says so; the vault and the
settings are the real ones.
"""

from __future__ import annotations

import asyncio
import types
from typing import Any, AsyncIterator, Awaitable, Callable

import pytest
import pytest_asyncio

from kiro_crew.connected_servers import desktop_runner, store
from kiro_crew.connected_servers.desktop_runner import DesktopRunners, Registration
from kiro_crew.kirocrew_server.sandboxes.runner_agent import EXIT_REFUSED
from kiro_crew.testing.wait import async_wait_until

SID = "ps-0123456789ab"


class _Agent:
    def __init__(self, reg: Registration) -> None:
        self.reg = reg
        self.end: "asyncio.Future[int]" = asyncio.get_running_loop().create_future()
        self.started = False

    async def run(self) -> int:
        self.started = True
        return await self.end


class _World:
    def __init__(self) -> None:
        self.now = 1000.0
        self.agents: list[_Agent] = []
        self.calls: list[tuple[str, str]] = []
        self.answers: list[tuple[int, Any]] = []
        self.rows = [{"id": SID, "url": "https://crews.example", "name": "Corp"}]
        self.signed_in = True
        self.runners = DesktopRunners()

    async def request(self, method: str, url: str, **_kw: Any) -> tuple[int, Any]:
        self.calls.append((method, url.rsplit("/v1", 1)[1]))
        if self.answers:
            return self.answers.pop(0)
        if method == "DELETE":
            return 200, {}
        n = len(self.agents) + 1
        return 201, {"desktop": {"id": f"r-{n}"}, "runner_token": f"pcr_{n}"}

    @property
    def state(self) -> tuple[str, str]:
        status = self.runners.status(SID)
        return status["state"], status["detail"]

    async def up(self) -> None:
        """This computer registered and its agent is at work."""
        await self.runners.reconcile()
        assert self.state == ("ready", "")
        await async_wait_until(lambda: self.agents[-1].started)

    async def ended(self, outcome: Any) -> None:
        """The newest agent ends with ``outcome``, and the service has seen it."""
        end = self.agents[-1].end
        if isinstance(outcome, Exception):
            end.set_exception(outcome)
        else:
            end.set_result(outcome)
        await async_wait_until(lambda: self.state[0] == "failed")

    async def later(self, seconds: float) -> None:
        self.now += seconds
        await self.runners.reconcile()


@pytest_asyncio.fixture
async def desk(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_World]:
    made = _World()
    conn = store.Connection("member-token", "t", "Ada", "ada@corp.example")
    monkeypatch.setattr(store, "servers", lambda: made.rows)
    monkeypatch.setattr(store, "connection", lambda _sid: conn if made.signed_in else None)
    monkeypatch.setattr("kiro_crew.connected_servers.flag.runner_pools_enabled", lambda: True)
    monkeypatch.setattr(desktop_runner, "_request", made.request)
    monkeypatch.setattr(desktop_runner, "_facts", dict)
    loop = asyncio.get_running_loop()

    def agent(_sid: str, _url: str, reg: Registration, _facts: Any, _loop: Any) -> _Agent:
        built = asyncio.run_coroutine_threadsafe(_build(reg), loop).result()
        made.agents.append(built)
        return built

    async def _build(reg: Registration) -> _Agent:
        return _Agent(reg)

    monkeypatch.setattr(desktop_runner, "_agent", agent)
    clock = types.SimpleNamespace(time=lambda: made.now)
    monkeypatch.setattr(desktop_runner.asyncio, "get_running_loop", _running_loop(loop, clock))
    yield made
    await made.runners.close()


def _running_loop(loop: Any, clock: Any) -> Callable[[], Any]:
    """The real loop, whose clock is the test's for this service's retry waits."""

    class Loop:
        def __getattr__(self, name: str) -> Any:
            return getattr(clock if name == "time" else loop, name)

    stand_in = Loop()
    return lambda: stand_in


@pytest.mark.asyncio
async def test_a_refused_registration_is_asked_again_only_after_a_while(desk: _World) -> None:
    desk.answers = [(403, {"error": {"code": "FORBIDDEN", "message": "no"}})]
    await desk.runners.reconcile()
    assert desk.state == ("failed", "FORBIDDEN") and desk.agents == []
    await desk.later(1)
    assert len(desk.calls) == 1
    await desk.later(desktop_runner.RETRY_SECONDS)
    assert desk.state == ("ready", "") and len(desk.calls) == 2


@pytest.mark.asyncio
async def test_the_person_asking_again_does_not_wait_out_the_retry(desk: _World) -> None:
    desk.answers = [(201, {"desktop": {}})]
    await desk.runners.reconcile()
    assert desk.state == ("failed", "SERVER_ERROR")
    desk.runners.kick(SID)
    await desk.runners.reconcile()
    assert desk.state[0] == "ready"


@pytest.mark.asyncio
async def test_an_agent_that_crashed_starts_again_as_the_same_desktop(desk: _World) -> None:
    await desk.up()
    await desk.ended(RuntimeError("boom"))
    assert desk.state == ("failed", "stopped")
    await desk.later(1)
    assert len(desk.agents) == 1
    await desk.later(desktop_runner.RESTART_SECONDS)
    assert desk.state[0] == "ready"
    assert [a.reg.runner_id for a in desk.agents] == ["r-1", "r-1"]
    assert len(desk.calls) == 1  # registered once


@pytest.mark.asyncio
async def test_a_desktop_the_server_forgot_registers_afresh(desk: _World) -> None:
    await desk.up()
    await desk.ended(EXIT_REFUSED)
    assert desk.state == ("failed", "refused")
    await desk.later(desktop_runner.RETRY_SECONDS)
    assert [a.reg.runner_id for a in desk.agents] == ["r-1", "r-2"]
    kept = desktop_runner.registration(SID)
    assert kept is not None and kept.runner_token == "pcr_2" and "pcr_2" not in repr(kept)


@pytest.mark.asyncio
async def test_a_restarted_gateway_runs_as_the_desktop_it_registered(desk: _World) -> None:
    await desk.up()
    await desk.runners.close()
    desk.runners = DesktopRunners()
    await desk.runners.reconcile()
    assert [a.reg.runner_id for a in desk.agents] == ["r-1", "r-1"] and len(desk.calls) == 1


@pytest.mark.asyncio
async def test_turned_off_while_the_server_is_down_it_leaves_once_the_server_is_back(
    desk: _World,
) -> None:
    await desk.up()
    await asyncio.to_thread(desktop_runner.set_on, SID, False)
    desk.answers = [(503, {})]
    await desk.runners.reconcile()
    assert desk.state == ("off", "") and desk.agents[0].end.cancelled()
    assert desktop_runner.registration(SID) is not None
    await desk.runners.reconcile()
    assert desk.calls[-1] == ("DELETE", "/me/desktops/r-1")
    assert desktop_runner.registration(SID) is None


@pytest.mark.asyncio
async def test_a_disconnected_server_is_left_even_when_it_is_down(desk: _World) -> None:
    await desk.up()
    desk.answers = [(503, {})]
    await desk.runners.leave_server(SID, "https://crews.example", "member-token")
    assert desktop_runner.registration(SID) is None
    assert desk.agents[0].end.cancelled()
    desk.rows = []
    await desk.runners.reconcile()
    assert desk.state == ("off", "")


@pytest.mark.asyncio
async def test_it_says_when_the_sign_in_or_the_feature_is_missing(
    desk: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk.signed_in = False
    await desk.runners.reconcile()
    assert desk.state == ("signed_out", "")
    desk.signed_in = True
    await desk.up()
    monkeypatch.setattr("kiro_crew.connected_servers.flag.runner_pools_enabled", lambda: False)
    await desk.runners.reconcile()
    assert desk.state == ("feature_off", "") and desk.agents[0].end.cancelled()


@pytest.mark.asyncio
async def test_one_bad_pass_does_not_end_the_service(
    desk: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    passes: list[int] = []
    real: Callable[[], Awaitable[None]] = desk.runners.reconcile

    async def reconcile() -> None:
        passes.append(1)
        if len(passes) == 1:
            raise OSError("the config file is locked")
        await real()

    monkeypatch.setattr(desk.runners, "reconcile", reconcile)
    desk.runners.begin()
    await async_wait_until(lambda: passes)
    desk.runners.kick()
    await async_wait_until(lambda: desk.state[0] == "ready")


@pytest.mark.parametrize("stored", ["not json", "[]", '{"runner_id": "r-1", "runner_token": "x"}'])
def test_a_stored_registration_that_cannot_be_read_counts_as_none(stored: str) -> None:
    desktop_runner._vault().set_sync(desktop_runner.vault_name(SID), stored)
    assert desktop_runner.registration(SID) is None


def test_two_gateways_on_one_computer_do_not_share_a_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from kiro_crew.config import paths

    monkeypatch.setattr(desktop_runner.platform, "node", lambda: "Ada's PC.local")
    monkeypatch.setattr(paths, "_default_home", lambda: tmp_path / "main")
    names = set()
    for home in ("main", "worktree"):
        monkeypatch.setattr(paths, "config_dir", lambda home=home: tmp_path / home)
        names.add(desktop_runner.desktop_name())
    assert "Ada-s-PC.local" in names and len(names) == 2
