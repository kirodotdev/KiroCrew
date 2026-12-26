"""A stopped turn leaves the audit rows of an unattended approval telling the truth.

Three rows are written for a call nobody is asked about, each off the event loop. A turn's
deadline, a stop or a gateway that shuts down can cancel the turn while any of them waits
for a thread (``queued``), is being written (``writing``) or is written with the turn not
yet told (``written``). What the log must hold afterwards:

===============  =======================================
the row          the log afterwards, at all three points
===============  =======================================
approved         approved, then withdrawn; neither when the write fails
withdrawn        approved, then withdrawn, once
send refused     approved, then refused
===============  =======================================

The cancel always reaches the turn's caller.
"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest
from test_app_own_bots_unattended_consent import (  # noqa: F401 - the fixture is autouse
    APP,
    _isolated_home,
)

from kiro_crew.apps import app_member_unattended as mu
from kiro_crew.apps import crew_api_grant
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import crew_api_app_turn as turns
from kiro_crew.dashboard import crew_api_unattended as cu
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.testing.wait import async_wait_until

GRANT = "g1"
APPROVED, WITHDRAWN = "auto_approved", "auto_approve_declined"
STAGES = ["queued", "writing", "written"]
STOPS = ["cancelled", "gateway stops"]


class _Log:
    """The audit log. The write of *held*'s row stops at *stage* until ``release``."""

    def __init__(self, held: str, stage: str, *, fails: bool = False) -> None:
        self.held, self.stage, self.fails = held, stage, fails
        self.rows: list[str] = []
        self.reached, self.release = threading.Event(), threading.Event()

    def before_write(self) -> None:
        """Called on the loop right before the held row's write is handed to the pool."""
        if self.stage == "queued":
            asyncio.get_running_loop().run_in_executor(None, self._hold)

    def _hold(self) -> None:
        self.reached.set()
        assert self.release.wait(30)

    def log_tool_invocation(self, *, outcome: str, **_row: Any) -> None:
        held = outcome == self.held
        if held and self.stage == "written":
            self.rows.append(outcome)
        if held and self.stage != "queued":
            self._hold()
        if held and self.fails:
            raise OSError("disk full")
        if not (held and self.stage == "written"):
            self.rows.append(outcome)

    def log_api_access(self, *, operation: str, **_row: Any) -> None:
        self.log_tool_invocation(outcome=operation)


def _stop(coro: Any, log: _Log, how: str) -> None:
    """Run *coro* on a one-thread pool and stop it once *log* holds the write."""

    async def releases_when_cancelled() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)  # a cancelled write leaves the pool's queue first
            log.release.set()

    async def main() -> asyncio.Task[Any]:
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
        turn = asyncio.ensure_future(coro)
        await async_wait_until(log.reached.is_set)
        if how == "cancelled":
            turn.cancel()
            await asyncio.sleep(0)  # a cancelled write leaves the pool's queue first
            log.release.set()
            await asyncio.wait({turn}, timeout=30)
        else:
            # ``asyncio.run`` then ends as the gateway's does: every task is cancelled,
            # and the pool is joined.
            asyncio.ensure_future(releases_when_cancelled())
            await asyncio.sleep(0)
        return turn

    try:
        assert asyncio.run(main()).cancelled()
    finally:
        log.release.set()


@pytest.fixture(name="world")
def world_fixture(monkeypatch) -> SimpleNamespace:
    """One listed call that nobody has to approve; the hooks run right before a write."""
    from kiro_crew import person_ask

    world = SimpleNamespace(before_approved=lambda: None, before_withdrawn=lambda: None)
    world.withdrawn = False

    async def nobody(_event: Any, **_kw: Any) -> bool:
        return False

    def permits() -> bool:
        first, world.before_approved = world.before_approved, lambda: None
        first()
        return True

    def writer_active(_app: str) -> bool:
        if world.withdrawn:
            world.before_withdrawn()
        return world.withdrawn

    monkeypatch.setattr(cu, "listed_call", lambda *_a, **_kw: (APP, "fs_read"))
    monkeypatch.setattr(cu, "_policy_permits", permits)
    monkeypatch.setattr(person_ask, "needs_person", nobody)
    monkeypatch.setattr(chat_runner, "_operator_confirms_call", lambda _s, _e: False)
    monkeypatch.setattr(crew_api_grant, "record_writes", lambda _app: 0)
    monkeypatch.setattr(crew_api_grant, "record_writer_active", writer_active)
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: SimpleNamespace())
    monkeypatch.setattr(turns, "grant_of", lambda _slot: GRANT)
    return world


def _event() -> Any:
    return SimpleNamespace(request_id="r1", tool_kind="read", title="fs_read")


def _cleared() -> Any:
    row = {"session_key": "k", "agent": "scout", "source": "app_member"}
    return cu.audited_listed_call(GRANT, _event(), None, row, own_bots=True)


def _use(monkeypatch: Any, log: _Log) -> None:
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: log)


@pytest.mark.parametrize("how", STOPS)
@pytest.mark.parametrize("stage", STAGES)
def test_the_approved_row_is_followed_by_the_withdrawn_one(world, monkeypatch, stage, how) -> None:
    log = _Log(APPROVED, stage)
    _use(monkeypatch, log)
    world.before_approved = log.before_write
    _stop(_cleared(), log, how)
    assert log.rows == [APPROVED, WITHDRAWN]


@pytest.mark.parametrize("how", STOPS)
@pytest.mark.parametrize("stage", ["queued", "writing"])
def test_an_approved_row_that_was_not_written_gets_no_withdrawn_one(
    world, monkeypatch, stage, how
) -> None:
    log = _Log(APPROVED, stage, fails=True)
    _use(monkeypatch, log)
    world.before_approved = log.before_write
    _stop(_cleared(), log, how)
    assert log.rows == []


@pytest.mark.parametrize("how", STOPS)
@pytest.mark.parametrize("stage", STAGES)
def test_the_withdrawn_row_is_written_once(world, monkeypatch, stage, how) -> None:
    log = _Log(WITHDRAWN, stage)
    _use(monkeypatch, log)
    world.withdrawn, world.before_withdrawn = True, log.before_write
    _stop(_cleared(), log, how)
    assert log.rows == [APPROVED, WITHDRAWN]


@pytest.mark.parametrize("how", STOPS)
@pytest.mark.parametrize("stage", STAGES)
def test_a_bots_turn_that_ends_early_still_records_its_approval_withdrawn(
    monkeypatch, stage, how
) -> None:
    log = _Log(WITHDRAWN, stage)
    _use(monkeypatch, log)
    rung = mu.MemberUnattended(
        APP, GRANT, session_key="k", agent="scout", hooks=object(), remote_mark=0
    )
    rung._pending = ({"session_key": "k", "tool_name": "fs_read"}, {})

    async def ends_early() -> None:
        log.before_write()
        await rung.settle(ended_early=True)

    _stop(ends_early(), log, how)
    assert log.rows == [WITHDRAWN]


def test_a_gateway_that_ends_with_the_turn_still_records_its_approval_withdrawn(
    monkeypatch,
) -> None:
    """The turn fails in the loop's last pass: nothing it starts then gets a first step."""
    from kiro_crew.apps.agent_turn_sdk import AgentTurnSDK

    log = _Log("none", "queued")
    _use(monkeypatch, log)
    rung = mu.MemberUnattended(
        APP, GRANT, session_key="k", agent="scout", hooks=object(), remote_mark=0
    )
    rung._pending = ({"session_key": "k", "tool_name": "fs_read"}, {})

    async def nothing(*_a: Any, **_kw: Any) -> Any:
        return None

    async def agent(*_a: Any, **_kw: Any) -> str:
        return "worker"

    async def opened(*_a: Any, **_kw: Any) -> tuple[Any, bool, bool]:
        return SimpleNamespace(), True, False

    async def for_turn(*_a: Any, **_kw: Any) -> Any:
        return rung

    monkeypatch.setattr(mu, "for_turn", for_turn)
    sdk = AgentTurnSDK.__new__(AgentTurnSDK)
    object.__setattr__(sdk, "_app", APP)

    async def main() -> asyncio.Task[Any]:
        running, fail = asyncio.Event(), asyncio.Event()

        async def drive(*_a: Any, **_kw: Any) -> Any:
            running.set()
            await fail.wait()
            raise ConnectionResetError

        for name, stand_in in {
            "_manager": lambda: SimpleNamespace(get_or_create=opened),
            "_hooks": lambda: None,
            "_require_spawn_permit": agent,
            "_require_recorded_agent": agent,
            "_end": nothing,
            "_drive": drive,
        }.items():
            monkeypatch.setattr(AgentTurnSDK, name, staticmethod(stand_in))
        turn = asyncio.ensure_future(
            sdk.run_member_turn(
                "k",
                "hi",
                bot="scout",
                agent="worker",
                cwd="/",
                before_open=nothing,
                verify_open=nothing,
                timeout_secs=None,
                cancel_ack_secs=1,
            )
        )
        await running.wait()
        fail.set()
        return turn

    assert asyncio.run(main()).done()
    assert log.rows == [WITHDRAWN]


@pytest.mark.parametrize("how", STOPS)
@pytest.mark.parametrize("stage", STAGES)
def test_a_refused_send_is_recorded_after_its_approved_row(world, monkeypatch, stage, how) -> None:
    from kiro_crew import agent_sdk

    refused, _extra = agent_sdk.batch_guard_refusal_outcome(None)
    log = _Log(refused, stage)
    _use(monkeypatch, log)

    class _Refuses:
        async def approve_tool(self, _request_id: str, *, withdraw_if: Any = None) -> bool:
            log.before_write()
            return False

    turn = SimpleNamespace(
        slot=SimpleNamespace(agent="scout", key="k"),
        state=None,
        session_key="k",
        client=_Refuses(),
        _gate_failed_closed=True,
    )
    _stop(cu.approve_listed_call(turn, _event(), False, {}), log, how)
    assert log.rows == [APPROVED, refused]
