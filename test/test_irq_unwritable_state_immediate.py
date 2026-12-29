"""With an unwritable watch state, an IMMEDIATE must not hide the watch's other signals.

When the state cannot be saved the watch stays active and delivers what it
holds, with a warning (``agent-interrupt-controller.md``, "State identity and
recovery"). An IMMEDIATE whose dedupe mark is not saved is fresh again on the
next tick, so a tick that delivered it alone would deliver it alone on every
tick while it lasts, and nothing behind it would ever be read. These tests count
what the real kernel delivers over a run of ticks.
"""

from __future__ import annotations

import types

import pytest

from kiro_crew import irq
from kiro_crew.cron_script import Done, Report, Skip
from kiro_crew.irq import Observation, Outcome, Probe, ResetsOn, Severity, Tick
from kiro_crew.testing.clock import ManualClock

_INTERVAL = 300.0

_ROLLBACK = Observation("rollback", Severity.IMMEDIATE, "prod rolled back.")
_LOCKED = Observation("db-locked", Severity.IMMEDIATE, "prod database is locked.")
_STAGE = Observation("stage:migrate", Severity.WAKE, "prod: stage migrate failed.")


@pytest.fixture
def clock(monkeypatch) -> ManualClock:
    """The clock the kernel reads, moved only by the test."""
    manual = ManualClock()
    manual.install(monkeypatch, irq)
    return manual


def _make_unwritable(monkeypatch) -> None:
    """Fail every state write, the seam the kernel's own unwritable-state tests use."""
    monkeypatch.setattr(irq, "save_state", lambda *a, **k: False)


@pytest.fixture
def unwritable(monkeypatch) -> None:
    _make_unwritable(monkeypatch)


class _DeployProbe(Probe):
    def __init__(self, observations: list[Observation]) -> None:
        self._observations = observations

    def identity(self, ctx: object) -> tuple[str, str]:
        return ("deploy", "prod")

    def observe(self, ctx: object) -> Tick:
        return Tick(epoch="deploy-4711", observations=list(self._observations))


def _delivered(
    probe: Probe, clock: ManualClock, ticks: int, coalesce_secs: float = irq.DEFAULT_COALESCE_SECS
) -> list[str]:
    """Run *ticks* cron ticks one interval apart and return each delivered wake."""
    ctx = types.SimpleNamespace(job=types.SimpleNamespace(id="job-1"), message="{}")
    bodies = []
    for _ in range(ticks):
        try:
            irq.run(ctx, probe, coalesce_secs=coalesce_secs)
        except Report as exc:
            bodies.append(str(exc))
        except (Skip, Done):
            pass
        clock.advance(_INTERVAL)
    return bodies


def test_a_second_immediate_is_delivered_while_the_first_cannot_be_masked(clock, unwritable):
    bodies = _delivered(_DeployProbe([_ROLLBACK, _LOCKED]), clock, ticks=6)
    told = sum(_LOCKED.brief in b for b in bodies)
    assert (
        told == len(bodies) == 6
    ), f"{len(bodies)} wakes in 6 ticks, {told} of them told {_LOCKED.brief!r}"
    assert all(_ROLLBACK.brief in b and "unwritable" in b for b in bodies)


@pytest.mark.parametrize(
    "coalesce_secs", [irq.DEFAULT_COALESCE_SECS, 0.0], ids=["window", "no-window"]
)
def test_a_wake_is_delivered_while_an_immediate_cannot_be_masked(clock, unwritable, coalesce_secs):
    probe = _DeployProbe([_ROLLBACK, _STAGE])
    # Twelve ticks span 55 minutes, past the window's 30-minute hard cap.
    bodies = _delivered(probe, clock, ticks=12, coalesce_secs=coalesce_secs)
    told = sum(_STAGE.brief in b for b in bodies)
    assert (
        told == len(bodies) == 12
    ), f"{len(bodies)} wakes in 12 ticks, {told} of them told {_STAGE.brief!r}"
    assert all(_ROLLBACK.brief in b and "unwritable" in b for b in bodies)


def test_an_open_window_entry_rides_with_an_immediate_that_cannot_be_masked(clock, monkeypatch):
    comment = Observation(
        "comment:1", Severity.WAKE, "a reviewer asked for a change.", ResetsOn.NEVER
    )
    # Saved while the state is writable: the comment's window is open on disk.
    assert _delivered(_DeployProbe([comment]), clock, ticks=1) == []
    _make_unwritable(monkeypatch)
    # The probe stops reporting the comment (past its horizon) as a rollback starts.
    bodies = _delivered(_DeployProbe([_ROLLBACK]), clock, ticks=1)
    assert len(bodies) == 1
    assert comment.brief in bodies[0] and _ROLLBACK.brief in bodies[0]


def test_poll_names_every_signal_while_the_state_is_unwritable(clock, unwritable):
    probe = _DeployProbe([_ROLLBACK, _LOCKED, _STAGE])
    bodies = []
    for _ in range(6):
        verdict = irq.poll("loop-1", "{}", probe)
        if verdict.outcome is Outcome.WAKE:
            bodies.append(verdict.body)
        clock.advance(_INTERVAL)
    assert len(bodies) == 6
    missing = [
        o.brief for o in (_ROLLBACK, _LOCKED, _STAGE) if not all(o.brief in b for b in bodies)
    ]
    assert not missing, f"{len(bodies)} WAKE verdicts in 6 polls did not all name {missing}"


def test_an_immediate_alone_is_still_delivered_alone_with_the_warning(clock, unwritable):
    bodies = _delivered(_DeployProbe([_ROLLBACK]), clock, ticks=3)
    assert [b.split("\n\n")[0] for b in bodies] == [_ROLLBACK.brief] * 3
    assert all("unwritable" in b for b in bodies)


def test_a_writable_state_still_delivers_one_immediate_per_wake(clock):
    bodies = _delivered(_DeployProbe([_ROLLBACK, _LOCKED, _STAGE]), clock, ticks=6)
    assert bodies == [_ROLLBACK.brief, _LOCKED.brief, _STAGE.brief]
