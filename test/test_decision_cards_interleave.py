"""Memory and the file agree after any interleaving of card changes and failed writes.

Every await of a store write (reading the key, writing the file) parks on an event
the test releases, so a run is one exact order of those steps. The runs cover every
order for pairs and triples of operations, with each write failed in turn and two failed
in a row. After
each run settles, for every card whose latest change memory says is in the file, memory
matches what the file parses to; a call that answered success has its change in the
file, and a call that answered ``checkpoint_failed`` has not.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from test_decision_cards import KEY, _fields

from kiro_crew.dashboard import decision_cards
from kiro_crew.testing.clock import ManualClock

SLOT = "member-ada"
OPEN_A = "a" * 32
OPEN_B = "b" * 32
#: Both in the file before a run starts: one open, one being answered.
SHOWN = "c" * 32
SENT = "d" * 32
#: Which writes of a run fail.
_FAILS = (
    frozenset(),
    *(frozenset({n}) for n in range(4)),
    *(frozenset({n, n + 1}) for n in range(3)),
)
#: Turns of the loop that let every runnable task reach its next park.
_SETTLE_TURNS = 40


class _Gates:
    """Parks each ``asyncio.to_thread`` call of the store until the test releases it."""

    def __init__(self) -> None:
        self.parked: list[tuple[asyncio.Event, Callable[..., Any] | None, tuple[Any, ...]]] = []
        self.through = False

    async def to_thread(self, func: Callable[..., Any], *args: Any) -> Any:
        if self.through:
            return func(*args)
        await self.park(func, args)
        return func(*args)

    async def park(self, func: Callable[..., Any] | None = None, args: tuple = ()) -> None:
        event = asyncio.Event()
        self.parked.append((event, func, args))
        await event.wait()

    async def started(self, op: Callable[..., Awaitable[Any]], store: Any) -> Any:
        """*op*, begun only when the test releases its start, so an operation can begin
        while another one waits inside a write."""
        await self.park()
        return await op(store)


class _Writes:
    """The store's file write, failing the writes numbered in *fail* (from 0)."""

    def __init__(self, real: Callable[[Path, str], None], fail: frozenset[int]) -> None:
        self.real, self.fail, self.count = real, fail, 0

    def __call__(self, path: Path, payload: str) -> None:
        number, self.count = self.count, self.count + 1
        if number in self.fail:
            raise OSError("disk full")
        self.real(path, payload)


def _open_op(card_id: str) -> Callable[[decision_cards.DecisionCardStore], Awaitable[Any]]:
    async def run(store: decision_cards.DecisionCardStore) -> Any:
        rec, _ = await store.open_saved(
            slot_key=SLOT,
            owner_kind=decision_cards.OWNER_BOT,
            owner_name="ada",
            session_key=f"dashboard:{SLOT}",
            fields=_fields(),
            card_id=card_id,
        )
        return rec["card_id"]

    run.__name__ = f"open {card_id[0]}"
    return run


async def _answer(store: decision_cards.DecisionCardStore) -> Any:
    # Saved ``sending`` only while the card is still open (checked under the lock).
    return "sent" if await store.reserve_saved(SHOWN) else "busy"


async def _withdraw(store: decision_cards.DecisionCardStore) -> Any:
    return await store.withdraw_saved(SHOWN, SLOT) is not None


async def _settle(store: decision_cards.DecisionCardStore) -> Any:
    # The answer row is on disk: the publish writes without ``strict``.
    store.finish(SENT)
    return await store.flush()


async def _release(store: decision_cards.DecisionCardStore) -> Any:
    # Chat admission refused the answer before its row: open again, written by a publish.
    store.release(SENT)
    return await store.flush()


async def _expire(store: decision_cards.DecisionCardStore) -> Any:
    # The seeded cards reach their expiry; the publish drops them and writes.
    _CLOCKS[id(store)].advance(decision_cards.CARD_TTL_SECS + 1)
    store._sweep()
    return await store.flush()


COMBOS = {
    "open+open": (_open_op(OPEN_A), _open_op(OPEN_B)),
    "open+answer": (_open_op(OPEN_A), _answer),
    "open+withdraw": (_open_op(OPEN_A), _withdraw),
    "answer+settle": (_answer, _settle),
    "answer+withdraw": (_answer, _withdraw),
    "open+answer+settle": (_open_op(OPEN_A), _answer, _settle),
    "open+open+withdraw": (_open_op(OPEN_A), _open_op(OPEN_B), _withdraw),
    "open+answer+withdraw": (_open_op(OPEN_A), _answer, _withdraw),
    "answer+release": (_answer, _release),
    "withdraw+release": (_withdraw, _release),
    "answer+expire": (_answer, _expire),
    "withdraw+expire": (_withdraw, _expire),
    "answer+release+withdraw": (_answer, _release, _withdraw),
    "answer+settle+expire": (_answer, _settle, _expire),
}

#: Each run's clock, by store, so the expiry step can move it.
_CLOCKS: dict[int, ManualClock] = {}


def _file_status(path: Path) -> dict[str, str]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {card["card_id"]: card["status"] for card in raw["cards"]}


async def _seeded(path: Path) -> decision_cards.DecisionCardStore:
    clock = ManualClock()
    store = decision_cards.DecisionCardStore(path, clock=clock.time, key=lambda: KEY)
    _CLOCKS[id(store)] = clock
    await store.warm()
    for card_id in (SHOWN, SENT):
        store.open_card(
            slot_key=SLOT,
            owner_kind=decision_cards.OWNER_BOT,
            owner_name="ada",
            session_key=f"dashboard:{SLOT}",
            fields=_fields(),
            card_id=card_id,
        )
    store.reserve(SENT)
    assert await store.flush(strict=True) is True
    return store


async def _settle_loop() -> None:
    for _ in range(_SETTLE_TURNS):
        await asyncio.sleep(0)


def _check(
    path: Path,
    store: decision_cards.DecisionCardStore,
    ops: tuple[Callable[..., Awaitable[Any]], ...],
    outcomes: list[Any],
    label: str,
) -> None:
    on_disk = _file_status(path)
    memory = {cid: rec["status"] for cid, rec in store._cards.items()}
    for cid in set(on_disk) | set(memory):
        if store.in_file(store._changed.get(cid, 0)):
            assert memory.get(cid) == on_disk.get(cid), (label, cid, memory, on_disk)
    assert not store._pending, label
    # A card is ``sending`` only when an answer was told it is on its way.
    answered = any(op.__name__ == "_answer" and out == "sent" for op, out in zip(ops, outcomes))
    for where in (memory, on_disk):
        assert where.get(SHOWN) != decision_cards.STATUS_SENDING or answered, (label, where)
    for op, outcome in zip(ops, outcomes):
        failed = isinstance(outcome, decision_cards.CardError)
        name = op.__name__
        if name.startswith("open"):
            cid = OPEN_A if name == "open a" else OPEN_B
            # Never a 503 for a card in the file, never a 200 for one that is not.
            assert (cid in on_disk) is not failed, (label, name, on_disk)
            assert (cid in memory) is not failed, (label, name, memory)
        elif name == "_answer" and outcome != "busy":
            sending = on_disk.get(SHOWN) == decision_cards.STATUS_SENDING
            # A Bot may take a card back while it is being answered.
            withdrawn = any(
                op2.__name__ == "_withdraw" and out2 is True for op2, out2 in zip(ops, outcomes)
            ) or any(op2.__name__ == "_expire" for op2 in ops)
            if failed:
                assert not sending, (label, name, on_disk)
            else:
                assert sending or withdrawn, (label, name, on_disk)
        elif name == "_withdraw":
            expired = any(op2.__name__ == "_expire" for op2 in ops)
            if failed and not expired:
                assert SHOWN in on_disk and SHOWN in memory, (label, on_disk, memory)
            elif not failed and outcome:
                assert SHOWN not in on_disk, (label, on_disk)


@pytest.mark.asyncio
@pytest.mark.parametrize("combo", sorted(COMBOS))
async def test_memory_and_the_file_agree_after_every_order_and_failed_write(
    combo, tmp_path, monkeypatch
):
    ops = COMBOS[combo]
    gates = _Gates()
    monkeypatch.setattr(decision_cards.asyncio, "to_thread", gates.to_thread)
    real_write = decision_cards._write_locked
    runs = 0
    # No write failed, each one failed in turn, and two in a row.
    for fail in _FAILS:
        pending: list[list[int]] = [[]]
        while pending:
            choices = pending.pop()
            path = tmp_path / f"run{runs}" / "decision_cards.json"
            path.parent.mkdir()
            gates.parked.clear()
            store, outcomes, widths = await _run_with_fail(
                path, ops, gates, choices, fail, real_write, monkeypatch
            )
            runs += 1
            _check(path, store, ops, outcomes, f"{combo} fail={fail} order={choices}")
            # Every other choice at each release past the prefix this run was given.
            for step in range(len(choices), len(widths)):
                for alt in range(1, widths[step]):
                    pending.append(choices + [0] * (step - len(choices)) + [alt])
    assert runs > 1


async def _run_with_fail(path, ops, gates, choices, fail, real_write, monkeypatch):
    """One run releasing parked steps in the order *choices* names (0 past its end).

    Returns the store, each operation's outcome and how many steps were parked at each
    release, which names the orders still to run. The seed writes with the real writer;
    the run's writes are counted from 0.
    """
    gates.through = True
    monkeypatch.setattr(decision_cards, "_write_locked", real_write)
    store = await _seeded(path)
    monkeypatch.setattr(decision_cards, "_write_locked", _Writes(real_write, fail))
    gates.through = False
    tasks = [asyncio.ensure_future(gates.started(op, store)) for op in ops]
    widths: list[int] = []
    step = 0
    await _settle_loop()
    while gates.parked:
        widths.append(len(gates.parked))
        pick = choices[step] if step < len(choices) else 0
        event, _func, _args = gates.parked.pop(pick)
        event.set()
        step += 1
        await _settle_loop()
    assert all(task.done() for task in tasks), "a task is stuck with nothing parked"
    outcomes: list[Any] = []
    for task in tasks:
        exc = task.exception()
        if exc is None:
            outcomes.append(task.result())
        else:
            assert isinstance(exc, decision_cards.CardError), exc
            assert exc.code == "checkpoint_failed", exc.code
            outcomes.append(exc)
    gates.through = True
    return store, outcomes, widths
