"""A conductor patrol wake kept on disk (``channel_host.patrol_keep``).

With ``channel_servers.patrol_wake_outbox`` on, a claimed patrol's fire writes its wake to
the Event side's outbox and hands it over in process; the clock, holds and gate stay the
old engine's. These cases run a real :class:`AutoNudgeService` on a temporary data home
and a hand-over double that keeps the real one's contract (``patrol_wake.hand``: the
row's checks, the sent mark at the last gate, the chat's saved rows). A "kill" is an
exception no handler catches, with the service's debounced writes never landing; the
"restart" is a new service on the same data home, with the switch on (a keeper), off
(none), or an older build (none, and the outbox file unknown to it).
"""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from autonudge_helpers import _enable  # noqa: F401

from kiro_crew import conductor_patrol
from kiro_crew.autonudge import AutoNudgeService, NudgeLoop
from kiro_crew.autonudge_service import firing
from kiro_crew.channel_host import patrol_keep
from kiro_crew.channel_host import patrol_wake as pw
from kiro_crew.events.patrol_outbox import PatrolOutbox, store_path
from kiro_crew.monitoring.models import MONITOR_STATE_VERSION, MonitorState
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

BOARD = "chat-conductor"
BRIEFS = "[work-ledger wake] item=it_1 status=done"
OUT = pw.Outcome


class Killed(BaseException):
    """The process died here: no handler catches it."""


@pytest.fixture(autouse=True)
def _isolated(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))

    async def _never_held(_svc, _loop):
        return False

    _floor_monkeypatch.setattr(firing, "holds_for_critical_memory", _never_held)


def _patrol(**fields) -> NudgeLoop:
    loop = NudgeLoop(
        id="loop-patrol",
        slot_key=BOARD,
        message=conductor_patrol.PATROL_MESSAGE,
        idle_secs=conductor_patrol.PATROL_INTERVAL_SECS,
        monitor=MonitorState(
            kind=conductor_patrol.PATROL_WATCH,
            target=BOARD,
            objective="review_ready",
            created_ts=1_000.0,
            version=MONITOR_STATE_VERSION,
        ),
        gate=True,
        default_patrol=True,
    )
    loop.cycle_count = 2
    loop.last_fire_ts = time.time() - 600
    # Far off, so a start arms no tick on its own; each case drives its ticks.
    loop.next_due_ts = time.time() + 3600
    for name, value in fields.items():
        setattr(loop, name, value)
    return loop


class Chat:
    """The conductor chat, as the hand-over double sees it: the turns it started and
    which of them reached disk."""

    def __init__(self) -> None:
        self.turns: list[pw.PatrolWake] = []
        self.on_disk: set[tuple[str, int, float]] = set()
        self.busy = False
        #: Where the next hand-over dies: "after_mark", "after_row".
        self.kill_at = ""

    def hand(self, svc: AutoNudgeService):
        async def _hand(wake: pw.PatrolWake, mark) -> pw.Outcome:
            stop, _ = pw._check(svc, wake)
            if stop is not None:
                return stop
            if (wake.loop_id, wake.cycle, wake.fingerprint.last_fire_ts) in self.on_disk:
                return OUT.DUPLICATE
            if await mark.is_set(wake):
                return OUT.MARKED_UNSEEN
            if self.busy:
                return OUT.KEEP
            if not await mark.write(wake):
                return OUT.KEEP
            if self.kill_at == "after_mark":
                raise Killed
            self.turns.append(wake)
            self.on_disk.add((wake.loop_id, wake.cycle, wake.fingerprint.last_fire_ts))
            if self.kill_at == "after_row":
                raise Killed
            return OUT.DELIVERED

        return _hand


async def _service(home: Path, chat: Chat | None, *, loop: NudgeLoop | None = None):
    """A started service on *home*; a keeper when *chat* is given (the switch on)."""
    on_fire = AsyncMock(return_value=True)
    svc = AutoNudgeService(base_dir=home, on_fire=on_fire)
    if chat is not None:
        svc._patrol_keep = patrol_keep.PatrolKeep(
            svc, chat.hand(svc), PatrolOutbox(store_path(home))
        )
    await svc.start()
    if loop is not None:
        svc._loops[loop.id] = loop
        await svc._persist_locked()
    return svc, on_fire


def _gate_wakes(svc: AutoNudgeService, monkeypatch, briefs: str = BRIEFS) -> list[str]:
    """Today's gate on a WAKE, as far as the fire sees it: the marker made durable, the
    briefs staged, not quiet."""
    calls: list[str] = []

    async def _gate(loop: NudgeLoop) -> bool:
        calls.append(loop.id)
        assert loop.monitor is not None
        loop.monitor.poll_in_flight = True
        async with svc._lock:
            await svc._write_monitor_snapshot_locked()
        svc._pending_monitor_wake[loop.id] = briefs
        return False

    monkeypatch.setattr(svc, "_monitor_tick_is_quiet", _gate)
    return calls


def _killed(svc: AutoNudgeService, monkeypatch) -> None:
    """From here the process is dead: a debounced write never lands."""
    monkeypatch.setattr(svc, "_persist_soon", lambda *a, **k: None)


async def _tick(svc: AutoNudgeService, loop_id: str = "loop-patrol") -> None:
    loop = svc._loops[loop_id]
    svc._cancel_timer(loop_id, drop_claims=False)
    await svc._run_timer_callback(loop)


def _disk(home: Path) -> dict:
    import json

    rows = json.loads((home / "autonudge.json").read_text())
    rows = rows["loops"] if isinstance(rows, dict) else rows
    return next(row for row in rows if row["id"] == "loop-patrol")


async def _disk_read(home: Path) -> dict:
    """The stored row, read through a poll only until the read succeeds: the tick's
    record write can still be replacing the file when the tick returns, which Windows
    refuses a read for a moment. The caller asserts on that first readable row."""
    return await async_wait_until(lambda: _disk(home), timeout=FALLBACK_TIMEOUT_SECS, off_loop=True)


async def _stop(*services: AutoNudgeService) -> None:
    for svc in services:
        svc.stop()


# -- The switch off, and what the switch leaves alone ------------------------------------


def test_off_the_service_has_no_keeper_and_opens_no_outbox(tmp_path, monkeypatch) -> None:
    from kiro_crew.dashboard import dev_switches_at_start

    monkeypatch.setattr(dev_switches_at_start, "started_on", lambda path: False)
    svc = AutoNudgeService(base_dir=tmp_path, on_fire=AsyncMock(return_value=True))
    assert patrol_keep.attach(svc, object()) is None
    assert svc._patrol_keep is None
    assert not store_path(tmp_path).exists()


def test_on_in_an_lts_build_the_service_has_no_keeper(tmp_path, monkeypatch) -> None:
    from kiro_crew import edition
    from kiro_crew.dashboard import dev_switches_at_start

    monkeypatch.setattr(
        dev_switches_at_start, "started_on", lambda path: path == patrol_keep.SWITCH
    )
    monkeypatch.setattr(edition, "is_lts", lambda: True)
    svc = AutoNudgeService(base_dir=tmp_path)
    assert patrol_keep.attach(svc, object()) is None


def test_on_the_service_gets_a_keeper_on_its_data_home(tmp_path, monkeypatch) -> None:
    from kiro_crew import edition
    from kiro_crew.dashboard import dev_switches_at_start

    monkeypatch.setattr(
        dev_switches_at_start, "started_on", lambda path: path == patrol_keep.SWITCH
    )
    monkeypatch.setattr(edition, "is_lts", lambda: False)
    svc = AutoNudgeService(base_dir=tmp_path)
    keep = patrol_keep.attach(svc, object())
    assert keep is not None and svc._patrol_keep is keep
    assert keep._outbox.path == store_path(tmp_path)
    assert not keep._outbox.path.exists()


@pytest.mark.asyncio
async def test_off_a_patrol_wake_fires_as_today_and_no_outbox_file_appears(
    tmp_path, monkeypatch
) -> None:
    svc, on_fire = await _service(tmp_path, None, loop=_patrol())
    _gate_wakes(svc, monkeypatch)
    await _tick(svc)
    assert on_fire.await_count == 1
    assert svc._loops["loop-patrol"].cycle_count == 3
    assert not store_path(tmp_path).exists()
    await _stop(svc)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "row",
    [
        {"slot_key": "slack:T1:C1"},
        {"slot_key": "discord:G1:C1"},
        {"message": "patrol, and also delete the repo"},
        {"default_patrol": False},
    ],
    ids=["slack", "discord", "edited_payload", "plain_nudge"],
)
async def test_on_other_loops_stay_on_todays_path(tmp_path, monkeypatch, row) -> None:
    chat = Chat()
    loop = _patrol(**row)
    if "slot_key" in row:
        assert loop.monitor is not None
        loop.monitor.target = row["slot_key"]
    svc, on_fire = await _service(tmp_path, chat, loop=loop)
    assert not svc._patrol_keep.claims(loop)
    _gate_wakes(svc, monkeypatch)
    await _tick(svc)
    assert on_fire.await_count == 1
    assert chat.turns == []
    assert not store_path(tmp_path).exists()
    await _stop(svc)


# -- The switch on: one wake, one turn -----------------------------------------------------


@pytest.mark.asyncio
async def test_on_a_wake_is_kept_handed_over_and_written_back(tmp_path, monkeypatch) -> None:
    chat = Chat()
    svc, on_fire = await _service(tmp_path, chat, loop=_patrol())
    _gate_wakes(svc, monkeypatch)
    await _tick(svc)
    assert on_fire.await_count == 0
    assert [w.briefs for w in chat.turns] == [BRIEFS]
    loop = svc._loops["loop-patrol"]
    assert loop.cycle_count == 3
    assert loop.monitor is not None and loop.monitor.poll_in_flight is False
    row = await _disk_read(tmp_path)
    assert row["cycle_count"] == 3 and row["monitor"]["poll_in_flight"] is False
    assert "inflight_cycle" not in row
    assert PatrolOutbox(store_path(tmp_path)).get("loop-patrol") is None
    await _stop(svc)


@pytest.mark.asyncio
async def test_on_nothing_of_the_fingerprint_moves_before_the_turn_starts(
    tmp_path, monkeypatch
) -> None:
    """Memory and disk keep the charge's cycle_count, last_fire_ts and gate_fallbacks
    until the hand-over returns; no cycle claim reaches disk."""
    chat = Chat()
    loop = _patrol()
    charged = pw.Fingerprint.of(loop)
    svc, _ = await _service(tmp_path, chat, loop=loop)
    _gate_wakes(svc, monkeypatch)
    seen: list[tuple] = []
    inner = svc._patrol_keep._hand

    async def _watching(wake, mark):
        row = _disk(tmp_path)
        seen.append(
            (
                pw.Fingerprint.of(svc._loops["loop-patrol"]),
                (row["cycle_count"], row["last_fire_ts"], row["monitor"]["gate_fallbacks"]),
                "inflight_cycle" in row,
            )
        )
        return await inner(wake, mark)

    svc._patrol_keep._hand = _watching
    await _tick(svc)
    assert seen == [
        (charged, (charged.cycle_count, charged.last_fire_ts, charged.gate_fallbacks), False)
    ]
    await _stop(svc)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["keep", "pending"])
async def test_on_a_wake_kept_back_is_sent_again_as_the_same_entry(
    tmp_path, monkeypatch, outcome
) -> None:
    """A busy chat (KEEP) or a turn the model has not taken (PENDING) keeps one entry;
    the retry sends that entry, before the gate, and gives one turn."""
    chat = Chat()
    svc, _ = await _service(tmp_path, chat, loop=_patrol())
    gate = _gate_wakes(svc, monkeypatch)
    answers = [OUT.KEEP if outcome == "keep" else OUT.PENDING]
    inner = svc._patrol_keep._hand
    handed: list[pw.PatrolWake] = []

    async def _first_kept(wake, mark):
        handed.append(wake)
        if answers:
            return answers.pop()
        return await inner(wake, mark)

    svc._patrol_keep._hand = _first_kept
    await _tick(svc)
    box = PatrolOutbox(store_path(tmp_path))
    kept = box.get("loop-patrol")
    assert kept is not None and chat.turns == []
    assert (await _disk_read(tmp_path))["monitor"]["poll_in_flight"] is True
    await _tick(svc)
    assert gate == ["loop-patrol"]
    assert handed[0] == handed[1] == kept
    assert len(chat.turns) == 1
    assert box.get("loop-patrol") is None
    await _stop(svc)


@pytest.mark.asyncio
async def test_on_a_stale_wake_is_dropped_and_the_marker_gives_the_fallback(
    tmp_path, monkeypatch
) -> None:
    chat = Chat()
    svc, _ = await _service(tmp_path, chat, loop=_patrol())
    _gate_wakes(svc, monkeypatch)
    svc._patrol_keep._hand = AsyncMock(return_value=OUT.STALE)
    await _tick(svc)
    assert PatrolOutbox(store_path(tmp_path)).get("loop-patrol") is None
    assert (await _disk_read(tmp_path))["monitor"]["poll_in_flight"] is True
    assert svc._patrol_keep._owed == {}
    await _stop(svc)


@pytest.mark.asyncio
async def test_on_an_outbox_that_cannot_be_written_fires_as_today(tmp_path, monkeypatch) -> None:
    chat = Chat()
    svc, on_fire = await _service(tmp_path, chat, loop=_patrol())
    _gate_wakes(svc, monkeypatch)

    def _broken(_wake):
        raise OSError("disk full")

    monkeypatch.setattr(svc._patrol_keep._outbox, "put", _broken)
    await _tick(svc)
    assert on_fire.await_count == 1 and chat.turns == []
    await _stop(svc)


@pytest.mark.asyncio
async def test_on_a_person_message_keeps_the_kept_wake(tmp_path, monkeypatch) -> None:
    """A person's message cancels the cycle and drops the staged briefs; the kept wake
    still goes with them, and its marker is cleared in the write-back."""
    chat = Chat()
    chat.busy = True
    svc, _ = await _service(tmp_path, chat, loop=_patrol())
    _gate_wakes(svc, monkeypatch)
    await _tick(svc)
    svc._cancel_timer("loop-patrol")
    assert "loop-patrol" not in svc._pending_monitor_wake
    chat.busy = False
    await _tick(svc)
    assert [w.briefs for w in chat.turns] == [BRIEFS]
    assert (await _disk_read(tmp_path))["monitor"]["poll_in_flight"] is False
    await _stop(svc)


# -- Kills, on both sides of every write ---------------------------------------------------

#: Each write of a claimed fire, in order, and the kill just before or after it.
#: ``turns`` is what a switch-on restart gives in total; ``off`` what switch-off gives.
KILLS = {
    # Before the outbox write: the marker the gate made durable is all there is.
    "before_outbox": {"turns": 1, "off": 1, "briefs": ""},
    # After the outbox write, before the hand-over.
    "after_outbox": {"turns": 1, "off": 1, "briefs": BRIEFS},
    # After the sent mark, before the chat row: sent once, never again; settled, and one
    # plain patrol turn follows at once, in which the conductor reads the board.
    "after_mark": {"turns": 1, "off": 1, "briefs": ""},
    # After the chat row, before the loop row's write-back: the turn ran.
    "after_row": {"turns": 1, "off": 2, "briefs": BRIEFS},
    # After the write-back, before the outbox row is dropped.
    "after_write_back": {"turns": 1, "off": 1, "briefs": BRIEFS},
}


async def _kill_in_fire(home: Path, monkeypatch, where: str) -> Chat:
    chat = Chat()
    svc, _ = await _service(home, chat, loop=_patrol())
    _gate_wakes(svc, monkeypatch)
    _killed(svc, monkeypatch)
    box = svc._patrol_keep._outbox
    if where == "before_outbox":

        def _die(_wake):
            raise Killed

        monkeypatch.setattr(box, "put", _die)
    elif where == "after_outbox":
        svc._patrol_keep._hand = AsyncMock(side_effect=Killed)
    elif where in ("after_mark", "after_row"):
        chat.kill_at = where
    elif where == "after_write_back":

        def _die_settle(_loop_id):
            raise Killed

        monkeypatch.setattr(box, "settle", _die_settle)
    with pytest.raises(Killed):
        await _tick(svc)
    svc.stop()
    return chat


def _quiet_probe(svc: AutoNudgeService, monkeypatch) -> list[str]:
    """Today's gate, with a board that has nothing new: only an owed marker fires."""
    from kiro_crew import irq
    from kiro_crew.autonudge_service import gate as gate_mod

    calls: list[str] = []
    real = svc._monitor_tick_is_quiet

    async def _counted(loop: NudgeLoop) -> bool:
        calls.append(loop.id)
        return await real(loop)

    monkeypatch.setattr(gate_mod.irq, "poll", lambda *a, **k: irq.Verdict(irq.Outcome.QUIET))
    monkeypatch.setattr(svc, "_monitor_tick_is_quiet", _counted)
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("where", list(KILLS))
async def test_a_kill_then_a_start_with_the_switch_on(tmp_path, monkeypatch, where) -> None:
    chat = await _kill_in_fire(tmp_path, monkeypatch, where)
    before = len(chat.turns)
    fresh = Chat()
    fresh.on_disk = set(chat.on_disk)
    svc, on_fire = await _service(tmp_path, fresh)
    assert svc._loops["loop-patrol"].active
    gate = _quiet_probe(svc, monkeypatch)
    await _tick(svc)
    expected = KILLS[where]
    # A wake the kill left with its marker is sent again, before the gate.
    sent_again = where in ("after_outbox", "after_mark", "after_row")
    loop = svc._loops["loop-patrol"]
    if where == "after_mark":
        # Charged, never sent again; the recovery turn is owed at once, through the gate.
        assert loop.cycle_count == 3 and fresh.turns == []
        await async_wait_until(lambda: len(fresh.turns) == 1, timeout=FALLBACK_TIMEOUT_SECS)
        await async_wait_until(lambda: loop.cycle_count == 4, timeout=FALLBACK_TIMEOUT_SECS)
        assert gate == ["loop-patrol"]
    else:
        assert (gate == []) is sent_again
        assert loop.cycle_count == 3
    assert before + len(fresh.turns) + on_fire.await_count == expected["turns"]
    assert [w.briefs for w in fresh.turns][-1:] in ([], [expected["briefs"]])
    assert loop.active
    assert loop.monitor is not None and loop.monitor.poll_in_flight is False
    await _stop(svc)


@pytest.mark.asyncio
@pytest.mark.parametrize("where", list(KILLS))
async def test_a_kill_then_a_start_with_the_switch_off(tmp_path, monkeypatch, where) -> None:
    """With the switch off there is no keeper and the outbox file is not opened, the same
    as an older build (which has neither): the marker gives today's one fallback turn.
    After a turn that ran and whose write-back did not land, that is one turn more, as a
    kill between a turn and its settlement gives today."""
    chat = await _kill_in_fire(tmp_path, monkeypatch, where)
    outbox = store_path(tmp_path)
    before = outbox.read_bytes() if outbox.exists() else None
    svc, on_fire = await _service(tmp_path, None)
    assert svc._loops["loop-patrol"].active
    _quiet_probe(svc, monkeypatch)
    await _tick(svc)
    assert len(chat.turns) + on_fire.await_count == KILLS[where]["off"]
    assert (outbox.read_bytes() if outbox.exists() else None) == before
    await _stop(svc)


# -- A switch off, then on, with a wake waiting ------------------------------------------


@pytest.mark.asyncio
async def test_a_kept_wake_then_switch_off_then_on_gives_one_turn(tmp_path, monkeypatch) -> None:
    """Kept back (busy), killed; a start with the switch off answers the marker with one
    fallback turn; a start with it on again finds the row moved and drops the wake."""
    chat = Chat()
    chat.busy = True
    svc, _ = await _service(tmp_path, chat, loop=_patrol())
    _gate_wakes(svc, monkeypatch)
    _killed(svc, monkeypatch)
    await _tick(svc)
    svc.stop()
    assert PatrolOutbox(store_path(tmp_path)).get("loop-patrol") is not None
    off, on_fire = await _service(tmp_path, None)
    _quiet_probe(off, monkeypatch)
    await _tick(off)
    assert on_fire.await_count == 1
    off.stop()
    again = Chat()
    on, on_fire_again = await _service(tmp_path, again)
    gate = _quiet_probe(on, monkeypatch)
    await _tick(on)
    # The kept wake was dropped (the row moved); this tick read a quiet board.
    assert gate == ["loop-patrol"]
    assert again.turns == [] and on_fire_again.await_count == 0
    assert PatrolOutbox(store_path(tmp_path)).get("loop-patrol") is None
    await _stop(on)


@pytest.mark.asyncio
async def test_a_kept_wake_then_a_start_with_the_switch_on_sends_it_with_its_briefs(
    tmp_path, monkeypatch
) -> None:
    chat = Chat()
    chat.busy = True
    svc, _ = await _service(tmp_path, chat, loop=_patrol())
    _gate_wakes(svc, monkeypatch)
    _killed(svc, monkeypatch)
    await _tick(svc)
    svc.stop()
    again = Chat()
    on, _ = await _service(tmp_path, again)
    gate = _gate_wakes(on, monkeypatch)
    await _tick(on)
    assert gate == []
    assert [w.briefs for w in again.turns] == [BRIEFS]
    assert (await _disk_read(tmp_path))["cycle_count"] == 3
    await _stop(on)


# -- The outbox is read before the first tick, whatever armed it -------------------------


async def _kept_then_restarted(home: Path, monkeypatch, *, overdue: bool) -> tuple:
    chat = Chat()
    chat.busy = True
    svc, _ = await _service(home, chat, loop=_patrol())
    _gate_wakes(svc, monkeypatch)
    _killed(svc, monkeypatch)
    await _tick(svc)
    if overdue:
        svc._loops["loop-patrol"].next_due_ts = time.time() - 60
        async with svc._lock:
            await svc._write_monitor_snapshot_locked()
    svc.stop()
    again = Chat()
    on_fire = AsyncMock(return_value=True)
    on = AutoNudgeService(base_dir=home, on_fire=on_fire)
    on._patrol_keep = patrol_keep.PatrolKeep(on, again.hand(on), PatrolOutbox(store_path(home)))
    gate = _gate_wakes(on, monkeypatch)
    return on, again, gate, on_fire


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["boot_overdue", "timer", "push", "run_now"])
async def test_the_kept_wake_is_read_before_the_first_tick_on_every_entry(
    tmp_path, monkeypatch, entry
) -> None:
    monkeypatch.setattr("kiro_crew.autonudge._OVERDUE_REARM_SECS", 0.0, raising=False)
    on, again, gate, on_fire = await _kept_then_restarted(
        tmp_path, monkeypatch, overdue=entry == "boot_overdue"
    )
    await on.start()
    loop = on._loops["loop-patrol"]
    if entry == "timer":
        on._arm_timer(loop, delay=0.0)
    elif entry == "push":
        _, _, status = await on.fire_now(loop.id, defer_if_firing=True)
        assert status == 200
    elif entry == "run_now":
        _, _, status = await on.fire_now(loop.id)
        assert status == 200
    await async_wait_until(lambda: len(again.turns) == 1, timeout=FALLBACK_TIMEOUT_SECS)
    assert gate == []
    assert again.turns[0].briefs == BRIEFS
    assert on_fire.await_count == 0
    await _stop(on)


# -- The sent mark keeps a known refusal -------------------------------------------------


@pytest.mark.asyncio
async def test_a_mark_whose_clear_failed_is_not_read_as_a_send(tmp_path, monkeypatch) -> None:
    """This process saw the turn refused: a clear that did not land still reads unsent,
    and is cleared again at that read."""
    box = PatrolOutbox(store_path(tmp_path))
    wake = box.put(pw.PatrolWake(BOARD, "loop-patrol", BRIEFS, 1.0, pw.Fingerprint(2, 1_000.0, 0)))
    mark = patrol_keep._OutboxMark(box)
    assert await mark.write(wake) is True
    real_unmark = box.unmark
    failures = [OSError("database is locked")]

    def _unmark(w):
        if failures:
            raise failures.pop()
        real_unmark(w)

    monkeypatch.setattr(box, "unmark", _unmark)
    await mark.clear(wake)
    assert box.marked(wake) is True
    assert await mark.is_set(wake) is False
    assert box.marked(wake) is False
    assert await mark.write(wake) is True
    assert await mark.is_set(wake) is True


@pytest.mark.asyncio
async def test_on_a_full_outbox_a_new_patrol_fires_as_today(tmp_path, monkeypatch) -> None:
    from kiro_crew.events import patrol_outbox as po

    monkeypatch.setattr(po, "MAX_ROWS", 1)
    chat = Chat()
    svc, on_fire = await _service(tmp_path, chat, loop=_patrol())
    svc._patrol_keep._outbox.put(
        pw.PatrolWake("chat-other", "loop-other", "", 1.0, pw.Fingerprint(0, 0.0, 0))
    )
    _gate_wakes(svc, monkeypatch)
    await _tick(svc)
    assert on_fire.await_count == 1 and chat.turns == []
    assert svc._patrol_keep._outbox.get("loop-other") is not None
    await _stop(svc)
