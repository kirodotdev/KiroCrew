"""The root card does not bill an unmetered crew "0.00 credits".

A provider that does not bill in credits (the Claude Code and Bedrock backends fill
``cost_usd`` and tokens, never ``credits``) closes each turn with no ``credits`` key
(``emit_turn.on_turn_completed``: "absent keeps meaning unmetered"). The ``usage`` fold
then holds a total of 0.0 with every source bucket at ``reported: 0``. These tests drive
the real emitter into a real crew-log unit in a temporary home, fold the unit, build the
root card from the folds, and read the ``credits`` field. They count turns and charges,
never time.
"""

from __future__ import annotations

import asyncio

import pytest
from crew_log_drain import assert_drained, settle, unsync_appends

from kiro_crew.crew_log import emit
from kiro_crew.crew_log import projection as projections
from kiro_crew.crew_main_contract import NOT_RECORDED, build_crew_main

SESSION = "acp-unmetered-0001"


@pytest.fixture(autouse=True)
def _log_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    unsync_appends(_floor_monkeypatch)
    emit.reset_caches()
    yield
    settle()


def _card() -> dict[str, str]:
    bundle = projections.fold_session(SESSION, ("status", "usage", "approvals"))
    reads = {name: bundle.projection(name).value for name in ("status", "usage", "approvals")}
    return dict(build_crew_main({**reads, "work": {}}))  # type: ignore[typeddict-item]


async def _turns(credits: float, count: int = 3) -> None:
    emit.on_session_opened(SESSION, agent="kirocrew-conductor", slot="s", model="m")
    for turn in range(1, count + 1):
        emit.on_turn_started(SESSION, turn)
        emit.on_turn_completed(
            SESSION,
            turn,
            input_tokens=4000,
            output_tokens=900,
            credits=credits,
            duration_ms=200,
            stop_reason="end_turn",
            model="claude-sonnet-4",
        )
    await asyncio.to_thread(assert_drained)


@pytest.mark.asyncio
async def test_an_unmetered_crew_is_not_billed_zero_credits():
    await _turns(credits=0.0)
    # Off the loop: a fold takes the unit's file lock, which the loop thread never waits on.
    usage = await asyncio.to_thread(
        lambda: projections.fold_session(SESSION, ("usage",)).projection("usage").value
    )
    # The fold's own account: three turns, real tokens, no charge reported anywhere.
    assert usage["turns"]["completed"] == 3
    assert usage["tokens"]["total"] == 3 * 4900
    assert all(row["reported"] == 0 for row in usage["credits_by_source"].values())

    card = await asyncio.to_thread(_card)
    assert card["tokens"] == "14700 tokens measured"
    assert card["credits"] == NOT_RECORDED


@pytest.mark.asyncio
async def test_a_metered_crew_still_shows_its_bill():
    await _turns(credits=0.5)
    assert (await asyncio.to_thread(_card))["credits"] == "1.50 credits billed to this crew"


@pytest.mark.parametrize(
    ("by_source", "shown"),
    [
        pytest.param(None, "0.00 credits billed to this crew", id="no-split-to-read"),
        pytest.param(
            {"turn": {"credits": 0.0, "reported": 1}, "subagent": {"credits": 0.0, "reported": 0}},
            "0.00 credits billed to this crew",
            id="a-reported-zero",
        ),
        pytest.param(
            {"turn": {"credits": 0.0, "reported": 0}, "subagent": {"credits": 0.0, "reported": 0}},
            NOT_RECORDED,
            id="nothing-reported",
        ),
    ],
)
def test_a_zero_total_reads_by_what_its_split_says(by_source, shown):
    usage = (
        {"credits": 0.0} if by_source is None else {"credits": 0.0, "credits_by_source": by_source}
    )
    reads = {"status": {"turns_completed": 3}, "usage": usage, "approvals": {}, "work": {}}
    assert build_crew_main(reads)["credits"] == shown  # type: ignore[arg-type]
