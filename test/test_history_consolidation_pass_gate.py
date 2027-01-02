"""Up to ``CONSOLIDATION_LANES`` consolidation passes run at once, each on its own lane.

Each pass spends minutes on embeds and store writes in the same process that
serves HTTP and the websocket, so the gate bounds how many run side by side. Below
that bound they do run side by side: on a test host a few hundred closed
chats consolidated one at a time through one ``_consolidate`` session took 1-2 hours
and kept the background KAS busy. These tests pin the gate: eight sessions' passes
overlap, each turn takes a different lane key, a ninth waits, and a pass that raises
or is cancelled never strands a slot or a lane.
"""

import asyncio
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import consolidation_gate
from kiro_crew import history as history_mod
from kiro_crew.consolidation_gate import (
    CONSOLIDATE_KEYS,
    CONSOLIDATION_LANES,
    consolidation_lane,
    consolidation_pass_gate,
)
from kiro_crew.history import ConversationLog, HistoryConsolidator
from kiro_crew.testing.wait import until_parked

# The lanes are Runtime Fabric behaviour; main's one-pass gate is the fabric-off case.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

KEYS = tuple(f"dashboard:chat-gate-{n}" for n in range(CONSOLIDATION_LANES + 1))


def _consolidator(tmp_path) -> HistoryConsolidator:
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    with history_mod.allow_on_loop_persist():
        for key in KEYS:
            for i in range(3):
                log.append(key, "user", f"{key} m{i}")
    memory = MagicMock()
    memory.read_preferences.return_value = ""
    memory.read_projects.return_value = ""
    return HistoryConsolidator(
        log=log, memory=memory, migrated=True, history_idle_secs=0, sessions=None
    )


def _all_free(width: int = CONSOLIDATION_LANES) -> bool:
    return consolidation_pass_gate()._value == width  # type: ignore[attr-defined]


@pytest.fixture
def width(fabric_off_and_on) -> int:
    """How many passes the gate lets run at once: one off, as on main."""
    return CONSOLIDATION_LANES if fabric_off_and_on else 1


@pytest.mark.asyncio
async def test_eight_passes_overlap_each_on_its_own_lane_and_a_ninth_waits(tmp_path) -> None:
    c = _consolidator(tmp_path)
    lanes: list[str] = []
    entered = asyncio.Event()
    release = asyncio.Event()
    in_flight = 0
    peak = 0

    async def _turn(_prompt: str, session_key: str = "", **_kw: Any) -> dict:
        nonlocal in_flight, peak
        async with consolidation_lane() as lane:
            lanes.append(lane)
            in_flight += 1
            peak = max(peak, in_flight)
            if in_flight == CONSOLIDATION_LANES:
                entered.set()
            await asyncio.wait_for(release.wait(), timeout=30)
            in_flight -= 1
        return {"history_entry": "e"}

    with patch.object(c, "_call_llm", _turn):
        passes = [asyncio.create_task(c._consolidate(key)) for key in KEYS]
        await asyncio.wait_for(entered.wait(), timeout=30)
        await until_parked(consolidation_pass_gate())  # the ninth
        assert in_flight == CONSOLIDATION_LANES
        assert sorted(lanes) == sorted(CONSOLIDATE_KEYS)
        release.set()
        await asyncio.wait_for(asyncio.gather(*passes), timeout=30)

    assert peak == CONSOLIDATION_LANES
    assert len(lanes) == len(KEYS)
    assert _all_free()


@pytest.mark.asyncio
async def test_a_raising_pass_releases_its_slot(width, tmp_path) -> None:
    c = _consolidator(tmp_path)

    async def _boom(*_a: Any, **_kw: Any) -> dict:
        raise RuntimeError("boom")

    with patch.object(c, "_call_llm", _boom):
        with pytest.raises(RuntimeError):
            await c._consolidate(KEYS[0])

    assert _all_free(width)


@pytest.mark.asyncio
async def test_a_pass_cancelled_while_queued_leaves_the_slots_to_the_holders(
    width, tmp_path
) -> None:
    c = _consolidator(tmp_path)
    held = 0
    full = asyncio.Event()
    release = asyncio.Event()

    async def _turn(*_a: Any, **_kw: Any) -> dict:
        nonlocal held
        held += 1
        if held == width:
            full.set()
        await asyncio.wait_for(release.wait(), timeout=30)
        return {"history_entry": "e"}

    with patch.object(c, "_call_llm", _turn):
        holders = [asyncio.create_task(c._consolidate(k)) for k in KEYS[:width]]
        await asyncio.wait_for(full.wait(), timeout=30)
        queued = asyncio.create_task(c._consolidate(KEYS[width]))
        await until_parked(consolidation_pass_gate())
        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await queued
        assert consolidation_pass_gate().locked()
        release.set()
        await asyncio.wait_for(asyncio.gather(*holders), timeout=30)

    assert _all_free(width)


@pytest.mark.asyncio
async def test_a_lane_is_given_back_after_its_turn() -> None:
    async with consolidation_lane() as first:
        async with consolidation_lane() as second:
            assert first != second
    async with consolidation_lane() as again:
        assert again in CONSOLIDATE_KEYS


@pytest.mark.asyncio
async def test_two_model_turns_at_once_run_on_two_session_keys(tmp_path, monkeypatch) -> None:
    """The turn itself, not only the gate: one shared ``_consolidate`` key made every
    turn wait for the one before it on that session."""
    import contextlib

    from kiro_crew import history_consolidation_pass as hcp

    c = _consolidator(tmp_path)
    c._sessions = MagicMock()
    keys: list[str] = []
    bodies: list[int] = []
    both = asyncio.Event()

    @contextlib.asynccontextmanager
    async def _turn(_sessions, **kwargs):
        keys.append(kwargs["session_key"])
        yield MagicMock()

    async def _collect(*_a: Any, **_kw: Any) -> dict:
        bodies.append(1)
        if len(bodies) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), timeout=30)
        return {"history_entry": "e"}

    from kiro_crew import history_consolidation

    monkeypatch.setattr(history_consolidation, "background_turn", _turn)
    monkeypatch.setattr(hcp, "_facade_stream_and_collect_json", _collect)
    await asyncio.wait_for(
        asyncio.gather(
            c._call_llm("p", session_key=KEYS[0]), c._call_llm("p", session_key=KEYS[1])
        ),
        timeout=30,
    )
    assert len(set(keys)) == 2 and set(keys) <= set(CONSOLIDATE_KEYS)


class _RecordingGate(asyncio.Semaphore):
    """The real one-slot gate, plus an event set when a pass has to queue on it."""

    def __init__(self) -> None:
        super().__init__(1)
        self.queued = asyncio.Event()

    async def acquire(self) -> bool:
        if self.locked():
            self.queued.set()
        return await super().acquire()


@pytest.mark.usefixtures("runtime_fabric_off")
@pytest.mark.asyncio
async def test_two_sessions_passes_never_overlap_and_both_run(tmp_path, monkeypatch) -> None:
    c = _consolidator(tmp_path)
    gate = _RecordingGate()
    monkeypatch.setattr(consolidation_gate, "consolidation_pass_gate", lambda: gate)
    in_flight = 0
    peak = 0
    ran: list[str] = []
    first_entered = asyncio.Event()
    second_entered = asyncio.Event()

    async def _turn(_prompt: str, session_key: str = "", **_kw: Any) -> dict:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        ran.append(session_key)
        if len(ran) == 1:
            first_entered.set()
            # Hold the first pass until the second either queues on the gate
            # or, with no gate, reaches its own provider turn beside this one.
            waiters = [
                asyncio.ensure_future(gate.queued.wait()),
                asyncio.ensure_future(second_entered.wait()),
            ]
            await asyncio.wait(waiters, timeout=30, return_when=asyncio.FIRST_COMPLETED)
            for w in waiters:
                w.cancel()
        else:
            second_entered.set()
        in_flight -= 1
        return {"history_entry": "e"}

    with patch.object(c, "_call_llm", _turn):
        first = asyncio.create_task(c._consolidate(KEYS[0]))
        await asyncio.wait_for(first_entered.wait(), timeout=30)
        second = asyncio.create_task(c._consolidate(KEYS[1]))
        await asyncio.wait_for(asyncio.gather(first, second), timeout=30)

    assert peak == 1
    assert sorted(ran) == sorted(KEYS[:2])
