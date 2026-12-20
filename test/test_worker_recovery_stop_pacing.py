"""A Stop on an idle worker whose resume is due but not yet sent drops that resume.

The entry stays in ``_Recovery.due`` from the moment the loop picks it until its
dispatch claims it (``_claim``), so ``stop_waits`` finds it at each point in between:
before the pace sleep, during it, and while the resume is prepared. With no Stop each
due worker is sent once. Waits on events, never on a clock.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.testing.wait import finished


def _slot(name: str) -> Any:
    return SimpleNamespace(key=name, _turns_started=0, messages=[])


class _World:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, names: list[str]) -> None:
        monkeypatch.setattr(wr, "_track", lambda *_a: None)
        self.rec = wr._Recovery(SimpleNamespace(_slots={n: _slot(n) for n in names}))
        self.sent: list[str] = []
        self.told: list[str] = []
        self.prepared = asyncio.Event()
        self.prepare_gate: asyncio.Event | None = None
        rec = self.rec

        async def fake_resume(
            name: str, reason: str, detail: str, picked: Any = None, saved: Any = None
        ) -> None:
            if reason == "stopped":
                self.told.append(name)
                return
            self.prepared.set()
            if self.prepare_gate is not None:
                await self.prepare_gate.wait()  # the resume's own reads before its dispatch
            # With no _claim, every one is sent.
            if getattr(rec, "_claim", lambda _n, _p: True)(name, picked):
                self.sent.append(name)

        monkeypatch.setattr(rec, "_resume", fake_resume)
        now = wr.time.monotonic()
        for i, name in enumerate(names):
            rec.due[name] = (now - 10 + i, "restart", "")

    def stop(self, name: str) -> bool:
        return self.rec.stop_waits(self.rec.state._slots[name], False) is not None

    async def drain(self) -> None:
        await finished(self.rec._run(), "rec._run()")
        await finished(asyncio.gather(*list(self.rec.inflight)), "the started resumes")


def test_with_no_stop_each_due_worker_is_sent_once(monkeypatch) -> None:
    monkeypatch.setattr(
        wr, "RESUMES_PER_SEC", 1000.0
    )  # flake-ok: a rate, raised so pacing does not slow the test

    async def main() -> _World:
        world = _World(monkeypatch, ["a", "b"])
        await world.drain()
        return world

    world = asyncio.run(main())
    assert world.sent == ["a", "b"] and world.told == [] and world.rec.due == {}


def test_a_stop_before_the_pace_sleep_sends_nothing(monkeypatch) -> None:
    async def main() -> _World:
        world = _World(monkeypatch, ["a"])
        assert world.stop("a") is True
        await world.drain()
        return world

    world = asyncio.run(main())
    assert world.sent == [] and world.told == ["a"]


def test_a_stop_during_the_pace_sleep_drops_that_resume(monkeypatch) -> None:
    entered, release = asyncio.Event(), asyncio.Event()

    async def main() -> _World:
        world = _World(monkeypatch, ["a"])
        real = world.rec._paced

        async def held_pace(coro: Any, *, paced: bool = True) -> None:
            entered.set()  # where the pace sleep waits its turn
            await release.wait()
            await real(coro, paced=paced)

        monkeypatch.setattr(world.rec, "_paced", held_pace)
        loop = asyncio.ensure_future(world.rec._run())
        await asyncio.wait_for(entered.wait(), 30)
        assert world.stop("a") is True
        monkeypatch.setattr(world.rec, "_paced", real)
        release.set()
        await finished(loop, "rec._run()")
        await finished(asyncio.gather(*list(world.rec.inflight)), "the started resumes")
        return world

    world = asyncio.run(main())
    assert world.sent == [] and world.told == ["a"]


def test_a_stop_while_the_resume_is_prepared_drops_its_dispatch(monkeypatch) -> None:
    async def main() -> _World:
        world = _World(monkeypatch, ["a"])
        world.prepare_gate = asyncio.Event()
        loop = asyncio.ensure_future(world.rec._run())
        await asyncio.wait_for(world.prepared.wait(), 30)  # between the sleep and the dispatch
        assert world.stop("a") is True
        world.prepare_gate.set()
        await finished(loop, "rec._run()")
        await finished(asyncio.gather(*list(world.rec.inflight)), "the started resumes")
        return world

    world = asyncio.run(main())
    assert world.sent == [] and world.told == ["a"] and world.rec.due == {}


def test_a_stop_while_a_signed_out_resume_is_prepared_drops_its_dispatch(monkeypatch) -> None:
    """The sign-in poll picks a parked worker into ``due`` as a due one is, so a Stop
    between the poll's send and the dispatch drops it."""
    monkeypatch.setattr(
        wr, "SIGN_IN_POLL_SECS", 0.0
    )  # flake-ok: the poll runs at the loop's first pass; no assertion rides on it

    async def main() -> _World:
        world = _World(monkeypatch, [])
        world.rec.state._slots["a"] = _slot("a")
        world.rec.signed_out.add("a")
        world.prepare_gate = asyncio.Event()
        loop = asyncio.ensure_future(world.rec._run())
        await asyncio.wait_for(world.prepared.wait(), 30)  # between the poll and the dispatch
        assert world.stop("a") is True
        world.prepare_gate.set()
        await finished(loop, "rec._run()")
        await finished(asyncio.gather(*list(world.rec.inflight)), "the started resumes")
        return world

    world = asyncio.run(main())
    assert world.sent == [] and world.told == ["a"] and world.rec.due == {}


def test_a_stop_while_a_resume_after_the_sign_in_is_back_is_prepared_drops_it(monkeypatch) -> None:
    """The last canary came back fine, so the poll sends every parked worker: each one
    is picked into ``due`` too, and a Stop before its dispatch drops it."""
    monkeypatch.setattr(
        wr, "SIGN_IN_POLL_SECS", 0.0
    )  # flake-ok: the poll runs at the loop's first pass; no assertion rides on it

    async def main() -> _World:
        world = _World(monkeypatch, [])
        world.rec.state._slots["a"] = _slot("a")
        world.rec.signed_out.add("a")
        world.rec.canary = "z"  # a canary that is not parked: the sign-in is back
        world.prepare_gate = asyncio.Event()
        loop = asyncio.ensure_future(world.rec._run())
        await asyncio.wait_for(world.prepared.wait(), 30)
        assert world.stop("a") is True
        world.prepare_gate.set()
        await finished(loop, "rec._run()")
        await finished(asyncio.gather(*list(world.rec.inflight)), "the started resumes")
        return world

    world = asyncio.run(main())
    assert world.sent == [] and world.told == ["a"] and world.rec.due == {}
    assert world.rec.canary == ""
