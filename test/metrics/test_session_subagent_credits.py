"""What each session's sub-agents spent, beside its own credits, on the Telemetry panel.

Sub-agent usage rows name no parent session, so the spend readers drop them. The
session's crew-log ``usage`` fold does attribute them, and ``credits_subagents`` is
read from there. These drive the real writer, fold and readers over a real crew log.
"""

from __future__ import annotations

import json

import pytest
from crew_log_drain import assert_drained

from kiro_crew.crew_log import eager as crew_log_eager
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import slot_prime
from kiro_crew.dashboard.handlers import usage as usage_mod
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

from .test_cost_breakdown import _row

SLOT = "chat-1-1700000000"
OTHER = "chat-2-1700000000"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    """Own data home, crew log on, and no warm fold or prime carried between tests."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    _floor_monkeypatch.setattr(crew_log_eager, "note_commit", lambda *a, **k: None)
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    crew_log.forget_slot_folds()
    slot_prime.reset_for_tests()
    yield
    slot_prime.reset_for_tests()
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    crew_log.forget_slot_folds()


@pytest.fixture()
def store(tmp_path, monkeypatch):
    """Point both spend readers at one throwaway row store, with no memo carried over."""

    def _write(rows):
        d = tmp_path / "usage" / "tokens"
        d.mkdir(parents=True, exist_ok=True)
        shard = d / "shard.jsonl"
        shard.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        monkeypatch.setattr(usage_mod, "_shards_in_window", lambda days, until=None: [shard])
        monkeypatch.setattr(usage_mod, "_COST_CACHE", None)
        monkeypatch.setattr(usage_mod, "_COST_CACHE_KEY", None)
        monkeypatch.setattr(usage_mod, "_SLOT_SPEND_CACHE", {})
        monkeypatch.setattr(usage_mod, "_SLOT_SPEND_CACHE_SIG", ())
        return shard

    return _write


def _session(slot: str, unit: str, *, turn_credits: float, child_credits: list[float]) -> None:
    """One session that billed *turn_credits* itself and closed one child per entry."""
    crew_log_emit.on_session_opened(unit, slot=slot)
    crew_log_emit.on_turn_completed(unit, 1, credits=turn_credits, model="m")
    for i, credits in enumerate(child_credits):
        agent_id = f"{unit}-child-{i}"
        crew_log_emit.on_subagent_spawned(unit, 1, agent_id=agent_id)
        crew_log_emit.on_subagent_completed(unit, agent_id=agent_id, credits=credits)


def _warm(*slots: str) -> None:
    """Flush the writes and fold each slot once, as an open session's cell already is."""
    assert_drained()
    crew_log.forget_slot_folds()
    for slot in slots:
        crew_log.read_slot_projection(slot, "usage")


def _convos(d):
    return {r["slot"]: r for r in d["conversations"]}


def test_a_session_reports_its_sub_agents_beside_its_own_credits(store):
    """Criterion 1: a fold of 2.0 turn and 18.0 sub-agent credits reads as two parts."""
    _session(SLOT, "acp-one", turn_credits=2.0, child_credits=[8.0, 10.0])
    _warm(SLOT)
    store([_row(slot=SLOT, credits=2.0)])

    spend = usage_mod.slot_spend()[f"dashboard:{SLOT}"]
    assert spend["credits"] == 2.0
    assert spend["credits_subagents"] == 18.0

    d = usage_mod.cost_breakdown(7)
    row = _convos(d)[SLOT]
    assert row["credits"] == 2.0
    assert row["credits_subagents"] == 18.0
    assert d["credits"] == 2.0
    assert d["credits_subagents"] == 18.0


def test_the_sub_agent_rows_stay_out_of_every_existing_figure(store):
    """Criterion 2: the part is added beside the figures, the rows still reach none."""
    _session(SLOT, "acp-one", turn_credits=2.0, child_credits=[18.0])
    _warm(SLOT)
    store(
        [_row(slot=SLOT, credits=2.0), _row(slot=SLOT, credits=3.0, age_days=9.0)]
        + [_row(slot=f"subagent:{i:08x}", credits=9.0) for i in range(2)]
    )

    assert set(usage_mod.slot_spend()) == {f"dashboard:{SLOT}"}
    d = usage_mod.cost_breakdown(7)
    assert list(_convos(d)) == [SLOT]
    assert d["conversation_count"] == 1
    assert (d["credits"], d["turns"], d["prior_credits"]) == (2.0, 1, 3.0)
    assert d["delta_pct"] == -33.0
    assert [r["credits"] for r in d["by_model"]] == [2.0]


def test_no_fold_and_nothing_reported_read_as_not_reported(store):
    """Criterion 3: no fold, or a sub-agent bucket that reported nothing, is null."""
    # OTHER's child closed with no charge, which the writer records as no credits.
    _session(OTHER, "acp-two", turn_credits=1.0, child_credits=[0.0])
    _warm(OTHER)
    store([_row(slot=SLOT, credits=2.0), _row(slot=OTHER, credits=1.0)])

    spend = usage_mod.slot_spend()
    assert spend[f"dashboard:{SLOT}"]["credits_subagents"] is None
    assert spend[f"dashboard:{OTHER}"]["credits_subagents"] is None
    d = usage_mod.cost_breakdown(7)
    assert _convos(d)[SLOT]["credits_subagents"] is None
    assert _convos(d)[OTHER]["credits_subagents"] is None
    assert d["credits_subagents"] is None


def test_a_child_counts_once_in_the_session_that_started_it(store):
    """Criterion 4: each child's credits land in exactly one session's part."""
    _session(SLOT, "acp-one", turn_credits=2.0, child_credits=[18.0])
    _session(OTHER, "acp-two", turn_credits=1.0, child_credits=[5.0])
    _warm(SLOT, OTHER)
    store([_row(slot=SLOT, credits=2.0), _row(slot=OTHER, credits=1.0)])

    spend = usage_mod.slot_spend()
    assert spend[f"dashboard:{SLOT}"]["credits_subagents"] == 18.0
    assert spend[f"dashboard:{OTHER}"]["credits_subagents"] == 5.0
    d = usage_mod.cost_breakdown(7)
    assert _convos(d)[SLOT]["credits_subagents"] == 18.0
    assert _convos(d)[OTHER]["credits_subagents"] == 5.0
    assert d["credits_subagents"] == 23.0


def test_a_dollar_view_carries_no_sub_agent_part(store):
    """The fold bills children in credits, so a mixed window counts them in one view."""
    _session(SLOT, "acp-one", turn_credits=2.0, child_credits=[18.0])
    _warm(SLOT)
    dollar_turn = {**_row(slot=SLOT, credits=0.0), "cost": 0.5}
    store([_row(slot=SLOT, credits=2.0), dollar_turn])

    d = usage_mod.cost_breakdown(7)
    assert d["credits_subagents"] == 18.0
    assert d["usd"]["credits_subagents"] is None
    assert _convos(d["usd"])[SLOT]["credits_subagents"] is None


def test_a_cold_fold_is_primed_rather_than_folded_on_the_request(store):
    """A session with no warm cell reads null at once and answers after its prime."""
    _session(SLOT, "acp-one", turn_credits=2.0, child_credits=[18.0])
    assert_drained()
    crew_log.forget_slot_folds()
    store([_row(slot=SLOT, credits=2.0)])

    assert _convos(usage_mod.cost_breakdown(7))[SLOT]["credits_subagents"] is None
    assert slot_prime.drain(timeout=FALLBACK_TIMEOUT_SECS), "the background prime never finished"
    assert slot_prime.primes_run(SLOT, "usage") == 1
    # No shard changed, so only an answer left uncached while it primed reads the part.
    assert _convos(usage_mod.cost_breakdown(7))[SLOT]["credits_subagents"] == 18.0


def test_the_sessions_table_reader_never_primes_a_cold_fold(store):
    """``slot_spend`` reads warm cells only: its poll must not queue a prime per session."""
    _session(SLOT, "acp-one", turn_credits=2.0, child_credits=[18.0])
    assert_drained()
    crew_log.forget_slot_folds()
    store([_row(slot=SLOT, credits=2.0)])

    assert usage_mod.slot_spend()[f"dashboard:{SLOT}"]["credits_subagents"] is None
    assert slot_prime.drain(timeout=FALLBACK_TIMEOUT_SECS)
    assert slot_prime.primes_run(SLOT, "usage") == 0
