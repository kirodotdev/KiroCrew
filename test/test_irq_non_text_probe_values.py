"""A watch keeps its memory when its probe's epoch or brief is not text.

``Tick.epoch`` and ``Observation.brief`` are annotated ``str``, but nothing
enforces it, and the app-kit guide's deploy watch passes ``status.id`` through
as the epoch: a deploy, build or run id is often a number. The kernel writes
both to the watch's state file, and ``load_state`` reads back only text, so a
value stored as given is gone on the next tick. These tests count wakes over a
run of ticks on the real kernel and its real state file.
"""

from __future__ import annotations

import types

import pytest

from kiro_crew import irq
from kiro_crew.cron_script import Done, Report, Skip
from kiro_crew.irq import Observation, Outcome, Probe, Severity, Tick
from kiro_crew.testing.clock import ManualClock

#: A script cron's interval in the app-kit guide's example (``every_secs=300``).
_INTERVAL = 300.0


@pytest.fixture
def clock(monkeypatch) -> ManualClock:
    """The clock the kernel reads, moved only by the test."""
    manual = ManualClock()
    manual.install(monkeypatch, irq)
    return manual


class _DeployProbe(Probe):
    """The guide's deploy watch, reading the same status on every tick."""

    def __init__(self, epoch: object, observations: list[Observation]) -> None:
        self._epoch = epoch
        self._observations = observations

    def identity(self, ctx: object) -> tuple[str, str]:
        return ("deploy", "prod")

    def observe(self, ctx: object) -> Tick:
        return Tick(epoch=self._epoch, observations=list(self._observations))  # type: ignore[arg-type]


def _ctx() -> types.SimpleNamespace:
    return types.SimpleNamespace(job=types.SimpleNamespace(id="job-1"), message="{}")


def _verdicts(
    probe: Probe, clock: ManualClock, ticks: int, coalesce_secs: float = irq.DEFAULT_COALESCE_SECS
) -> list[Exception]:
    """Run *ticks* cron ticks one interval apart and return each tick's verdict."""
    verdicts: list[Exception] = []
    for _ in range(ticks):
        try:
            irq.run(_ctx(), probe, coalesce_secs=coalesce_secs)
        except (Skip, Report, Done) as exc:
            verdicts.append(exc)
        clock.advance(_INTERVAL)
    return verdicts


def _wakes(verdicts: list[Exception]) -> list[str]:
    return [str(v) for v in verdicts if isinstance(v, Report)]


@pytest.mark.parametrize(
    "epoch",
    ["4711", 4711, 47.5, True, b"4711", 0, None],
    ids=["str", "int", "float", "bool", "bytes", "zero", "none"],
)
def test_a_persisting_immediate_wakes_once_whatever_the_epoch_type(clock, epoch):
    rollback = Observation("rollback", Severity.IMMEDIATE, "prod rolled back.")
    wakes = _wakes(_verdicts(_DeployProbe(epoch, [rollback]), clock, ticks=6))
    assert wakes == ["prod rolled back."], (
        f"{len(wakes)} wakes in 6 ticks (25 min) for one rollback on deploy {epoch!r}; "
        "an IMMEDIATE is masked for the re-alert window, so it wakes once"
    )


@pytest.mark.parametrize("epoch", ["4711", 4711], ids=["str", "int"])
@pytest.mark.parametrize(
    "coalesce_secs", [irq.DEFAULT_COALESCE_SECS, 0.0], ids=["window", "no-window"]
)
def test_a_failed_stage_wakes_once_whatever_the_epoch_type(clock, epoch, coalesce_secs):
    stage = Observation("stage:migrate", Severity.WAKE, "prod: stage migrate failed.")
    # Ten ticks span 45 minutes, past the window's floor and its hard cap.
    probe = _DeployProbe(epoch, [stage])
    wakes = _wakes(_verdicts(probe, clock, ticks=10, coalesce_secs=coalesce_secs))
    assert wakes == [
        "prod: stage migrate failed."
    ], f"{len(wakes)} wakes in 10 ticks (45 min) for one failed stage on deploy {epoch!r}"


def test_a_number_epoch_reads_back_as_the_epoch_the_tick_saw(clock):
    _verdicts(_DeployProbe(4711, []), clock, ticks=1)
    state = irq.load_state(irq.state_path("deploy", "prod", "job-1"))
    assert state.get("epoch") == "4711", (
        f"the watch state reads back epoch {state.get('epoch')!r} after a tick at epoch 4711, "
        "so the next tick reads as a new epoch and wipes the dedupe memory"
    )


def test_poll_wakes_an_in_process_driver_once_for_a_number_epoch(clock):
    rollback = Observation("rollback", Severity.IMMEDIATE, "prod rolled back.")
    probe = _DeployProbe(4711, [rollback])
    outcomes = []
    for _ in range(5):
        outcomes.append(irq.poll("loop-1", "{}", probe).outcome)
        clock.advance(_INTERVAL)
    assert outcomes.count(Outcome.WAKE) == 1, [o.value for o in outcomes]


@pytest.mark.parametrize(
    "brief, told", [(None, ""), (0, ""), (42, "42")], ids=["none", "zero", "number"]
)
@pytest.mark.parametrize(
    "severity, coalesce_secs",
    [
        (Severity.WAKE, irq.DEFAULT_COALESCE_SECS),
        (Severity.WAKE, 0.0),
        (Severity.IMMEDIATE, irq.DEFAULT_COALESCE_SECS),
    ],
    ids=["wake-window", "wake-no-window", "immediate"],
)
def test_an_observation_without_a_text_brief_wakes_once(
    clock, brief, told, severity, coalesce_secs
):
    """A falsy brief wakes as an empty brief does; any other is told as its ``str()``."""
    seen = Observation("stage:migrate", severity, brief)  # type: ignore[arg-type]
    probe = _DeployProbe("4711", [seen])
    wakes = _wakes(_verdicts(probe, clock, ticks=8, coalesce_secs=coalesce_secs))
    assert wakes == [told], f"{len(wakes)} wakes in 8 ticks (35 min) for brief {brief!r}"


@pytest.mark.parametrize("brief, told", [(None, ""), (42, "42")], ids=["none", "number"])
def test_a_terminal_observation_without_a_text_brief_ends_the_watch(clock, brief, told):
    end = Observation("done", Severity.TERMINAL, brief)  # type: ignore[arg-type]
    verdicts = _verdicts(_DeployProbe("4711", [end]), clock, ticks=1)
    assert [type(v) for v in verdicts] == [Done]
    assert str(verdicts[0]) == told
