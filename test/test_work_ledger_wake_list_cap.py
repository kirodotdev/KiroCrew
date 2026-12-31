"""A work-ledger tick that finds more than ``irq._MAX_LIST`` wakes names every item.

The kernel spells out the first eight briefs of a wake and folds the rest into
"(+n more)", and the probe has already charged every token it handed over. An item
folded into that tail must still be named by a later wake, or the conductor never
hears about it from a wake at all.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import irq, work_ledger

CONDUCTOR = "chat-conductor"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    """Own data home per test, through ``_floor_monkeypatch`` so a test's
    ``monkeypatch.undo()`` cannot lift it."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))


class _Job:
    id = "loop-1"


class _Ctx:
    def __init__(self, message: str) -> None:
        self.message = message
        self.job = _Job()


def _ctx() -> _Ctx:
    return _Ctx(json.dumps({"conductor": CONDUCTOR}))


def _create(title: str) -> str:
    result = work_ledger.apply_conductor_action(
        CONDUCTOR, "create", title=title, acceptance={"kind": "human_approval"}
    )
    return str(result["item"].item_id)


def _unnamed(texts: list[str], items: list[str]) -> list[str]:
    """The *items* no wake names. Each wake names at most ``irq._MAX_LIST`` of them,
    folds none into a "(+n more)" tail, and none is named twice."""
    named: list[str] = []
    for text in texts:
        here = [item for item in items if f"item={item} " in text]
        assert len(here) <= irq._MAX_LIST
        assert "more)" not in text
        named.extend(here)
    assert len(named) == len(set(named))
    return [item for item in items if item not in named]


def _tick(probe) -> str | None:
    from kiro_crew.cron_script import Report, Skip

    try:
        irq.run(_ctx(), probe)
    except Report as delivered:
        return str(delivered)
    except Skip:
        return None
    raise AssertionError("irq.run raised nothing")


@pytest.mark.parametrize(
    "workers", [irq._MAX_LIST, irq._MAX_LIST + 1, irq._MAX_LIST + 4, 2 * irq._MAX_LIST + 4]
)
def test_every_worker_that_went_silent_together_is_named_in_some_wake(workers):
    """A spawn wave whose workers all end without a report (a model rate limit, a
    harness crash): their stalls are found on one scheduled tick."""
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    work_ledger.ensure_conductor(CONDUCTOR, goal="g")
    # Closed items take no room: a stall is only ever raised for an open one.
    for n in range(3):
        item = _create(f"closed {n}")
        work_ledger.apply_conductor_action(
            CONDUCTOR, "close", item_id=item, state="abandoned", verdict="fail"
        )
    wave = [_create(f"wave {n}") for n in range(workers)]
    for item in wave:
        work_ledger.apply_worker_report(CONDUCTOR, item, status="progress", summary="started")

    texts = [
        t for t in (_tick(WorkLedgerProbe(worker_closed=lambda _k: True)) for _ in range(5)) if t
    ]
    unnamed = _unnamed(texts, wave)
    assert not unnamed, f"{len(unnamed)} silent workers were never named in any wake"
    # One wake per full list: a tick within the cap still names everything at once.
    assert len(texts) == -(-workers // irq._MAX_LIST)


@pytest.mark.parametrize(
    "done_first,asks_last",
    [
        (irq._MAX_LIST, 1),
        (irq._MAX_LIST, 3),
        (irq._MAX_LIST + 2, 2),
        (2 * irq._MAX_LIST + 4, 4),
    ],
)
def test_every_item_that_reported_in_one_tick_is_named_in_some_wake(done_first, asks_last):
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    def probe():
        return WorkLedgerProbe(worker_running=lambda _key: True)

    work_ledger.ensure_conductor(CONDUCTOR, goal="g")
    settled = [_create(f"settled {n}") for n in range(6)]
    for item in settled:
        work_ledger.apply_worker_report(CONDUCTOR, item, status="progress", summary="moving")
    # An earlier tick saw the settled items' progress; nothing to wake on later.
    _tick(probe())
    done = [_create(f"done {n}") for n in range(done_first)]
    asks = [_create(f"ask {n}") for n in range(asks_last)]
    for item in done:
        work_ledger.apply_worker_report(CONDUCTOR, item, status="done", summary="finished")
    for n, item in enumerate(asks):
        work_ledger.apply_worker_report(
            CONDUCTOR, item, status="question" if n % 2 == 0 else "blocked", summary="RULING?"
        )

    texts = [t for t in (_tick(probe()) for _ in range(5)) if t]
    unnamed = _unnamed(texts, done + asks)
    assert not unnamed, f"{len(unnamed)} reporting items were never named in any wake"
    assert len(texts) == -(-(done_first + asks_last) // irq._MAX_LIST)
