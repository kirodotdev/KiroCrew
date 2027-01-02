"""A Stop on a later worker while an earlier one is paced does not end the loop.

``_Recovery._run`` walks a snapshot of its held retries and of its parked signed-out
workers, and paces each release or resume. A Stop on a later entry lands during that
pacing and takes the entry from the live mapping; the loop then skips it: no raise,
the stopped worker is not released, and the entries after it still go. With the
runtime fabric off no hold is ever placed, so this path is not reached. Waits on
events, never on a clock.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _slot(name: str) -> Any:
    # A running turn that streamed a reply (``_chunk_seq`` past the send's 0).
    return SimpleNamespace(key=name, _turns_started=0, messages=[], turn_running=True, _chunk_seq=1)


def _rec(monkeypatch: pytest.MonkeyPatch, names: list[str]) -> Any:
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    monkeypatch.setattr(
        wr, "RESUMES_PER_SEC", 1000.0
    )  # flake-ok: a rate, raised so pacing does not slow the test
    return wr._Recovery(SimpleNamespace(_slots={n: _slot(n) for n in names}))


def _stop_on_first_pace(rec: Any, victim: str) -> None:
    """The first paced start lets a Stop on *victim* land before it goes on."""
    paced = rec._paced

    async def stop_then_pace(coro: Any, **kw: Any) -> None:
        if victim in rec.state._slots and not getattr(rec, "_stopped_once", False):
            rec._stopped_once = True
            rec.stop_waits(rec.state._slots[victim], False)
        await paced(coro, **kw)

    rec._paced = stop_then_pace


async def _drain(rec: Any) -> None:
    await finished(rec._run(), "rec._run()")
    await finished(asyncio.gather(*list(rec.inflight)), "the started releases")


def test_a_stop_on_a_later_hold_while_one_is_paced_skips_only_it(monkeypatch) -> None:
    async def main() -> tuple[Any, list[str]]:
        rec = _rec(monkeypatch, ["a", "b", "c"])
        released: list[str] = []

        async def fake_release(name: str) -> None:
            released.append(name)

        rec._release_hold = fake_release
        now = wr.time.monotonic()
        for name in ("a", "b", "c"):
            rec.holds[name] = now - 1  # all three ended together
        _stop_on_first_pace(rec, "b")
        await _drain(rec)
        return rec, released

    rec, released = asyncio.run(main())
    assert released == ["a", "c"]
    assert rec.holds == {}


def test_a_hold_replaced_while_one_is_paced_waits_for_its_own_deadline(monkeypatch) -> None:
    async def main() -> list[tuple[str, bool]]:
        rec = _rec(monkeypatch, ["a", "b"])
        released: list[tuple[str, bool]] = []
        new_until = [0.0]

        async def fake_release(name: str) -> None:
            # Whether its own hold had ended when it was released.
            released.append((name, name != "b" or wr.time.monotonic() >= new_until[0]))

        rec._release_hold = fake_release
        now = wr.time.monotonic()
        rec.holds["a"] = rec.holds["b"] = now - 1
        paced = rec._paced

        async def replace_then_pace(coro: Any, **kw: Any) -> None:
            if not released and "b" in rec.holds:  # a Stop, then a new hold of its own
                rec.stop_waits(rec.state._slots["b"], False)
                new_until[0] = wr.time.monotonic() + 0.05
                rec.hold("b", new_until[0])
            await paced(coro, **kw)

        rec._paced = replace_then_pace
        await _drain(rec)
        return released

    # b's new hold is released once, at its own deadline, not with the stopped one.
    assert asyncio.run(main()) == [("a", True), ("b", True)]


def test_a_stop_on_a_later_parked_worker_while_one_is_paced_skips_only_it(monkeypatch) -> None:
    monkeypatch.setattr(wr, "SIGN_IN_POLL_SECS", 0.0)

    async def main() -> tuple[list[str], list[str]]:
        rec = _rec(monkeypatch, ["a", "b", "c", "z"])
        sent: list[str] = []
        told: list[str] = []

        async def fake_resume(
            name: str, reason: str, detail: str, picked: Any = None, saved: Any = None
        ) -> None:
            if reason == "stopped":
                told.append(name)
            elif rec._claim(name, picked):
                sent.append(name)

        rec._resume = fake_resume
        rec.signed_out = {"a", "b", "c"}
        rec.canary = "z"  # its turn ran: the sign-in is back, every parked worker goes
        _stop_on_first_pace(rec, "b")
        await _drain(rec)
        assert rec.signed_out == set() and rec.due == {}
        return sent, told

    sent, told = asyncio.run(main())
    assert sorted(sent) == ["a", "c"]
    assert told == ["b"]


def test_off_no_hold_is_placed(monkeypatch) -> None:
    from kiro_crew import edition_locks

    monkeypatch.setattr(edition_locks, "runtime_fabric_on", lambda: False)
    monkeypatch.setattr(wr, "is_bound", lambda _key: True)
    state = SimpleNamespace(_slots={})
    turn = SimpleNamespace(state=state, slot=_slot("a"), session_key="k")

    assert asyncio.run(wr.hold_instead_of_sleep(turn, 5.0)) is False
    assert getattr(state, wr._ATTR, None) is None  # no recovery, so no hold to release
