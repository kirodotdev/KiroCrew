"""What ``accept_eval settle=true`` may write, and what it says when it cannot tell.

A settle's verdict and close carry the report they were judged for, a write whose
reply was lost is resent under one request id and otherwise reported as unknown, a
pull request with no repo is refused on a shared backend, a code channel's settle is
refused out loud, and repeated calls reach every judged item.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from typing import Any

import pytest
from test_conductor_control_plane import (  # noqa: F401 - the autouse fixtures ride along
    _done_items,
    _lifted,
    _settle_board,
    _through_the_routes,
)
from test_work_ledger_tools import (  # noqa: F401 - the autouse fixtures ride along
    CONDUCTOR_A,
    _clean_slots,
    _isolated_home,
    _open_route,
)

from kiro_crew import mcp_work, mcp_work_eval, mcp_work_once
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.mcp_shared_calls import drive_deferred
from kiro_crew.testing.clock import ManualClock

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _during_the_check(monkeypatch, act) -> None:
    """Run *act* while the evaluator measures an item, after its answer is known."""
    real = mcp_work_eval.evaluate_with

    def _with(script):
        one = real(script)

        def _evaluate(entry):
            result = one(entry)
            act()
            return result

        return _evaluate

    monkeypatch.setattr(mcp_work_eval, "evaluate_with", _with)


# -- the report the verdict is for --


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", [0, 1])
@pytest.mark.parametrize("status", ["progress", "blocked"])
async def test_a_done_withdrawn_during_the_check_gets_no_verdict_and_stays_open(
    tmp_path, monkeypatch, status, failing
):
    (item_id,) = _done_items(CONDUCTOR_A, tmp_path, 1, failing=failing)
    _during_the_check(
        monkeypatch,
        lambda: wl.apply_worker_report(CONDUCTOR_A, item_id, status=status, summary="not yet"),
    )
    settle = _through_the_routes(monkeypatch, asyncio.get_running_loop())
    doc = json.loads(await asyncio.to_thread(settle, CONDUCTOR_A))
    item = wl.read_work_item(CONDUCTOR_A, item_id)
    assert (item.state, item.verdict, item.fails) == ("open", None, 0), doc
    assert [(f["id"], f["action"]) for f in doc["write_failed"]] == [(item_id, "verdict")]
    assert "reported again" in doc["write_failed"][0]["error"]


@pytest.mark.asyncio
async def test_a_done_withdrawn_between_the_verdict_and_the_close_stays_open(tmp_path, monkeypatch):
    (item_id,) = _done_items(CONDUCTOR_A, tmp_path, 1)
    settle = _through_the_routes(monkeypatch, asyncio.get_running_loop())
    write = routes._write

    def _write(key, action, cleaned):
        if action == "close":
            wl.apply_worker_report(CONDUCTOR_A, item_id, status="progress", summary="wait")
        return write(key, action, cleaned)

    monkeypatch.setattr(routes, "_write", _write)
    doc = json.loads(await asyncio.to_thread(settle, CONDUCTOR_A))
    assert wl.read_work_item(CONDUCTOR_A, item_id).state == "open"
    assert [(f["id"], f["action"]) for f in doc["write_failed"]] == [(item_id, "close")]


@pytest.mark.asyncio
async def test_a_newer_done_is_not_settled_by_the_check_of_the_older_one(tmp_path, monkeypatch):
    (item_id,) = _done_items(CONDUCTOR_A, tmp_path, 1)

    def _again() -> None:
        with monkeypatch.context() as m:
            m.setattr(wl, "_now_iso", lambda: "2031-01-01T00:00:00+00:00")
            wl.apply_worker_report(CONDUCTOR_A, item_id, status="done", summary="redone")

    _during_the_check(monkeypatch, _again)
    settle = _through_the_routes(monkeypatch, asyncio.get_running_loop())
    await asyncio.to_thread(settle, CONDUCTOR_A)
    item = wl.read_work_item(CONDUCTOR_A, item_id)
    assert (item.state, item.verdict) == ("open", None)


# -- a lost reply --


def _ledger_call(monkeypatch, tmp_path, post) -> dict[str, Any]:
    clock = ManualClock()
    clock.install(monkeypatch, mcp_work_once)
    clock.install(monkeypatch, mcp_work_eval)
    monkeypatch.setattr(mcp_work, "_post", post)
    board = _settle_board(tmp_path, n=1)
    call = mcp_work_eval.ledger_eval({"settle": True}, board, CONDUCTOR_A)
    return json.loads(drive_deferred(call))


def test_a_settle_write_whose_reply_is_lost_is_resent_under_its_own_id(monkeypatch, tmp_path):
    sent: list[dict[str, Any]] = []

    def _post(_path, body, **_kw):
        sent.append(body)
        if body["request_attempt"] == 0:
            return {"error": "timed out", "transport_error": True}
        return {
            "ok": True,
            "refused": [],
            "request_id": body["request_id"],
            "replay": "replayed",
            "replay_attempt": 0,
        }

    doc = _ledger_call(monkeypatch, tmp_path, _post)
    assert doc["settled"] == {"accepted": 1}, doc
    assert [(b["action"], b["request_attempt"]) for b in sent] == [("settle", 0), ("settle", 1)]
    assert len({b["request_id"] for b in sent}) == 1


@pytest.mark.parametrize("answered", ["never", "as a new write"])
def test_a_write_that_cannot_be_confirmed_is_unknown_not_failed(monkeypatch, tmp_path, answered):
    """A resend the gateway ran again finds the item as the first post left it, so its
    refusal says as little as silence."""
    again = {"item_id": "it_00000000", "action": "verdict", "code": "item_closed", "error": "no"}

    def _post(_path, body, **_kw):
        if answered == "never" or body["request_attempt"] == 0:
            return {"error": "timed out", "transport_error": True}
        return {"ok": True, "refused": [again]}

    doc = _ledger_call(monkeypatch, tmp_path, _post)
    asked = "settle" if answered == "never" else "verdict"
    assert [(u["id"], u["action"]) for u in doc["write_unknown"]] == [("it_00000000", asked)]
    assert "may have landed" in doc["write_unknown_why"]
    # Nothing says the item is still open: it may be closed.
    assert "write_failed" not in doc and doc["not_settled"] == [] and doc["settled"] == {}


# -- a bar that leans on a working directory --


@pytest.mark.parametrize("repo", [{}, {"repo": ""}, {"repo": None}])
def test_a_pull_request_with_no_repo_is_refused_before_gh_runs(monkeypatch, repo):
    script = mcp_work._skill_script("accept_eval")
    monkeypatch.setattr(script, "_exec", lambda argv, cwd=None: pytest.fail(f"ran {argv}"))
    bar = {"kind": "pr_checks", "pr": 7, **repo}
    doc = json.loads(mcp_work._accept_eval({"items": [{"id": "it_1", "accept": bar}]}))
    assert [(r["id"], r["verdict"]) for r in doc["results"]] == [("it_1", "refused")]
    assert "repo" in doc["results"][0]["evidence"]


def test_a_pull_request_that_names_its_repo_is_checked():
    bar = {"kind": "pr_checks", "pr": 7, "repo": "o/n"}
    item = {"id": "it_1", "accept": bar}
    assert mcp_work._screen_file_item(item) == (item, None)


# -- a code channel --


def test_a_code_channels_settle_is_refused_and_evaluates_nothing(monkeypatch):
    reads: list[str] = []

    def _get(path, **_kw):
        reads.append(path)
        return {"published_fields_only": True, "items": [{"item_id": "it_1", "state": "done"}]}

    monkeypatch.setattr(mcp_work, "_strict_caller", lambda: (CONDUCTOR_A, ""))
    monkeypatch.setattr(mcp_work, "_get", _get)
    answer = mcp_work._call_tool_inner("accept_eval", {"settle": True, "close_workers": True})
    assert isinstance(answer, str) and answer.startswith("Error: settle is not available")
    assert "work_ledger_record" in answer
    assert not [path for path in reads if "accept-eval" in path]


# -- repeated calls --


def test_repeated_calls_reach_an_item_behind_checks_that_stay_pending(tmp_path):
    """Four pending PRs fill a call; the last one turned green. The judged items take the
    order *shuffle* gives them, so a later call examines it."""
    board = _settle_board(tmp_path, n=5)
    for row in board["items"]:
        row["verdict"] = "pending"
    green = board["items"][-1]["item_id"]
    now = [0.0]
    turn = [0]

    def _evaluate(entry):
        now[0] += mcp_work_eval.CALL_BUDGET_SECS / 2
        verdict = "pass" if entry["id"] == green else "pending"
        return {"id": entry["id"], "verdict": verdict, "evidence": ""}

    def _rotate(entries: list[Any]) -> None:
        by = turn[0] * 2 % len(entries)
        entries[:] = entries[by:] + entries[:by]

    settled: list[dict[str, int]] = []
    for turn[0] in range(3):
        call = mcp_work_eval.LedgerEval(
            board,
            None,
            screen=lambda entry: (entry, None),
            evaluate_one=_evaluate,
            finish=lambda doc, whole: json.dumps(doc),
            settle=True,
            record=lambda body: {"ok": True},
            render=lambda doc: json.dumps(doc),
            clock=lambda: now[0],
            shuffle=_rotate,
        )
        answer = json.loads(drive_deferred(call))
        settled.append(answer["settled"])
        if answer["left"]:
            assert "item_id=<id>" in answer["not_evaluated_why"]
    assert settled[-1].get("accepted") == 1, settled


def test_the_items_with_no_verdict_yet_keep_ledger_order_ahead_of_the_judged(tmp_path):
    board = _settle_board(tmp_path, n=4)
    board["items"][0]["verdict"] = board["items"][2]["verdict"] = "pending"
    seen: list[str] = []
    call = mcp_work_eval.LedgerEval(
        board,
        None,
        screen=lambda entry: (entry, None),
        evaluate_one=lambda e: seen.append(e["id"]) or {"id": e["id"], "verdict": "pending"},
        finish=lambda doc, whole: json.dumps(doc),
        shuffle=lambda entries: entries.reverse(),
    )
    drive_deferred(call)
    assert seen == ["it_00000001", "it_00000003", "it_00000002", "it_00000000"]


# -- a check that outlasts the call --


class _SlowScript:
    """An evaluator whose one subprocess takes *secs* of *clock* for each item in *slow*."""

    def __init__(self, clock: ManualClock, slow: set[str], secs: float) -> None:
        self.clock, self.slow, self.secs = clock, slow, secs
        self.timeouts: list[float] = []
        self.shipped = mcp_work._skill_script("accept_eval").TIMEOUT_SECS

    def _run_bounded(self, args: Any, **kwargs: Any) -> None:
        self.timeouts.append(kwargs["timeout"])
        took = self.secs if args[0] in self.slow else 1.0
        self.clock.advance(min(took, kwargs["timeout"]))
        if took > kwargs["timeout"]:
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    def evaluate_document(self, doc: dict[str, Any]) -> tuple[dict[str, Any], int]:
        item_id = doc["items"][0]["id"]
        try:
            self._run_bounded([item_id], timeout=self.shipped)  # flake-ok: a fake clock
        except subprocess.TimeoutExpired:
            return {"results": [{"id": item_id, "verdict": "error", "evidence": "300s"}]}, 0
        return {"results": [{"id": item_id, "verdict": "pass", "evidence": "ok"}]}, 0


def _slow_call(monkeypatch, tmp_path, slow: set[str], secs: float = 1000.0):
    clock = ManualClock()
    clock.install(monkeypatch, mcp_work_eval)
    script = _SlowScript(clock, slow, secs)
    wrote: list[dict[str, Any]] = []
    call = mcp_work_eval.LedgerEval(
        _settle_board(tmp_path, n=3),
        None,
        screen=lambda entry: (entry, None),
        evaluate_one=mcp_work_eval.evaluate_with(mcp_work_eval.bounded(script)),
        finish=lambda doc, whole: json.dumps(doc),
        settle=True,
        record=lambda body: wrote.extend(body["items"]) or {"ok": True},
        render=lambda doc: json.dumps(doc),
        clock=clock.monotonic,
    )
    start = clock.monotonic()
    answer = json.loads(drive_deferred(call))
    assert clock.monotonic() - start <= mcp_work_eval.CHECKS_END_SECS
    return answer, [(row["item_id"], row["verdict"]) for row in wrote], script


def test_a_check_the_call_has_no_time_for_is_left_with_no_verdict(monkeypatch, tmp_path):
    answer, wrote, script = _slow_call(monkeypatch, tmp_path, {"it_00000001"})
    assert wrote == [("it_00000000", "pass")]
    assert answer["not_evaluated"] == ["it_00000001", "it_00000002"]
    assert answer["evaluated"] == 1
    assert script.timeouts[-1] == mcp_work_eval.CHECKS_END_SECS - 1.0


def test_a_check_that_outlasts_a_whole_call_is_recorded_as_an_error(monkeypatch, tmp_path):
    """Left with no verdict it would be first again, and hold every later call."""
    answer, wrote, _script = _slow_call(monkeypatch, tmp_path, {"it_00000000"})
    assert wrote == [("it_00000000", "error")]
    assert answer["settled"] == {"error": 1} and answer["left"] == 2
    assert "240s" in answer["not_settled"][0]["evidence"]


def test_outside_a_ledger_call_the_evaluator_keeps_its_own_timeout():
    script = _SlowScript(ManualClock(), set(), 0.0)
    assert mcp_work_eval.bounded(mcp_work_eval.bounded(script)) is script
    script.evaluate_document({"items": [{"id": "x"}]})
    assert script.timeouts == [script.shipped]


def test_the_shipped_evaluator_runs_every_command_through_the_bounded_seam(monkeypatch):
    script = mcp_work_eval.bounded(mcp_work._skill_script("accept_eval"))
    limit = mcp_work_eval._CheckLimit(0.0)
    previous = mcp_work_eval._CHECK_LIMIT.get()
    mcp_work_eval._CHECK_LIMIT.set(limit)
    try:
        problem, proc = script._exec(["gh", "pr", "view", "1"])
    finally:
        mcp_work_eval._CHECK_LIMIT.set(previous)
    assert proc is None and problem[0] == "error" and limit.cut


# -- the lists that name what was left out --


@pytest.mark.parametrize("answers", [0, 5])
def test_a_reply_for_thousands_of_placeholder_bars_fits_and_keeps_the_answers(answers):
    skipped = [
        {"id": f"it_{n:08x}", "why": "not concrete", "acceptance": {"kind": "pr_checks"}}
        for n in range(2000)
    ]
    results = [{"id": f"it_f{n:07x}", "verdict": "pass", "evidence": "ok"} for n in range(answers)]
    doc = {"results": results, "skipped": skipped}
    text = mcp_work._fit_answers(doc, 29_000)
    assert len(text) <= 29_000
    out = json.loads(text)
    assert len(out["results"]) == answers and "omitted" not in out
    named = len(out["elided_acceptance_for"])
    assert out["elided_acceptance_for_omitted"] == 2000 - named


def test_the_ids_of_cut_answers_are_cut_and_counted_last():
    results = [{"id": f"it_{n:08x}", "verdict": "pass", "evidence": "e" * 50} for n in range(3000)]
    for fit in (
        lambda: mcp_work._fit_answers({"results": list(results)}, 29_000),
        lambda: mcp_work_eval.fit_settle({"not_settled": list(results)}, mcp_work._render, 29_000),
    ):
        text = fit()
        assert len(text) <= 29_000
        out = json.loads(text)
        kept = len(out.get("results", out.get("not_settled")))
        assert kept + len(out["omitted"]) + out["omitted_omitted"] == 3000


# -- the count a settle answers with --


@pytest.mark.asyncio
async def test_a_settled_fail_is_answered_with_the_count_now_on_the_ledger(tmp_path, monkeypatch):
    (item_id,) = _done_items(CONDUCTOR_A, tmp_path, 1, failing=1)
    settle = _through_the_routes(monkeypatch, asyncio.get_running_loop())
    for count in (1, 2):
        doc = json.loads(await asyncio.to_thread(settle, CONDUCTOR_A))
        assert doc["not_settled"][0]["fails"] == count, doc
        assert wl.read_work_item(CONDUCTOR_A, item_id).fails == count
        wl.apply_worker_report(CONDUCTOR_A, item_id, status="done", summary="again")


def test_a_fail_that_was_not_written_is_answered_with_the_count_before_it(tmp_path):
    board = _settle_board(tmp_path, n=1)
    call = mcp_work_eval.LedgerEval(
        board,
        None,
        screen=lambda entry: (entry, None),
        evaluate_one=lambda entry: {"id": entry["id"], "verdict": "fail", "evidence": "no"},
        finish=lambda doc, whole: json.dumps(doc),
        settle=True,
        record=lambda body: {"error": "refused"},
        render=lambda doc: json.dumps(doc),
    )
    assert json.loads(drive_deferred(call))["not_settled"][0]["fails"] == 0


# -- a cancel while a check runs --


@pytest.mark.parametrize("secs", [0.0, 3.0], ids=["a file check", "a gh check"])
@pytest.mark.parametrize("cancelled", [True, False])
def test_what_the_checks_found_is_written_only_in_the_next_step(tmp_path, cancelled, secs):
    """The dispatcher acts on a cancel between steps, and steps a cancelled call no more:
    a conductor stopped while its checks run settles nothing."""
    now = [0.0]
    wrote: list[str] = []

    def _evaluate(entry):
        now[0] += secs
        return {"id": entry["id"], "verdict": "pass", "evidence": "ok"}

    call = mcp_work_eval.LedgerEval(
        _settle_board(tmp_path, n=1),
        None,
        screen=lambda entry: (entry, None),
        evaluate_one=_evaluate,
        finish=lambda doc, whole: json.dumps(doc),
        settle=True,
        close_workers=True,
        record=lambda body: wrote.append(body["action"]) or {"ok": True},
        render=lambda doc: json.dumps(doc),
        clock=lambda: now[0],
    )
    assert call.step() is None and wrote == []
    if cancelled:
        return
    answer = json.loads(drive_deferred(call))
    assert wrote == ["settle"] and answer["settled"] == {"accepted": 1}


def test_the_last_check_a_call_had_time_for_is_still_settled(tmp_path):
    now = [0.0]
    wrote: list[str] = []

    def _evaluate(entry):
        now[0] += mcp_work_eval.CALL_BUDGET_SECS
        return {"id": entry["id"], "verdict": "pass", "evidence": "ok"}

    call = mcp_work_eval.LedgerEval(
        _settle_board(tmp_path, n=2),
        None,
        screen=lambda entry: (entry, None),
        evaluate_one=_evaluate,
        finish=lambda doc, whole: json.dumps(doc),
        settle=True,
        record=lambda body: wrote.extend(r["item_id"] for r in body["items"]) or {"ok": True},
        render=lambda doc: json.dumps(doc),
        clock=lambda: now[0],
    )
    answer = json.loads(drive_deferred(call))
    assert wrote == ["it_00000000"] and answer["settled"] == {"accepted": 1}
    assert answer["not_evaluated"] == ["it_00000001"]


def test_more_verdicts_than_one_write_takes_go_in_several(monkeypatch, tmp_path):
    """The board's lock is held for one write, so a write's rows are counted."""
    monkeypatch.setattr(mcp_work_eval, "SETTLE_ROWS", 3)
    wrote: list[list[str]] = []
    call = mcp_work_eval.LedgerEval(
        _settle_board(tmp_path, n=7),
        None,
        screen=lambda entry: (entry, None),
        evaluate_one=lambda e: {"id": e["id"], "verdict": "pass", "evidence": ""},
        finish=lambda doc, whole: json.dumps(doc),
        settle=True,
        record=lambda body: wrote.append([r["item_id"] for r in body["items"]]) or {"ok": True},
        render=lambda doc: json.dumps(doc),
    )
    answer = json.loads(drive_deferred(call))
    assert [len(rows) for rows in wrote] == [3, 3, 1]
    assert len({item_id for rows in wrote for item_id in rows}) == 7
    assert answer["settled"] == {"accepted": 7} and answer["left"] == 0


def test_an_item_that_stays_pending_is_counted_and_not_written_again(tmp_path):
    """Its check is still running: another verdict would only add an event to its log."""
    board = _settle_board(tmp_path, n=2)
    board["items"][0]["verdict"] = "pending"
    wrote: list[tuple[str, str]] = []
    call = mcp_work_eval.LedgerEval(
        board,
        None,
        screen=lambda entry: (entry, None),
        evaluate_one=lambda e: {"id": e["id"], "verdict": "pending", "evidence": ""},
        finish=lambda doc, whole: json.dumps(doc),
        settle=True,
        record=lambda body: wrote.extend((r["item_id"], r["verdict"]) for r in body["items"])
        or {"ok": True},
        render=lambda doc: json.dumps(doc),
    )
    answer = json.loads(drive_deferred(call))
    assert wrote == [("it_00000001", "pending")] and answer["settled"] == {"pending": 2}


@pytest.mark.asyncio
async def test_an_item_that_waits_for_a_person_is_not_written_by_a_settle(tmp_path, monkeypatch):
    ids = _done_items(CONDUCTOR_A, tmp_path, 2)
    wl.apply_acceptance_update(CONDUCTOR_A, ids[0], acceptance={"kind": "human_approval"})
    before = wl.read_work_item(CONDUCTOR_A, ids[0])
    settle = _through_the_routes(monkeypatch, asyncio.get_running_loop())
    doc = json.loads(await asyncio.to_thread(settle, CONDUCTOR_A))
    assert doc["settled"] == {"accepted": 1}, doc
    assert [row["id"] for row in doc["skipped"]] == [ids[0]]
    assert wl.read_work_item(CONDUCTOR_A, ids[0]) == before and before.verdict is None
    assert wl.read_work_item(CONDUCTOR_A, ids[1]).state == "accepted"


@pytest.mark.parametrize("closing", [0, 2])
def test_the_chats_that_close_by_themselves_are_counted_and_not_named(tmp_path, closing):
    """Named, the conductor would close them, and cut their workers' last words."""
    call = mcp_work_eval.LedgerEval(
        _settle_board(tmp_path, n=2),
        None,
        screen=lambda entry: (entry, None),
        evaluate_one=lambda e: {"id": e["id"], "verdict": "pass", "evidence": ""},
        finish=lambda doc, whole: json.dumps(doc),
        settle=True,
        close_workers=True,
        record=lambda body: {"ok": True, "refused": [], "worker_closing": closing},
        render=lambda doc: json.dumps(doc),
    )
    answer = json.loads(drive_deferred(call))
    assert answer["settled"] == {"accepted": 2} and "worker_open" not in answer
    assert answer.get("worker_closing", 0) == closing
    why = answer.get("worker_closing_why", "")
    assert ("closes by itself" in why and "unless the user talks there" in why) is bool(closing)


def test_a_worker_chat_that_has_to_stay_open_is_not_named_for_closing(tmp_path):
    """The user is talking there, and ``session_close`` would be refused for that too."""
    rows = [
        {"id": f"it_0000000{n}", "worker_session_key": f"w{n}", "code": "person_message_open"}
        for n in range(2)
    ]
    call = mcp_work_eval.LedgerEval(
        _settle_board(tmp_path, n=2),
        None,
        screen=lambda entry: (entry, None),
        evaluate_one=lambda e: {"id": e["id"], "verdict": "pass", "evidence": ""},
        finish=lambda doc, whole: json.dumps(doc),
        settle=True,
        close_workers=True,
        record=lambda body: {"ok": True, "worker_open": rows},
        render=lambda doc: json.dumps(doc),
    )
    answer = json.loads(drive_deferred(call))
    assert answer["worker_open"] == rows
    why = answer["worker_open_why"]
    assert "do not stop it" in why and "tell the user" in why and "session_close" not in why
