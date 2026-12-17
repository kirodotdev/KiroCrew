"""What a sub-agent completion says, pinned through ``on_done``.

The completion consumer composes one report per terminal record: the status line,
the detail (a stop, an error with its partial output, a summary of a truncated
result, or the result itself), the redacted task, the usage line and the card
facts. A wave member is folded into its wave's digest instead: counted, held for
the next chunk or flushed with it, and the wave closed once its last member is in.

These tests pin the text and facts that leave the consumer, and the wave
decisions a flush-only record or a failing manager probe takes, so the report
reads the same wherever it is composed.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_gateway_subagent_wiring import _Done, harness, make_info

from kiro_crew.context_management import KEPT_ANSWER_CUT_NOTE
from kiro_crew.dashboard.chat_utils import TEXT_INJECTED_META_KEY
from kiro_crew.dashboard.state import SUBAGENT_FINAL_COMPLETION_NOTE
from kiro_crew.slack import gateway as gw_mod


@pytest.fixture
def done(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Done]:
    # Pin the default chunk size so a host's KIROCREW_SUBAGENT_DIGEST_CHUNK_SIZE
    # cannot regroup a wave; a test that needs another size sets its own.
    monkeypatch.setattr(gw_mod, "SUBAGENT_DIGEST_CHUNK_SIZE", 10)
    yield from harness(monkeypatch)


def _busy_tab(done: _Done) -> Any:
    """A tab that stays busy, so a completion is queued with its card facts."""
    slot = done.tab("main")
    slot.running = True
    return slot


def _wave_record(total: int, **fields: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "total": total,
        "done": 0,
        "ok": 0,
        "err": 0,
        "stopped": 0,
        "not_run": 0,
        "fail_lines": [],
        "ok_lines": [],
        "held_ok_deliveries": [],
        "held_infos": [],
        "flushed": 0,
        "chunks": 0,
        "chunk_credits": 0.0,
    }
    record.update(fields)
    return record


# ── the single report ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_stop_by_the_parent_names_its_origin(done: _Done) -> None:
    info = make_info(parent="subagent:p1", result="half done")
    info.user_stopped = True
    info._stop_origin = "parent ended"

    await done.done(info)

    ((args, _kw),) = done.notices()
    assert args[1] == "Subagent `a1` stopped"
    assert "Stopped (parent ended) before completing." in args[2]
    assert "Partial output:\nhalf done" in args[2]
    assert "Stopped by the user" not in args[2]


@pytest.mark.asyncio
async def test_a_failure_carries_its_error_and_its_flagged_partial_output(
    done: _Done,
) -> None:
    info = make_info(parent="subagent:p1", error="boom", result="streamed so far")
    info.partial = True

    await done.done(info)

    ((args, _kw),) = done.notices()
    assert args[1] == "Subagent `a1` failed"
    assert args[2].endswith(
        "Error: boom\n\nPartial output (the run did NOT finish — do not treat this as a "
        "completed result):\nstreamed so far"
    )


@pytest.mark.asyncio
async def test_a_truncated_result_is_summarised_with_its_path(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, str]] = []

    def _summary(result: str, path: str) -> str:
        seen.append((result, path))
        return "SUMMARY"

    monkeypatch.setattr(gw_mod, "summarize_result", _summary)
    info = make_info(parent="subagent:p1", result="long result")
    info.result_path = "/r/a1/result.txt"
    info.result_truncated = True

    await done.done(info)

    assert seen == [("long result", "/r/a1/result.txt")]
    ((args, _kw),) = done.notices()
    assert args[2].endswith("\n\nSUMMARY")


@pytest.mark.asyncio
async def test_an_empty_result_reads_as_no_response(done: _Done) -> None:
    await done.done(make_info(parent="subagent:p1", result=""))

    ((args, _kw),) = done.notices()
    assert args[2].endswith("\n\n_No response._")


@pytest.mark.asyncio
async def test_detail_task_and_title_are_redacted_before_the_task_is_cut(
    done: _Done,
) -> None:
    task = "x" * 97 + "SECRET" + " and more"
    info = make_info(agent_id="idSECRET", parent="subagent:p1", task=task, result="EXFIL r")

    await done.done(info)

    ((args, _kw),) = done.notices()
    assert args[1] == "Subagent `id[R]` completed"
    task_text = "x" * 97 + "[R] …"
    assert args[2] == f"{task_text}\n\nUsage: {gw_mod.format_subagent_usage(0.25, 12.0)}\n\n[U] r"


@pytest.mark.asyncio
async def test_a_queued_completion_carries_its_card_facts(done: _Done) -> None:
    slot = _busy_tab(done)
    info = make_info(agent_id="a7", task="card task")
    info.agent = "helper"
    info.model = "m-requested"
    info.resolved_model = "m-served"

    await done.done(info)

    ((text, kind, meta),) = slot.queued
    assert kind == gw_mod.SUBAGENT_COMPLETION_KIND
    assert text.startswith(f"{gw_mod.SUBAGENT_COMPLETION_PREFIX}\nAgent `a7` (helper) completed")
    assert meta == {
        gw_mod.SUBAGENT_COMPLETION_META_KEY: gw_mod.single_completion_meta(
            agent_id="a7",
            outcome=gw_mod.OUTCOME_OK,
            agent_name="helper",
            task="card task",
            requested_model="m-requested",
            resolved_model="m-served",
            credits=0.25,
            elapsed=12.0,
        ),
        TEXT_INJECTED_META_KEY: True,
    }


@pytest.mark.asyncio
async def test_a_completion_with_zero_credits_carries_elapsed_alone(done: _Done) -> None:
    slot = _busy_tab(done)
    info = make_info()
    info.credits = 0.0

    await done.done(info)

    ((_text, _kind, meta),) = slot.queued
    card = meta[gw_mod.SUBAGENT_COMPLETION_META_KEY]
    assert "credits" not in card and card["elapsed"] == 12.0


_USAGE_KEYS = ("costUsd", "inputTokens", "outputTokens", "cachedReadTokens", "cachedWriteTokens")


@pytest.mark.asyncio
async def test_a_dollar_billed_completion_carries_the_records_cost_unrounded(
    done: _Done,
) -> None:
    slot = _busy_tab(done)
    info = make_info()
    info.credits = 0.0
    info.cost_usd = 0.1134567

    await done.done(info)

    ((_text, _kind, meta),) = slot.queued
    card = meta[gw_mod.SUBAGENT_COMPLETION_META_KEY]
    assert card["costUsd"] == info.cost_usd == 0.1134567
    assert "credits" not in card and card["elapsed"] == 12.0
    assert not any(key in card for key in _USAGE_KEYS[1:])


@pytest.mark.asyncio
async def test_a_completion_carries_the_token_sums_of_both_settled_turns(done: _Done) -> None:
    from kiro_crew.acp.types import AcpEvent, TurnUsage
    from kiro_crew.providers.base import EVENT_COMPLETE
    from kiro_crew.subagent import _RunCreditAccounting

    slot = _busy_tab(done)
    info = make_info()
    info.credits = 0.0
    accounting = _RunCreditAccounting(info)
    for usage in (
        TurnUsage(
            input_tokens=100,
            output_tokens=20,
            cache_read_tokens=3000,
            cache_creation_tokens=40,
            cost_usd=0.02,
        ),
        TurnUsage(
            input_tokens=11,
            output_tokens=7,
            cache_read_tokens=500,
            cache_creation_tokens=2,
            cost_usd=0.01,
        ),
    ):
        accounting.begin(MagicMock())
        accounting.settle(AcpEvent(kind=EVENT_COMPLETE, usage=usage))

    await done.done(info)

    ((_text, _kind, meta),) = slot.queued
    card = meta[gw_mod.SUBAGENT_COMPLETION_META_KEY]
    assert [card[key] for key in _USAGE_KEYS[1:]] == [111, 27, 3500, 42]
    assert all(type(card[key]) is int for key in _USAGE_KEYS[1:])
    assert card["costUsd"] == pytest.approx(0.03)


@pytest.mark.asyncio
async def test_a_token_field_left_at_zero_is_omitted_beside_the_others(done: _Done) -> None:
    slot = _busy_tab(done)
    info = make_info()
    info.input_tokens = 9
    info.output_tokens = 4

    await done.done(info)

    ((_text, _kind, meta),) = slot.queued
    card = meta[gw_mod.SUBAGENT_COMPLETION_META_KEY]
    assert [key for key in _USAGE_KEYS if key in card] == ["inputTokens", "outputTokens"]
    assert (card["credits"], card["elapsed"]) == (0.25, 12.0)


@pytest.mark.asyncio
async def test_a_credit_billed_completion_adds_no_cost_or_token_keys(done: _Done) -> None:
    """kiro-cli: a record whose dollar cost and token fields are all zero, which
    is also every record that never set them."""
    slot = _busy_tab(done)

    await done.done(make_info())

    ((_text, _kind, meta),) = slot.queued
    card = meta[gw_mod.SUBAGENT_COMPLETION_META_KEY]
    assert not any(key in card for key in _USAGE_KEYS)
    assert (card["credits"], card["elapsed"]) == (0.25, 12.0)


@pytest.mark.asyncio
async def test_cost_and_tokens_leave_the_prose_usage_line_as_it_was(done: _Done) -> None:
    slot = _busy_tab(done)
    plain = make_info("a1")
    billed = make_info("a1")
    billed.cost_usd = 0.11
    billed.input_tokens = 1200
    billed.output_tokens = 340
    billed.cache_read_tokens = 5000
    billed.cache_creation_tokens = 70

    await done.done(plain)
    await done.done(billed)

    (plain_text, _, _), (billed_text, _, _) = slot.queued
    assert billed_text == plain_text
    assert f"\n\nUsage: {gw_mod.format_subagent_usage(0.25, 12.0)}\n\n" in billed_text


@pytest.mark.asyncio
async def test_a_wave_digest_carries_no_cost_or_token_keys(done: _Done) -> None:
    slot = _busy_tab(done)
    for agent_id in ("w0", "w1"):
        info = make_info(agent_id, batch_id="w14", batch_total=2)
        info.cost_usd = 0.11
        info.input_tokens = 1200
        await done.done(info)

    ((_text, _kind, meta),) = slot.queued
    card = meta[gw_mod.SUBAGENT_COMPLETION_META_KEY]
    assert (card["kind"], card["credits"]) == ("batch", 0.5)
    assert not any(key in card for key in _USAGE_KEYS)


@pytest.mark.asyncio
async def test_a_lone_run_without_tool_calls_carries_the_claim_note(done: _Done) -> None:
    slot = _busy_tab(done)
    info = make_info()
    info.tool_count = 0

    await done.done(info)

    ((text, _kind, _meta),) = slot.queued
    assert text.endswith(
        f"\n\nWarning: Agent `a1` {gw_mod.NO_TOOL_CALLS_NOTE}\n\n{SUBAGENT_FINAL_COMPLETION_NOTE}"
    )


# ── the wave ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_one_member_wave_is_reported_as_its_own_completion(done: _Done) -> None:
    slot = _busy_tab(done)

    await done.done(make_info(batch_id="w1", batch_total=1))

    ((text, _kind, meta),) = slot.queued
    assert text.startswith(gw_mod.SUBAGENT_COMPLETION_PREFIX)
    assert meta[gw_mod.SUBAGENT_COMPLETION_META_KEY] == gw_mod.single_completion_meta(
        agent_id="a1",
        outcome=gw_mod.OUTCOME_OK,
        agent_name="",
        task="do the thing",
        requested_model="",
        resolved_model="",
        credits=0.25,
        elapsed=12.0,
    )
    done.mgr.finalize_batch.assert_called_once_with("w1")
    assert done.frames("batch_finished") == [
        {"batch_id": "w1", "slot": "main", "total": 1, "ok": 1, "err": 0, "stopped": 0}
    ]
    assert "w1" not in done.orch._batch_progress


@pytest.mark.asyncio
async def test_a_wave_line_names_the_served_model_after_display_redaction(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown: list[str] = []

    def _display(text: str, _redact: Any) -> tuple[str, int]:
        shown.append(text)
        return text.replace("SECRET", "[D]"), 0

    monkeypatch.setattr(gw_mod, "redact_for_display", _display)
    slot = _busy_tab(done)
    first = make_info("w0", batch_id="w2", batch_total=2)
    first.resolved_model = "mSECRET"
    second = make_info("w1", batch_id="w2", batch_total=2)

    await done.done(first)
    await done.done(second)

    assert shown == ["mSECRET"]
    ((text, _kind, meta),) = slot.queued
    assert text.startswith(gw_mod.SUBAGENT_BATCH_COMPLETION_PREFIX)
    assert "— `w0` completed · do the thing · model m[D] · " in text
    assert (
        "— `w1` completed · do the thing · " in text
        and "`w1` completed · do the thing · model" not in text
    )
    assert meta[gw_mod.SUBAGENT_COMPLETION_META_KEY] == gw_mod.wave_final_meta(
        chunk=1, chunks=1, ok=2, failed=0, stopped=0, total=2, credits=0.5
    )


@pytest.mark.asyncio
async def test_a_partial_member_is_counted_apart_from_the_succeeded_ones(done: _Done) -> None:
    """#54514: a member that ended PARTIAL is not counted as succeeded in the
    card facts, and the tally sentence the card regexes read keeps its shape."""
    from kiro_crew.dashboard.system_notices import _SUBAGENT_WAVE_RE
    from kiro_crew.messaging.empty_turn_copy import EMPTY_TURN_NOTICE_AFTER_WORK

    slot = _busy_tab(done)
    partial = make_info("w0", batch_id="w20", batch_total=2, result=EMPTY_TURN_NOTICE_AFTER_WORK)
    partial.partial = True

    await done.done(partial)
    await done.done(make_info("w1", batch_id="w20", batch_total=2))

    ((text, _kind, meta),) = slot.queued
    card = meta[gw_mod.SUBAGENT_COMPLETION_META_KEY]
    assert card == gw_mod.wave_final_meta(
        chunk=1, chunks=1, ok=1, failed=0, stopped=0, partial=1, total=2, credits=0.5
    )
    assert (card["ok"], card["partial"]) == (1, 1)
    assert (
        "wave finished: 2 completed · 0 failed · 0 stopped of 2 agents. "
        "1 of the completed runs ended partial, without a closing reply: "
        "check their lines below before treating their work as done. "
        "All results delivered.\n"
    ) in text
    assert _SUBAGENT_WAVE_RE.search(text)
    assert "— `w0` completed (partial: ended without a closing reply after tool calls)" in text


@pytest.mark.asyncio
async def test_a_wave_with_no_partial_member_reads_as_before(done: _Done) -> None:
    slot = _busy_tab(done)

    await done.done(make_info("w0", batch_id="w21", batch_total=2))
    await done.done(make_info("w1", batch_id="w21", batch_total=2))

    ((text, _kind, meta),) = slot.queued
    card = meta[gw_mod.SUBAGENT_COMPLETION_META_KEY]
    assert "partial" not in card
    assert card["ok"] == 2
    assert "ended partial" not in text
    assert "of 2 agents. All results delivered.\n" in text


@pytest.mark.asyncio
async def test_a_lone_partial_run_is_flagged_partial_on_its_card(done: _Done) -> None:
    """#54514: a single run that ended PARTIAL is not drawn as a plain success."""
    slot = _busy_tab(done)
    info = make_info()
    info.partial = True

    await done.done(info)

    ((_text, _kind, meta),) = slot.queued
    card = meta[gw_mod.SUBAGENT_COMPLETION_META_KEY]
    assert (card["outcome"], card["partial"]) == (gw_mod.OUTCOME_OK, True)


@pytest.mark.asyncio
async def test_a_lone_finished_run_carries_no_partial_key(done: _Done) -> None:
    slot = _busy_tab(done)

    await done.done(make_info())

    ((_text, _kind, meta),) = slot.queued
    assert "partial" not in meta[gw_mod.SUBAGENT_COMPLETION_META_KEY]


@pytest.mark.asyncio
async def test_a_failure_line_cuts_its_detail_at_four_hundred(done: _Done) -> None:
    slot = _busy_tab(done)

    await done.done(make_info("w0", batch_id="w3", batch_total=2, error="e" * 500))
    await done.done(make_info("w1", batch_id="w3", batch_total=2))

    ((text, _kind, _meta),) = slot.queued
    detail = "Error: " + "e" * 500
    assert f"  {detail[:400]}…\n— `w1` completed" in text


@pytest.mark.asyncio
@pytest.mark.parametrize("user_stop", [False, True], ids=["deadline", "user stop"])
async def test_a_finished_answer_cut_in_a_wave_line_names_its_transcript(
    done: _Done, user_stop: bool
) -> None:
    """A finished answer a reap owned is cut at 400 in its wave line; the
    line still names result.txt, as an ok line does, so the tail is reachable."""
    slot = _busy_tab(done)
    stopped = make_info(
        "w0",
        batch_id="w9",
        batch_total=2,
        result="FINISHED ANSWER " * 60,
        error="" if user_stop else "reaped after 601s (deadline) — finished its answer",
    )
    stopped.user_stopped = user_stop
    stopped.result_path = "/runs/w0/result.txt"
    stopped._answer_finished = True

    await done.done(stopped)
    await done.done(make_info("w1", batch_id="w9", batch_total=2))

    ((text, _kind, _meta),) = slot.queued
    w0_line = text.split("— `w0`", 1)[1].split("— `w1`", 1)[0]
    assert "→ /runs/w0/result.txt" in w0_line, w0_line


@pytest.mark.asyncio
async def test_a_claimed_answer_whose_kill_was_not_confirmed_names_its_transcript(
    done: _Done,
) -> None:
    """A run failed only on its unconfirmed process stop keeps its answer reachable in a wave."""
    slot = _busy_tab(done)
    claimed = make_info(
        "w0",
        batch_id="w10",
        batch_total=2,
        result="FINISHED ANSWER " * 60,
        error="kill failed: the teardown had not decided its kill 60s after the record",
    )
    claimed.result_path = "/runs/w0/result.txt"
    claimed._ending_claimed = True

    await done.done(claimed)
    await done.done(make_info("w1", batch_id="w10", batch_total=2))

    ((text, _kind, _meta),) = slot.queued
    w0_line = text.split("— `w0`", 1)[1].split("— `w1`", 1)[0]
    assert w0_line.startswith(" failed"), w0_line
    assert "→ /runs/w0/result.txt" in w0_line, w0_line


@pytest.mark.parametrize(
    "error",
    [
        "kill failed: the teardown had not decided its kill 60s after the record; not confirmed",
        "kill failed: CancelledError: the teardown was cancelled before its kill decided",
    ],
    ids=["undecided at the grace", "teardown cancelled"],
)
def test_a_claimed_answer_whose_kill_was_not_confirmed_reaches_the_parent(error: str) -> None:
    """The record reads failed; the completion still carries the whole answer, named complete."""
    info = make_info("a1", result="THE WHOLE ANSWER", error=error)
    info._ending_claimed = True

    report = gw_mod._compose_subagent_completion(info, _flush_only=False)

    assert info.outcome == "failed"
    assert report.status == "failed"
    assert report.detail.startswith(
        "The run's answer is complete; only stopping its process was not confirmed. "
        f"Do NOT re-run it.\n\nError: {error}"
    )
    assert report.detail.endswith("Its answer:\nTHE WHOLE ANSWER")
    assert "THE WHOLE ANSWER" in report.announce


@pytest.mark.asyncio
async def test_a_long_error_never_cuts_the_do_not_rerun_line_from_a_wave(done: _Done) -> None:
    """The wave line's 400-character cut keeps the sentence telling the parent not to re-run."""
    slot = _busy_tab(done)
    claimed = make_info(
        "w0",
        batch_id="w11",
        batch_total=2,
        result="FINISHED ANSWER",
        error="an earlier failure " * 30 + "; kill failed: not confirmed",
    )
    claimed.result_path = "/runs/w0/result.txt"
    claimed._ending_claimed = True

    await done.done(claimed)
    await done.done(make_info("w1", batch_id="w11", batch_total=2))

    ((text, _kind, _meta),) = slot.queued
    w0_line = text.split("— `w0`", 1)[1].split("— `w1`", 1)[0]
    assert "Do NOT re-run it." in w0_line, w0_line


@pytest.mark.asyncio
@pytest.mark.parametrize("memory_mode", ["incognito", "temporary"])
async def test_a_transient_wave_member_carries_its_answer_not_a_missing_file(
    done: _Done, memory_mode: str
) -> None:
    """A run that writes no result.txt names no path in a wave; its kept answer is the line."""
    slot = _busy_tab(done)
    answer = "FINISHED ANSWER " * 60
    claimed = make_info(
        "w0",
        batch_id="w12",
        batch_total=2,
        result=answer,
        error="kill failed: the teardown had not decided its kill 60s after the record",
    )
    claimed.memory_mode = memory_mode
    claimed.result_path = ""
    claimed._ending_claimed = True
    finished = make_info("w1", batch_id="w12", batch_total=2, result="SECOND ANSWER")
    finished.memory_mode = memory_mode
    finished.result_path = ""

    await done.done(claimed)
    await done.done(finished)

    ((text, _kind, _meta),) = slot.queued
    w0_line = text.split("— `w0`", 1)[1].split("— `w1`", 1)[0]
    w1_line = text.split("— `w1`", 1)[1]
    assert "/runs/" not in text, text
    assert answer.strip() in w0_line, w0_line
    assert "SECOND ANSWER" in w1_line, w1_line


@pytest.mark.asyncio
@pytest.mark.parametrize("memory_mode", ["incognito", "temporary"])
async def test_a_held_member_carries_its_own_line_on_its_delivery(
    done: _Done, memory_mode: str
) -> None:
    """The failure notice of a given-up digest names a held member from this line,
    so it carries the partial answer of a run that keeps no result file."""
    _busy_tab(done)
    held = make_info("w0", batch_id="w13", batch_total=2, result="STREAMED SO FAR")
    held.memory_mode = memory_mode
    held.result_path = ""
    held.partial = True
    assert held.outcome == "completed"

    await done.done(held)

    (delivery,) = done.orch._batch_progress["w13"]["held_ok_deliveries"]
    assert delivery.agent_id == "w0"
    assert "STREAMED SO FAR" in delivery.notice_line, delivery.notice_line
    assert "(partial: " in delivery.notice_line, delivery.notice_line


@pytest.mark.asyncio
async def test_a_held_stopped_member_rides_for_the_notice_only(done: _Done) -> None:
    """A stopped member keeps its own tombstone, so its held delivery owes no mark;
    its line rides with the chunk so a give-up notice can still name it."""
    _busy_tab(done)
    held = make_info("w0", batch_id="w14", batch_total=2, result="HALF AN ANSWER")
    held.user_stopped = True
    assert held.outcome == "stopped"

    await done.done(held)

    (delivery,) = done.orch._batch_progress["w14"]["held_ok_deliveries"]
    assert (delivery.agent_id, delivery.notice_only) == ("w0", True)
    assert "HALF AN ANSWER" in delivery.notice_line, delivery.notice_line


@pytest.mark.parametrize("memory_mode", ["incognito", "temporary"])
def test_a_transient_cut_answer_names_no_result_file(memory_mode: str) -> None:
    """A cut answer of a run with no result.txt is delivered as kept, never as a pointer."""
    info = make_info("a1", result="THE KEPT PART")
    info.memory_mode = memory_mode
    info.result_path = ""
    info.result_truncated = True

    report = gw_mod._compose_subagent_completion(info, _flush_only=False)

    assert report.result_path == ""
    assert "/runs/a1" not in report.detail
    assert report.detail == f"THE KEPT PART\n\n{KEPT_ANSWER_CUT_NOTE}"


@pytest.mark.asyncio
async def test_a_transient_cut_answer_is_named_cut_in_a_wave(done: _Done) -> None:
    """A wave line of a run with no transcript says when its answer was cut."""
    slot = _busy_tab(done)
    claimed = make_info(
        "w0", batch_id="w13", batch_total=2, result="HEAD OF A LONGER ANSWER", error="kill failed"
    )
    claimed.memory_mode = "incognito"
    claimed.result_truncated = True
    claimed._ending_claimed = True
    finished = make_info("w1", batch_id="w13", batch_total=2, result="SECOND HEAD")
    finished.memory_mode = "incognito"
    finished.result_truncated = True

    await done.done(claimed)
    await done.done(finished)

    ((text, _kind, _meta),) = slot.queued
    w0_line = text.split("— `w0`", 1)[1].split("— `w1`", 1)[0]
    w1_line = text.split("— `w1`", 1)[1]
    assert KEPT_ANSWER_CUT_NOTE in w0_line, w0_line
    assert KEPT_ANSWER_CUT_NOTE in w1_line, w1_line


def test_an_unclaimed_failure_is_not_called_a_complete_answer() -> None:
    """Control: a run that never claimed its ending gets no 'answer is complete' line."""
    info = make_info(
        "a1",
        result="half an answer",
        error="kill failed: the teardown had not decided its kill 60s after the record",
    )
    info.partial = True

    report = gw_mod._compose_subagent_completion(info, _flush_only=False)

    assert report.status == "failed"
    assert "answer is complete" not in report.detail
    assert "Partial output (the run did NOT finish" in report.detail


def _digest_body(text: str) -> str:
    body = text.split("do NOT re-run completed agents.\n\n", 1)[1]
    return body.removesuffix(f"\n\n{SUBAGENT_FINAL_COMPLETION_NOTE}")


@pytest.mark.asyncio
async def test_digest_size_flushes_transient_answers_before_count(done: _Done) -> None:
    slot = _busy_tab(done)
    answers = [f"ANSWER-{i}-" + chr(ord("a") + i) * 21_000 for i in range(4)]

    for i, answer in enumerate(answers):
        info = make_info(f"w{i}", batch_id="w4", batch_total=len(answers), result=answer)
        info.memory_mode = "incognito"
        info.result_path = ""
        await done.done(info)

    texts = [text for text, _kind, _meta in slot.queued]
    assert len(texts) == 2
    assert texts[0].startswith(f"{gw_mod.SUBAGENT_BATCH_COMPLETION_PREFIX}\nBatch results 1/2")
    assert "All results delivered." not in texts[0]
    assert "All results delivered." in texts[1]
    bodies = [_digest_body(text) for text in texts]
    assert len(bodies[0]) > 60_000
    joined_bodies = "".join(bodies)
    for i, answer in enumerate(answers):
        assert f"`w{i}`" in joined_bodies
        assert answer in joined_bodies


@pytest.mark.asyncio
async def test_one_transient_wave_line_over_digest_cap_arrives_whole(done: _Done) -> None:
    slot = _busy_tab(done)
    answer = "OVERSIZED-ANSWER-" + "x" * 70_000
    first = make_info("w0", batch_id="w14", batch_total=2, result=answer)
    first.memory_mode = "temporary"
    first.result_path = ""
    second = make_info("w1", batch_id="w14", batch_total=2, result="SECOND ANSWER")
    second.memory_mode = "temporary"
    second.result_path = ""

    await done.done(first)
    await done.done(second)

    texts = [text for text, _kind, _meta in slot.queued]
    assert len(texts) == 2
    first_body = _digest_body(texts[0])
    assert len(first_body) > 60_000
    assert answer in first_body
    assert "All results delivered." not in texts[0]
    assert "SECOND ANSWER" in _digest_body(texts[1])
    assert "All results delivered." in texts[1]


@pytest.mark.asyncio
async def test_a_member_whose_count_closes_the_wave_skips_the_membership_lookup(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    lookups: list[str] = []

    async def _pending(_mgr: Any, batch_id: str) -> bool:
        lookups.append(batch_id)
        raise RuntimeError("store unavailable")

    monkeypatch.setattr(gw_mod, "_subagent_batch_pending", _pending)
    slot = _busy_tab(done)

    for i in range(3):
        await done.done(make_info(f"w{i}", batch_id="w5", batch_total=3))

    # A failed lookup counts the wave as still pending: the first two are held.
    assert lookups == ["w5", "w5"]
    ((text, _kind, _meta),) = slot.queued
    assert text.startswith(f"{gw_mod.SUBAGENT_BATCH_COMPLETION_PREFIX}\nBatch results 1/1")
    assert "wave finished: 3 completed · 0 failed · 0 stopped of 3 agents." in text


@pytest.mark.asyncio
async def test_a_failing_in_flight_probe_keeps_the_wave_open(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gw_mod, "_subagent_batch_pending", AsyncMock(return_value=False))
    done.mgr.batch_reports_in_flight = MagicMock(side_effect=RuntimeError("probe"))
    slot = _busy_tab(done)

    await done.done(make_info("w0", batch_id="w6", batch_total=3))

    assert slot.queued == []
    assert done.orch._batch_progress["w6"]["done"] == 1
    done.mgr.finalize_batch.assert_not_called()


@pytest.mark.asyncio
async def test_a_failing_finalize_or_frame_still_delivers_the_closing_digest(
    done: _Done,
) -> None:
    done.mgr.finalize_batch = MagicMock(side_effect=RuntimeError("finalize"))
    done.state.broadcast_ws = MagicMock(side_effect=RuntimeError("socket"))
    slot = _busy_tab(done)

    await done.done(make_info("w0", batch_id="w7", batch_total=2))
    await done.done(make_info("w1", batch_id="w7", batch_total=2))

    ((text, _kind, _meta),) = slot.queued
    assert text.startswith(f"{gw_mod.SUBAGENT_BATCH_COMPLETION_PREFIX}\nBatch results 1/1")
    assert "w7" not in done.orch._batch_progress


@pytest.mark.asyncio
async def test_a_mid_wave_chunk_carries_its_progress_facts(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gw_mod, "SUBAGENT_DIGEST_CHUNK_SIZE", 2)
    slot = _busy_tab(done)

    await done.done(make_info("w0", batch_id="w8", batch_total=3))
    await done.done(make_info("w1", batch_id="w8", batch_total=3))

    ((text, _kind, meta),) = slot.queued
    assert text.startswith(
        f"{gw_mod.SUBAGENT_BATCH_COMPLETION_PREFIX}\nBatch results 1/2 — "
        "2 of 3 delivered, 1 still running.\nThese counts were taken when this digest was "
        "composed; a running agent may have finished since.\nProcess these results now"
    )
    assert meta[gw_mod.SUBAGENT_COMPLETION_META_KEY] == gw_mod.wave_chunk_meta(
        chunk=1, chunks=2, delivered=2, total=3, running=1, credits=0.5
    )
    record = done.orch._batch_progress["w8"]
    assert (record["flushed"], record["ok_lines"], record["held_ok_deliveries"]) == (2, [], [])


@pytest.mark.asyncio
async def test_each_chunk_of_a_multi_chunk_wave_carries_its_own_credit_sum(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reader adds up a wave's completion messages, so each chunk sums its own
    members only, a failed member's credits included."""
    monkeypatch.setattr(gw_mod, "SUBAGENT_DIGEST_CHUNK_SIZE", 2)
    slot = _busy_tab(done)
    first = make_info("w0", batch_id="w11", batch_total=3)
    first.credits = 1.0
    failed = make_info("w1", batch_id="w11", batch_total=3, result="", error="boom")
    failed.credits = 2.0
    last = make_info("w2", batch_id="w11", batch_total=3)
    last.credits = 4.0
    for info in (first, failed, last):
        await done.done(info)

    key = gw_mod.SUBAGENT_COMPLETION_META_KEY
    chunk_one, closing = (meta[key] for _text, _kind, meta in slot.queued)
    assert (chunk_one["final"], chunk_one["credits"]) == (False, 3.0)
    assert (closing["final"], closing["failed"], closing["credits"]) == (True, 1, 4.0)


@pytest.mark.asyncio
async def test_a_forced_flush_chunk_carries_only_held_member_credits(done: _Done) -> None:
    """The synthetic record of a forced flush is not a member: the chunk it
    releases sums the held members, and the closing chunk sums the rest."""
    slot = _busy_tab(done)
    held = make_info("w0", batch_id="w12", batch_total=3)
    held.credits = 1.5
    flush = make_info("flush", batch_id="w12", batch_total=3, task="wave w12", result="")
    flush.credits = 9.0
    flush._digest_flush_only = True
    second = make_info("w1", batch_id="w12", batch_total=3)
    second.credits = 2.0
    third = make_info("w2", batch_id="w12", batch_total=3)
    third.credits = 4.0
    for info in (held, flush, second, third):
        await done.done(info)

    key = gw_mod.SUBAGENT_COMPLETION_META_KEY
    forced, closing = (meta[key] for _text, _kind, meta in slot.queued)
    assert (forced["final"], forced["credits"]) == (False, 1.5)
    assert (closing["final"], closing["credits"]) == (True, 6.0)


@pytest.mark.asyncio
async def test_a_wave_chunk_sums_only_the_members_that_reported_credits(done: _Done) -> None:
    """A member with no reported figure (zero, or not a finite number) adds
    nothing and does not erase what its siblings reported."""
    slot = _busy_tab(done)
    for agent_id, credits in (("w0", float("nan")), ("w1", 0.0), ("w2", 2.0)):
        info = make_info(agent_id, batch_id="w13", batch_total=3)
        info.credits = credits
        await done.done(info)

    ((_text, _kind, meta),) = slot.queued
    assert meta[gw_mod.SUBAGENT_COMPLETION_META_KEY]["credits"] == 2.0


@pytest.mark.asyncio
async def test_a_flush_only_record_on_a_one_member_wave_routes_nothing(done: _Done) -> None:
    slot = _busy_tab(done)
    done.orch._batch_progress["w9"] = _wave_record(1, done=1)
    info = make_info("flush", batch_id="w9", batch_total=1, result="")
    info._digest_flush_only = True

    await done.done(info)

    assert slot.queued == [] and done.chats == [] and done.notices() == []
    assert done.orch._batch_progress["w9"]["done"] == 1


@pytest.mark.asyncio
async def test_a_forced_flush_into_a_closed_tab_titles_the_wave_partial(
    done: _Done,
) -> None:
    done.orch._batch_progress["w10"] = _wave_record(3, done=1, ok=1, ok_lines=["— `w0` ✅ held"])
    info = make_info("flush", batch_id="w10", batch_total=3, task="wave w10", result="")
    info._digest_flush_only = True

    await done.done(info)

    ((args, kwargs),) = done.notices()
    assert args == ("subagent", "Wave results (partial)", "wave w10")
    assert kwargs == {"meta": {"slot": "main"}}
    assert done.orch._batch_progress["w10"]["flushed"] == 1
    assert done.frames("subagent_status") == []
