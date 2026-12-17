"""Structured completion facts ride on the message meta, not the prose.

A finished sub-agent's completion is injected as the parent's next turn and
rendered by the dashboard as a card. Recovering the card's header facts
(outcome, tallies, which agent) by re-parsing the English prose the gateway
composes is fragile: a reword can silently break rendering with no failing test.

The gateway now stamps those facts as a structured dict on the injected row's
``meta[SUBAGENT_COMPLETION_META_KEY]``. These tests pin the helper shapes and
prove the queue-drain path carries the meta onto the row (and does not invent it
for a plain user message or a merged turn).
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from chat_test_helpers import _make_state

from kiro_crew.constants import SUBAGENT_COMPLETION_META_KEY
from kiro_crew.dashboard.chat_runner import _start_next_queued_turn
from kiro_crew.dashboard.state import (
    SUBAGENT_BATCH_COMPLETION_PREFIX,
    SUBAGENT_COMPLETION_PREFIX,
)
from kiro_crew.subagent_completion_meta import (
    OUTCOME_FAILED,
    OUTCOME_INTERRUPTED,
    OUTCOME_OK,
    OUTCOME_STOPPED,
    emit_credits,
    emit_elapsed,
    single_completion_meta,
    wave_chunk_meta,
    wave_final_meta,
)

SINGLE = (
    f"{SUBAGENT_COMPLETION_PREFIX}\n"
    "Agent `a1` (kirocrew) completed ✅\n"
    "Task: add a label\n"
    "\n"
    "done."
)
WAVE = (
    f"{SUBAGENT_BATCH_COMPLETION_PREFIX}\n"
    "Batch results 1/1 — wave finished: 8 ✅ · 1 ❌ · 0 ⏹ of 9 agents. "
    "All results delivered.\n"
    "This run is complete.\n"
    "\n"
    "— `a1` ✅ first"
)


def _swallow_turn(_state, _slot, coro):
    """Stand-in for ``spawn_guarded_turn`` that never runs the turn.

    The drain hands a live ``_run_chat`` coroutine to the spawner; a bare
    ``MagicMock`` would drop it un-awaited and the interpreter reports that at
    garbage collection, against whichever later test happens to trigger it.
    Closing it here settles the coroutine without running a model turn.
    """
    coro.close()
    return MagicMock()


class TestMetaHelperShapes:
    """The dict shape is a wire contract with subagentCompletion.ts; keep the
    field names and the outcome tokens in lockstep with the ParsedSingleCompletion
    / ParsedBatchCompletion interfaces there."""

    def test_single_carries_outcome_agent_and_task(self) -> None:
        m = single_completion_meta(
            agent_id="a1", outcome=OUTCOME_OK, agent_name="kirocrew", task="add a label"
        )
        assert m == {
            "kind": "single",
            "agentId": "a1",
            "agentName": "kirocrew",
            "outcome": "ok",
            "task": "add a label",
            "note": "",
            "requestedModel": "",
            "resolvedModel": "",
        }

    def test_single_carries_requested_and_resolved_model(self) -> None:
        # The served model is auditable against the requested pin: the
        # card shows the resolved id and can flag a downgrade when the two differ.
        m = single_completion_meta(
            agent_id="a1",
            outcome=OUTCOME_OK,
            agent_name="kirocrew",
            task="review the diff",
            requested_model="claude-opus-4.8",
            resolved_model="claude-opus-4.7",
        )
        assert m["requestedModel"] == "claude-opus-4.8"
        assert m["resolvedModel"] == "claude-opus-4.7"

    def test_single_model_fields_default_empty_when_unknown(self) -> None:
        # A provider that cannot report a served model leaves both "" — the card
        # must treat that as "don't show", never as a wildcard.
        m = single_completion_meta(agent_id="a1", outcome=OUTCOME_OK)
        assert m["requestedModel"] == "" and m["resolvedModel"] == ""

    def test_single_note_carries_the_only_explanation_on_orphan_shapes(self) -> None:
        m = single_completion_meta(
            agent_id="a1", outcome=OUTCOME_INTERRUPTED, note="orphaned by gateway restart"
        )
        assert m["outcome"] == "interrupted"
        assert m["note"] == "orphaned by gateway restart"

    def test_outcome_tokens_match_the_frontend_union(self) -> None:
        assert (OUTCOME_OK, OUTCOME_FAILED, OUTCOME_STOPPED, OUTCOME_INTERRUPTED) == (
            "ok",
            "failed",
            "stopped",
            "interrupted",
        )

    def test_wave_final_carries_tallies_not_progress(self) -> None:
        m = wave_final_meta(chunk=1, chunks=1, ok=8, failed=1, stopped=0, total=9)
        assert m["kind"] == "batch"
        assert m["final"] is True
        assert (m["ok"], m["failed"], m["stopped"], m["total"]) == (8, 1, 0, 9)
        # delivered/running are implied by final and left for the frontend.
        assert "delivered" not in m and "running" not in m

    def test_wave_final_counts_partial_members_apart(self) -> None:
        m = wave_final_meta(chunk=1, chunks=1, ok=1, failed=0, stopped=0, partial=1, total=2)
        assert (m["ok"], m["partial"], m["total"]) == (1, 1, 2)

    def test_wave_final_without_partial_members_carries_no_partial_key(self) -> None:
        m = wave_final_meta(chunk=1, chunks=1, ok=2, failed=0, stopped=0, total=2)
        assert "partial" not in m

    def test_single_partial_key_only_when_true(self) -> None:
        assert single_completion_meta(agent_id="a1", outcome=OUTCOME_OK, partial=True)["partial"]
        assert "partial" not in single_completion_meta(agent_id="a1", outcome=OUTCOME_OK)

    def test_wave_chunk_carries_progress_not_tallies(self) -> None:
        m = wave_chunk_meta(chunk=1, chunks=3, delivered=10, total=30, running=20)
        assert m["final"] is False
        assert (m["delivered"], m["total"], m["running"]) == (10, 30, 20)
        assert "ok" not in m and "failed" not in m


class TestCreditsAndElapsedKeys:
    """``credits``/``elapsed`` are the usage line's figures, unrounded. A key is
    present only when its value is known; absent means "not reported", not zero."""

    def test_single_carries_credits_and_elapsed_when_both_are_known(self) -> None:
        m = single_completion_meta(agent_id="a1", outcome=OUTCOME_OK, credits=3.25, elapsed=12.4)
        assert (m["credits"], m["elapsed"]) == (3.25, 12.4)

    def test_single_omits_credits_when_zero_and_keeps_elapsed(self) -> None:
        m = single_completion_meta(agent_id="a1", outcome=OUTCOME_OK, credits=0.0, elapsed=12.4)
        assert "credits" not in m and m["elapsed"] == 12.4

    def test_single_omits_both_keys_when_usage_is_unreported(self) -> None:
        # The restart-notice shape: a builder call that passes no usage.
        m = single_completion_meta(agent_id="a1", outcome=OUTCOME_OK)
        assert "credits" not in m and "elapsed" not in m

    def test_single_keeps_a_zero_elapsed(self) -> None:
        m = single_completion_meta(agent_id="a1", outcome=OUTCOME_OK, credits=3.25, elapsed=0.0)
        assert (m["credits"], m["elapsed"]) == (3.25, 0.0)

    @pytest.mark.parametrize(
        "bad", [float("nan"), float("inf"), -1.0, True, pytest.param(10**400, id="huge")]
    )
    def test_a_figure_that_is_not_a_known_number_is_omitted(self, bad: object) -> None:
        assert emit_credits(bad) is None and emit_elapsed(bad) is None

    def test_each_wave_chunk_carries_its_credits_and_no_elapsed(self) -> None:
        final = wave_final_meta(chunk=2, chunks=2, ok=3, failed=0, stopped=0, total=6, credits=4.5)
        chunk = wave_chunk_meta(chunk=1, chunks=3, delivered=10, total=30, running=20, credits=7.0)
        assert (final["credits"], chunk["credits"]) == (4.5, 7.0)
        assert "elapsed" not in final and "elapsed" not in chunk

    def test_a_wave_chunk_omits_credits_when_no_member_reported(self) -> None:
        final = wave_final_meta(chunk=1, chunks=1, ok=1, failed=0, stopped=0, total=1, credits=0.0)
        chunk = wave_chunk_meta(chunk=1, chunks=2, delivered=1, total=2, running=1, credits=0.0)
        assert "credits" not in final and "credits" not in chunk


_USAGE_KEYS = ("costUsd", "inputTokens", "outputTokens", "cachedReadTokens", "cachedWriteTokens")


class TestCostAndTokenKeys:
    """``costUsd`` and the four token counts sit flat beside ``credits``. Each
    key is present only above zero; absent means "not reported", not zero."""

    def test_single_carries_the_cost_and_every_token_count(self) -> None:
        m = single_completion_meta(
            agent_id="a1",
            outcome=OUTCOME_OK,
            cost_usd=0.1134567,
            input_tokens=1200,
            output_tokens=340,
            cached_read_tokens=5000,
            cached_write_tokens=70,
        )
        assert [m[key] for key in _USAGE_KEYS] == [0.1134567, 1200, 340, 5000, 70]
        assert all(type(m[key]) is int for key in _USAGE_KEYS[1:])

    def test_a_cost_without_tokens_adds_the_cost_alone(self) -> None:
        m = single_completion_meta(agent_id="a1", outcome=OUTCOME_OK, cost_usd=0.11)
        assert [key for key in _USAGE_KEYS if key in m] == ["costUsd"]

    def test_tokens_without_a_cost_add_no_cost_key(self) -> None:
        m = single_completion_meta(
            agent_id="a1", outcome=OUTCOME_OK, cost_usd=0.0, input_tokens=9, output_tokens=4
        )
        assert [key for key in _USAGE_KEYS if key in m] == ["inputTokens", "outputTokens"]

    def test_a_zero_token_count_is_omitted_beside_positive_ones(self) -> None:
        m = single_completion_meta(
            agent_id="a1",
            outcome=OUTCOME_OK,
            input_tokens=9,
            output_tokens=4,
            cached_read_tokens=0,
            cached_write_tokens=2,
        )
        assert "cachedReadTokens" not in m
        assert (m["inputTokens"], m["outputTokens"], m["cachedWriteTokens"]) == (9, 4, 2)

    def test_a_credit_billed_run_with_no_tokens_reads_as_before(self) -> None:
        # kiro-cli: every token field and the dollar cost are zero.
        m = single_completion_meta(
            agent_id="a1",
            outcome=OUTCOME_OK,
            credits=3.25,
            elapsed=12.4,
            cost_usd=0.0,
            input_tokens=0,
            output_tokens=0,
            cached_read_tokens=0,
            cached_write_tokens=0,
        )
        assert m == single_completion_meta(
            agent_id="a1", outcome=OUTCOME_OK, credits=3.25, elapsed=12.4
        )
        assert not any(key in m for key in _USAGE_KEYS)

    @pytest.mark.parametrize(
        "bad", [None, -1, -0.5, 0, True, float("nan"), float("inf"), "12", 12.0, 12.5]
    )
    def test_a_token_count_that_is_not_a_positive_integer_is_omitted(self, bad: object) -> None:
        m = single_completion_meta(
            agent_id="a1",
            outcome=OUTCOME_OK,
            input_tokens=bad,  # type: ignore[arg-type]
            output_tokens=3,
        )
        assert "inputTokens" not in m and m["outputTokens"] == 3

    @pytest.mark.parametrize("bad", [None, -0.01, 0.0, True, float("nan"), float("inf"), "0.11"])
    def test_a_cost_that_is_not_a_known_positive_number_is_omitted(self, bad: object) -> None:
        m = single_completion_meta(
            agent_id="a1",
            outcome=OUTCOME_OK,
            cost_usd=bad,  # type: ignore[arg-type]
            output_tokens=3,
        )
        assert "costUsd" not in m and m["outputTokens"] == 3

    def test_a_wave_chunk_carries_no_cost_or_token_keys(self) -> None:
        final = wave_final_meta(chunk=1, chunks=1, ok=1, failed=0, stopped=0, total=1, credits=1.0)
        chunk = wave_chunk_meta(chunk=1, chunks=2, delivered=1, total=2, running=1, credits=1.0)
        assert not any(key in final or key in chunk for key in _USAGE_KEYS)


class TestDrainStampsMetaOntoRow:
    @pytest.mark.asyncio
    async def test_single_completion_meta_lands_on_the_subagent_row(self, tmp_path) -> None:
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("meta-single")
        slot.queue_append(
            SINGLE,
            meta={
                SUBAGENT_COMPLETION_META_KEY: single_completion_meta(
                    agent_id="a1", outcome=OUTCOME_OK, agent_name="kirocrew", task="add a label"
                )
            },
        )
        with patch("kiro_crew.dashboard.chat_runner.spawn_guarded_turn", side_effect=_swallow_turn):
            started = await _start_next_queued_turn(state, slot)

        assert started is True
        row = [m for m in slot.messages if m["role"] == "subagent"][0]
        stamped = row["meta"][SUBAGENT_COMPLETION_META_KEY]
        assert stamped["kind"] == "single"
        assert stamped["agentId"] == "a1"
        assert stamped["outcome"] == "ok"

    @pytest.mark.asyncio
    async def test_wave_digest_meta_lands_on_the_subagent_row(self, tmp_path) -> None:
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("meta-wave")
        slot.queue_append(
            WAVE,
            meta={
                SUBAGENT_COMPLETION_META_KEY: wave_final_meta(
                    chunk=1, chunks=1, ok=8, failed=1, stopped=0, total=9
                )
            },
        )
        with patch("kiro_crew.dashboard.chat_runner.spawn_guarded_turn", side_effect=_swallow_turn):
            await _start_next_queued_turn(state, slot)

        row = [m for m in slot.messages if m["role"] == "subagent"][0]
        stamped = row["meta"][SUBAGENT_COMPLETION_META_KEY]
        assert stamped["kind"] == "batch"
        assert stamped["final"] is True
        assert stamped["ok"] == 8 and stamped["failed"] == 1

    @pytest.mark.asyncio
    async def test_a_plain_user_message_gets_no_completion_meta(self, tmp_path) -> None:
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("meta-user")
        slot.queue_append("please fix the bug")
        with patch("kiro_crew.dashboard.chat_runner.spawn_guarded_turn", side_effect=_swallow_turn):
            await _start_next_queued_turn(state, slot)

        row = [m for m in slot.messages if m["role"] == "user"][0]
        meta = row.get("meta") or {}
        assert SUBAGENT_COMPLETION_META_KEY not in meta

    @pytest.mark.asyncio
    async def test_meta_is_dropped_when_a_completion_is_merged(self, tmp_path) -> None:
        """Per-entry facts are meaningless once several entries merge under one
        synthetic header, so meta is only attached to a single un-merged system
        injection. Subagent completions never merge in practice (they break a
        user-message merge and drain one at a time); this guards the invariant
        directly by staging a completion carrying meta behind a user message and
        confirming the drained (user) row is unstamped."""
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("meta-merge")
        # A user message drains first (a completion never merges with it), so the
        # first drained row is the user's and must carry no completion meta even
        # though a completion with meta sits behind it in the queue.
        slot.queue_append("do a thing")
        slot.queue_append(
            SINGLE,
            meta={
                SUBAGENT_COMPLETION_META_KEY: single_completion_meta(
                    agent_id="a1", outcome=OUTCOME_OK
                )
            },
        )
        with patch("kiro_crew.dashboard.chat_runner.spawn_guarded_turn", side_effect=_swallow_turn):
            await _start_next_queued_turn(state, slot)

        drained = [m for m in slot.messages if m["role"] in ("user", "subagent")][0]
        assert drained["role"] == "user"
        assert SUBAGENT_COMPLETION_META_KEY not in (drained.get("meta") or {})
