"""A KAS start whose engine gets no answer from Kiro is ended early and run once more.

What these tests pin: the engine's late view of its settings ends its process, once; the
second try and the claim's own second start take all the time they took before; a view that
comes in time, another failure and a cancelled start behave as they did; and a hung resume
is resumed again, not replaced by a new session.
"""

from __future__ import annotations

import asyncio
import importlib
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.acp import kas_shared_model_picker as picker
from kiro_crew.acp import runtime_spawn_launch
from kiro_crew.acp.session_handle_runtime_contract import (
    AcpRequestTimeout,
    AcpRuntimeDead,
    AcpRuntimeError,
)
from kiro_crew.agent_sdk import kas_model_catalog
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import await_until

_SERVING = {
    "_meta": {"kiro": {"sharedModelPicker": True, "extensionMethods": [picker.GET_STATE_METHOD]}}
}


#: Read at import, before a fixture shortens it.
_HUNG_AFTER_SECS = importlib.import_module("kiro_crew.acp.kas_hung_start").HUNG_AFTER_SECS


def test_a_slow_line_answers_before_the_limit_and_the_engine_gives_up_after_it():
    """6.1 s is the answer measured where a round trip takes 0.56 s; the engine waits 10 s."""
    assert 6.1 < _HUNG_AFTER_SECS < 10


def _hung_start() -> ModuleType:
    """Imported here, so that on a tree without it each test fails on its own."""
    return importlib.import_module("kiro_crew.acp.kas_hung_start")


class _Engine:
    """One process: its session start and its settings view answer, or hang until it ends."""

    def __init__(self, *, answers: bool, handle: object = None):
        self.answers, self.handle, self.kills = answers, handle, []
        self.pid = UNALLOCATABLE_PID
        self.ended = asyncio.Event()
        self.started = asyncio.Event()
        self.gate = asyncio.Event()
        self.gate.set()
        self.marked: list[str] = []
        self._agent_capabilities, self._answer_tasks = _SERVING, set()
        self._harness = SimpleNamespace()
        self._account_read_hung: asyncio.Event | None = None

    async def spawn(self, **_kw: object) -> None:
        runtime_spawn_launch._start_shared_model_picker_read(self)  # type: ignore[arg-type]

    async def _hang(self) -> None:
        await self.ended.wait()
        raise AcpRuntimeDead("killed")

    async def _send_and_await(self, *_a: object, **_kw: object) -> dict:
        if not self.answers:
            await self._hang()
        return {"settings": []}

    async def create_session(self, *, on_gate_acquired=None, **_kw: object) -> object:
        self.started.set()
        if on_gate_acquired is not None:
            await self.gate.wait()
            on_gate_acquired(0, "session_new")
        if not self.answers:
            await self._hang()
        return self.handle

    async def kill(self, *, expected: bool = False, reason: str = "") -> None:
        self.kills.append(reason)
        self.process_tree_confirmed_dead = True
        self.ended.set()

    def _mark_dead(self, reason: str, *, expected: bool = False) -> None:
        self.marked.append(reason)
        self.ended.set()

    async def settle_stderr(self) -> None: ...

    def is_alive(self) -> bool:
        return not self.ended.is_set()

    def __getattr__(self, name: str) -> object:
        value = MagicMock(return_value=False)
        self.__dict__[name] = value
        return value


@pytest.fixture(autouse=True)
def _soon(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(kas_model_catalog, "spawn_identity", lambda _harness: "")
    try:
        soon = 0.01
        _floor_monkeypatch.setattr(
            _hung_start(), "HUNG_AFTER_SECS", soon
        )  # flake-ok: the tests wait for the event it sets, never for the time
    except ModuleNotFoundError:
        pass  # a tree without it: each test fails on its own


async def _start(engines: list[_Engine], tmp_path: Path, *, resume: str = "") -> AcpProvider:
    provider = AcpProvider(acp_backend="kas")
    provider._client._work_dir = str(tmp_path)
    provider._client._resume_session_id = resume
    with (
        patch("kiro_crew.providers.acp.AcpRuntime", side_effect=engines),
        patch(
            "kiro_crew.providers.acp.AcpSessionProvider",
            side_effect=lambda h, r, **kw: MagicMock(_handle=h, _runtime=r, resumed=False),
        ),
    ):
        start = asyncio.ensure_future(provider._start_kiro_runtime())
        try:
            await await_until(start, what="a start with an engine that answers nothing")
        finally:
            start.cancel()
    return provider


def _handle() -> MagicMock:
    handle = MagicMock(session_id="sess-1", memory_mode="persistent", available_models=[])
    handle.set_model = AsyncMock()
    handle.refresh_available_models = AsyncMock(return_value=[])
    return handle


@pytest.mark.asyncio
async def test_a_hung_start_is_ended_and_run_once_more(tmp_path: Path, caplog):
    hung, good = _Engine(answers=False), _Engine(answers=True, handle=_handle())
    with caplog.at_level("INFO", logger="kiro_crew.providers.acp"):
        provider = await _start([hung, good], tmp_path)
    assert len(hung.marked) == len(hung.kills) == 1 and not good.kills
    assert provider._client._runtime is good
    ours = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.providers.acp"]
    said = [line for line in ours if "starting once more" in line]
    assert len(said) == 1 and "no answer from Kiro" in said[0]


@pytest.mark.asyncio
async def test_the_second_try_is_never_ended_early(tmp_path: Path):
    """It waits for as long as the engine takes, and its own failure is the start's."""
    hung, slow = _Engine(answers=False), _Engine(answers=False)
    start = asyncio.ensure_future(_start([hung, slow], tmp_path))
    await await_until(slow.started)
    await _late(slow)
    await asyncio.sleep(0)
    assert not slow.marked and not start.done()
    slow.ended.set()
    with pytest.raises(AcpRuntimeDead):
        await start


async def _late(engine: _Engine) -> None:
    assert engine._account_read_hung is not None
    await await_until(engine._account_read_hung)


@pytest.mark.asyncio
async def test_the_claims_second_start_is_not_ended_early(tmp_path: Path):
    slow = _Engine(answers=False)
    with importlib.import_module("kiro_crew.agent_sdk.start_patience").patient_start():
        start = asyncio.ensure_future(_start([slow], tmp_path))
    await await_until(slow.started)
    await _late(slow)
    await asyncio.sleep(0)
    assert not slow.marked and not start.done()
    slow.ended.set()
    with pytest.raises(AcpRuntimeDead):
        await start


@pytest.mark.asyncio
async def test_a_hung_resume_is_resumed_again(tmp_path: Path):
    """The load answers ``None`` when its engine died, which would start a new session."""
    hung, good = _Engine(answers=False), _Engine(answers=True)
    asked: list[tuple[object, str]] = []

    async def load(_self: object, runtime: _Engine, _file: str, sid: str, *_a, **_kw):
        asked.append((runtime, sid))
        if runtime.answers:
            return _handle()
        await runtime.ended.wait()
        return None

    with patch.object(AcpProvider, "_load_session_with_retry", load):
        provider = await _start([hung, good], tmp_path, resume="sess-1")
    assert asked == [(hung, "sess-1"), (good, "sess-1")]
    assert not hung.started.is_set() and not good.started.is_set()
    assert not provider._history_replay_needed


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [AcpRuntimeError("refused"), AcpRuntimeDead("died")])
async def test_another_failure_is_passed_on_as_it_is(error: Exception):
    engine = _Engine(answers=True)
    engine._account_read_hung = asyncio.Event()

    async def fails() -> None:
        raise error

    with pytest.raises(type(error)) as raised:
        await _hung_start().unless_hung(engine, fails())
    assert raised.value is error and not engine.marked


@pytest.mark.asyncio
async def test_an_answer_in_time_ends_the_watch(tmp_path: Path):
    """Set and cleared by the read itself, so a view that came late ends nothing later."""
    engine = _Engine(answers=True)
    await engine.spawn()
    await asyncio.gather(*engine._answer_tasks)
    assert engine._account_read_hung is not None and not engine._account_read_hung.is_set()


@pytest.mark.asyncio
async def test_a_cancelled_start_is_cancelled_and_leaves_no_watch():
    engine = _Engine(answers=False)
    engine._account_read_hung = asyncio.Event()
    start = asyncio.ensure_future(_hung_start().unless_hung(engine, engine.create_session()))
    await await_until(engine.started)
    before = len(asyncio.all_tasks())
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start
    engine._account_read_hung.set()
    await asyncio.sleep(0)
    assert not engine.marked and len(asyncio.all_tasks()) < before


@pytest.mark.asyncio
async def test_a_start_in_the_queue_is_left_to_wait(tmp_path: Path):
    """Ended there, it would still take its place, and then a second one."""
    hung, good = _Engine(answers=False), _Engine(answers=True, handle=_handle())
    hung.gate.clear()
    start = asyncio.ensure_future(_start([hung, good], tmp_path))
    await await_until(hung.started)
    await _late(hung)
    await asyncio.sleep(0)
    assert not hung.marked
    hung.gate.set()
    provider = await await_until(start)
    assert len(hung.marked) == 1 and provider._client._runtime is good


@pytest.mark.asyncio
async def test_a_new_session_after_a_failed_load_is_not_ended_early(tmp_path: Path):
    """Run again, the start would load the record that was just given up."""
    slow = _Engine(answers=False)
    with patch.object(AcpProvider, "_load_session_with_retry", AsyncMock(return_value=None)):
        start = asyncio.ensure_future(_start([slow], tmp_path, resume="sess-1"))
        await await_until(slow.started)
        await _late(slow)
        await asyncio.sleep(0)
        assert not slow.marked and not start.done()
        slow.ended.set()
        with pytest.raises(AcpRuntimeDead):
            await start


@pytest.mark.asyncio
async def test_no_second_engine_while_the_first_may_still_run(tmp_path: Path):
    """The chat's claim starts it once more then, with a provider of its own."""
    hung = _Engine(answers=False)

    async def kill(**_kw: object) -> None:
        raise RuntimeError("still draining")

    hung.kill = kill  # type: ignore[method-assign]
    with pytest.raises(_hung_start().KasStartHung) as raised:
        await _start([hung], tmp_path)
    assert raised.value.new_start_reads_again is True


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [False, True])
async def test_a_view_that_timed_out_stays_late_and_an_error_is_an_answer(answered: bool):
    """A start can wait in the queue for longer than the view is waited for."""
    engine = _Engine(answers=True)

    async def fails(*_a: object, **_kw: object) -> dict:
        assert engine._account_read_hung is not None
        await await_until(engine._account_read_hung)
        raise AcpRuntimeError("cannot be read") if answered else AcpRequestTimeout("view", 10)

    engine._send_and_await = fails  # type: ignore[method-assign]
    await engine.spawn()
    hung = engine._account_read_hung
    await asyncio.gather(*engine._answer_tasks)
    assert hung is not None and hung.is_set() is not answered
