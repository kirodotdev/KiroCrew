"""A side turn's parent snapshot carries the rows that opened the parent's turns.

A parent turn is not always opened by the person: a finished sub-agent's report
lands as a ``subagent`` row, a cron run, an app message or a resource wake as an
``inject`` row stamped with its ``meta.injectKind``, and a monitor or auto-nudge
cycle as a ``nudge`` row. The parent model read each of them, the person sees
each of them in the main chat, and the assistant rows after them answer them. A
side question about what just happened ("which test did the worker say failed?")
is sent the snapshot built here, so it must hold those rows too, without letting a
run of them push the person's own turns out of the snapshot's bound.

Driven on a real ``_ChatSlot`` (its own ``append``) and the real
``build_side_message``; nothing is mocked.
"""

from __future__ import annotations

import pytest

from kiro_crew.constants import SUBAGENT_COMPLETION_PREFIX
from kiro_crew.dashboard import side_context as sc
from kiro_crew.dashboard.side_state import SideState
from kiro_crew.dashboard.state import (
    _TURN_CONTINUING_INJECT_KINDS,
    CRON_NOTIFY_PREFIX,
    TURN_OPENING_INJECT_KINDS,
    _ChatSlot,
)
from kiro_crew.testing.synthetic_credentials import github_classic

_QUESTION = "which test did the worker say failed?"
_REPORT = (
    f"{SUBAGENT_COMPLETION_PREFIX} ci-probe finished: the failing test is "
    "test_login_redirect, the redirect URL drops the port."
)
_CRON = f'{CRON_NOTIFY_PREFIX}"nightly-backup"] The backup finished with 3 warnings.'
_NUDGE = "[auto-nudge cycle 2] PR 812 checks went red on lint."
_TOKEN = github_classic(seed=47)
#: The label the side model reads such a row under.
_AUTOMATION = "Automation"


def _parent_rows(slot: _ChatSlot) -> list[str]:
    """The rows of the snapshot the first side turn is sent, one line each."""
    slot._side = SideState(open=True)
    slot._side.append_user(_QUESTION)
    message = sc.build_side_message(slot, _QUESTION, is_first_turn=True)
    if sc._PARENT_SNAPSHOT_HEADER not in message:
        return []
    start = message.index(sc._PARENT_SNAPSHOT_HEADER) + len(sc._PARENT_SNAPSHOT_HEADER)
    return message[start : message.index(sc._PARENT_SNAPSHOT_FOOTER)].strip("\n").split("\n")


def _append(slot: _ChatSlot, role: str, text: str, meta: dict | None = None) -> None:
    slot.append(role, text, f"msg msg-{role}", broadcast=False, meta=meta)


def test_the_snapshot_carries_the_rows_that_opened_the_parents_turns() -> None:
    slot = _ChatSlot("parent")
    _append(slot, "user", "Spawn a worker to find why CI fails")
    _append(slot, "assistant", "Started worker ci-probe.")
    _append(slot, "subagent", _REPORT)
    _append(slot, "assistant", "Thanks, I'll patch the redirect.")
    _append(slot, "inject", _CRON, {"injectKind": "cron", "cronLabel": "nightly-backup"})
    _append(slot, "assistant", "Noted the backup warnings.")
    _append(slot, "nudge", _NUDGE)

    # Every row the parent model answered is in the side model's background, in
    # the parent's own order, and the three it did not get from the person are
    # drawn as automation, never as the person's own words.
    assert _parent_rows(slot) == [
        "User: Spawn a worker to find why CI fails",
        "Assistant: Started worker ci-probe.",
        f"{_AUTOMATION}: {_REPORT}",
        "Assistant: Thanks, I'll patch the redirect.",
        f"{_AUTOMATION}: {_CRON}",
        "Assistant: Noted the backup warnings.",
        f"{_AUTOMATION}: {_NUDGE}",
    ]


@pytest.mark.parametrize("kind", sorted(TURN_OPENING_INJECT_KINDS))
def test_every_turn_opening_inject_kind_is_carried(kind: str) -> None:
    slot = _ChatSlot("parent")
    _append(slot, "user", "keep an eye on it")
    _append(slot, "inject", f"delivery of kind {kind}", {"injectKind": kind})

    assert _parent_rows(slot) == [
        "User: keep an eye on it",
        f"{_AUTOMATION}: delivery of kind {kind}",
    ]


@pytest.mark.parametrize(
    ("role", "meta"),
    [
        *(("inject", {"injectKind": kind}) for kind in sorted(_TURN_CONTINUING_INJECT_KINDS)),
        ("inject", None),
        ("inject", {"injectKind": ["cron"]}),
        ("nudge", {"steer": True}),
        ("subagent", {"steer": True}),
    ],
)
def test_a_row_that_opened_no_turn_stays_out(role: str, meta: dict | None) -> None:
    """A recovery continuation and a replay of the person's own words resume the
    turn above them, a row with no kind (a note, a hook or policy notice)
    dispatched nothing, and a wake steered into a running turn opened none: none of
    them is a turn the snapshot misses."""
    slot = _ChatSlot("parent")
    _append(slot, "user", "deploy the alpha stack")
    _append(slot, role, "not a turn of its own", meta)

    assert _parent_rows(slot) == ["User: deploy the alpha stack"]


def test_a_run_of_automation_rows_keeps_the_persons_request_in_the_bound() -> None:
    """A monitored chat holds far more cycles than the bound: the newest are kept,
    only up to their share, and the person's request above them stays."""
    slot = _ChatSlot("parent")
    _append(slot, "user", "watch the prod deploy and tell me when it is green")
    cycles = 2 * sc._MAX_PARENT_SNAPSHOT_CHARS // sc._PARENT_LINE_TRUNCATE
    for cycle in range(cycles):
        _append(slot, "nudge", f"[auto-nudge cycle {cycle}] " + "z" * sc._PARENT_LINE_TRUNCATE)
    _append(slot, "assistant", "Still deploying.")

    rows = _parent_rows(slot)
    automation = [row for row in rows if row.startswith(f"{_AUTOMATION}: ")]

    assert rows[0] == "User: watch the prod deploy and tell me when it is green"
    assert rows[-1] == "Assistant: Still deploying."
    assert any(f"[auto-nudge cycle {cycles - 1}]" in row for row in automation), rows[-2:]
    assert len(automation) < cycles
    assert sum(len(row) + 1 for row in automation) <= sc._MAX_PARENT_AUTOMATION_CHARS
    assert len("\n".join(rows)) <= sc._MAX_PARENT_SNAPSHOT_CHARS


@pytest.mark.parametrize("cycles", [50, 70])
def test_the_persons_and_the_assistants_rows_are_kept_as_before(cycles: int) -> None:
    """The person's and the assistant's rows are picked as if no automation row were
    there, and the automation rows fill the room they leave: a chat whose
    conversation fills the bound carries none of them, as before."""

    def snapshot(wakes: bool) -> list[str]:
        slot = _ChatSlot("parent")
        _append(slot, "user", "watch the prod deploy")
        for cycle in range(cycles):
            if wakes:
                _append(slot, "nudge", f"[auto-nudge cycle {cycle}] " + "z" * 500)
            _append(slot, "assistant", f"[reply {cycle}] " + "y" * 500)
        return _parent_rows(slot)

    rows, before = snapshot(wakes=True), snapshot(wakes=False)
    automation = [row for row in rows if row.startswith(f"{_AUTOMATION}: ")]
    assert [row for row in rows if row not in automation] == before
    room = sc._MAX_PARENT_SNAPSHOT_CHARS - sum(len(row) for row in before)
    assert sum(len(row) + 1 for row in automation) <= room
    assert bool(automation) == (cycles == 50), len(automation)


def test_an_automation_row_is_redacted_as_an_assistant_row_is() -> None:
    slot = _ChatSlot("parent")
    _append(slot, "user", "Spawn a worker to find why CI fails")
    _append(slot, "subagent", f"{_REPORT} Its token is {_TOKEN}.")

    carried = _parent_rows(slot)[-1]
    assert carried.startswith(f"{_AUTOMATION}: {_REPORT} Its token is "), carried
    assert _TOKEN not in carried
