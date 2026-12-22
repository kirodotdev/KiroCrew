"""A chat a person started resumes when it is due, however many workers the recovery paces.

Every paced start goes through ``_Recovery._paced``, whichever of the loop's three lists it
came from: throttle holds, due workers, workers parked by a sign-out. The clock is the
test's own, moved by the pace sleep alone.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.dashboard import transient_resume as tr
from kiro_crew.dashboard import worker_recovery as wr

WORKERS = 200


@pytest.mark.parametrize("source", ["holds", "due", "signed_out"])
@pytest.mark.parametrize("due_in", [0.0, 1.2], ids=["due before", "comes due while paced"])
def test_a_persons_due_chat_never_waits_for_the_paced_workers(monkeypatch, source, due_in) -> None:
    now = [1000.0]
    real_sleep = asyncio.sleep

    async def pace(secs: float) -> None:
        await real_sleep(0)  # what was started runs before the time passes
        now[0] += secs

    clock = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr(wr, "time", clock)  # flake-ok: wr's own name, not the stdlib clock
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    monkeypatch.setattr(wr, "SIGN_IN_POLL_SECS", 0.0)
    rec = wr._Recovery(SimpleNamespace(_slots={}))
    started: dict[str, float] = {}

    async def send(name: str, _picked: Any) -> None:
        started[name] = now[0]
        rec.due.pop(name, None)
        rec.kick.set()

    async def release(name: str) -> None:
        started[name] = now[0]

    monkeypatch.setattr(rec, "_send_due", send)
    monkeypatch.setattr(rec, "_release_hold", release)
    names = [f"w{i:03}" for i in range(WORKERS)]
    if source == "holds":
        rec.holds.update(dict.fromkeys(names, now[0] - 1))
    elif source == "due":
        rec.due.update(dict.fromkeys(names, (now[0] - 1, "restart", "")))
    else:
        rec.signed_out.update(names)
        rec.canary = "came-back"  # its turn ended with no refusal: every parked one goes on
    due_at = now[0] + due_in
    rec.due["person"] = (due_at, tr.REASON, "")
    rec.chat_waits["person"] = tr.Wait(lambda: None, 1, 0, 0, True, True)

    async def main() -> None:
        monkeypatch.setattr(wr.asyncio, "sleep", pace)
        await asyncio.wait_for(rec._run(), 30)
        await asyncio.gather(*list(rec.inflight))

    asyncio.run(main())
    assert started["person"] - due_at <= 1.0 / wr.RESUMES_PER_SEC
    workers = sorted(started[n] for n in names)
    assert len(workers) == WORKERS  # none is lost, and they keep their pace
    assert workers[-1] - workers[0] >= (WORKERS - 1) / wr.RESUMES_PER_SEC - 1e-6
