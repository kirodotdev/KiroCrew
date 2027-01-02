"""``accept_eval`` over the caller's own ledger, run in steps, and its ``settle`` form.

The shared ``kirocrew-work`` backend runs one tool call at a time for every conductor
and every worker, and a check can take minutes (``accept_eval.py`` gives each
subprocess 300 s). Evaluated in one blocking call, a board's checks held every
worker's ``work_report`` and every other conductor behind them. So a ledger-fed
evaluation is a :class:`~kiro_crew.mcp_shared_calls.DeferredTool`: the worker thread
is freed at once and the items are evaluated a few at a time on the step pool.

``settle=true`` also writes what the evaluator answered, as the caller, through the
record route ``work_ledger_record`` uses: a ``pass`` is recorded and the item closed
``accepted``, any other verdict is recorded (a ``fail`` counts one more in ``fails``).
The checks run first and their verdicts go in one write (:data:`SETTLE_ROWS`), because
each write waits for the board's lock behind every worker's report. The verdict is the
evaluator's alone: nothing the model or a worker wrote reaches it. The reply then counts
the outcomes and lists only the items that did not close, so its size follows what needs
the conductor, not the board.
"""

from __future__ import annotations

import contextvars
import functools
import json
import os
import random
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from kiro_crew import mcp_work_once, work_verify
from kiro_crew.ledger_writes_fabric import report_identity
from kiro_crew.mcp_reply_limit import length
from kiro_crew.mcp_shared_calls import DeferredTool

#: Wall time one step spends evaluating before it yields (at least one item each).
STEP_SLICE_SECS = 5.0

#: Wall time one call spends evaluating in all. Past it the call answers with what it
#: has, how many it did not reach (``left``) and the first of them
#: (``not_evaluated``). Well inside the ~300 s a caller waits for a tool call: a
#: settle of 1000 done items that ran past it answered "fetch failed" four times
#: while the server went on settling.
CALL_BUDGET_SECS = 120.0

#: Most verdicts one write settles. The gateway holds the board's lock for all of them,
#: about two seconds for this many, and every worker's report on that board waits for it.
SETTLE_ROWS = 200

#: When, from the call's start, the checks of its last item are ended. With the write that
#: follows (:data:`ROUTE_TIMEOUT_SECS`) the call still answers inside that ~300 s wait, so
#: no verdict is written for a caller that has stopped listening.
CHECKS_END_SECS = 240.0

#: How many of the items a call did not reach it names; ``left`` counts them all.
NOT_EVALUATED_NAMED = 50

#: A ``not_settled`` row's evidence is cut to this many characters.
EVIDENCE_CHARS = 400


class LedgerEval(DeferredTool):
    """Evaluate the ``done`` items of a ledger read, a slice per step.

    *board* is the caller's own read (rows without event tails, plus the whole board's
    ``accept_batch``). *evaluate_one* evaluates one ``accept_batch`` entry and returns
    its ``{id, verdict, evidence}``; *finish* renders the plain (non-settle) document
    exactly as the one-call evaluator did; *record* posts one body to the record route as the caller;
    *render* renders a settle reply under the read budget.
    """

    phase = "evaluating"

    def __init__(
        self,
        board: dict[str, Any],
        item_id: str | None,
        *,
        screen: Callable[[Any], tuple[Any, dict[str, str] | None]],
        evaluate_one: Callable[[dict[str, Any]], dict[str, Any]],
        finish: Callable[[dict[str, Any], dict[str, Any]], str],
        settle: bool = False,
        close_workers: bool = False,
        record: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        render: Callable[[dict[str, Any]], str] | None = None,
        reported_since_fail: Callable[[str], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
        shuffle: Callable[[list[Any]], None] = random.shuffle,
    ) -> None:
        self._board = board
        self._clock = clock
        self._started = clock()
        entries, self._skipped = work_verify.select_done(board, item_id)
        self._rows = {
            str(row.get("item_id")): row
            for row in board.get("items") or []
            if isinstance(row, dict)
        }
        # Already-judged items (pending, a recorded fail that costs a hold read, a
        # refusal waiting will not change, or an error such as a check that timed out)
        # go last: first every call, their checks would hold the budget each time and
        # starve the items behind them. A recorded pass the close did not follow stays
        # in ledger order, as does an item with no verdict yet. The judged ones go in a
        # new order each call: one that stays pending leaves its row as it was, so in
        # ledger order a repeated call would spend its budget on the same few each time
        # and never reach a later one that has turned green.
        fresh: list[Any] = []
        judged: list[Any] = []
        for e in entries:
            row = self._rows.get(str(e.get("id", "")), {}) if isinstance(e, dict) else {}
            again = row.get("verdict") in ("pending", "fail", "refused", "error")
            (judged if again else fresh).append(e)
        shuffle(judged)
        entries = [*fresh, *judged]
        # Each entry beside its screened form: the evaluator judges the screened one, and
        # settle names the bar as stored, which the screen may have rewritten.
        self._queue: list[tuple[Any, dict[str, str] | None, Any]] = [
            (*screen(e), e) for e in entries
        ]
        self._results: list[dict[str, Any]] = []
        self._evaluate_one = evaluate_one
        self._finish = finish
        self._settle = settle
        self._close_workers = close_workers
        self._record = record
        self._render = render
        self._reported_since_fail = reported_since_fail
        #: What the checks found and no write has settled yet, each beside its stored entry.
        self._found: list[tuple[dict[str, Any], Any]] = []
        #: Whether this call checks no further item.
        self._over = False
        self._outcomes: dict[str, int] = {}
        self._write_failures: list[dict[str, str]] = []
        self._writes_unknown: list[dict[str, str]] = []
        self._workers_open: list[dict[str, str]] = []
        self._workers_closing = 0

    def due_at(self) -> float:
        return 0.0

    def step(self) -> str | None:
        """One slice of checks, or the write of what they found. Never both: a cancel is
        acted on between steps, so a call stopped during its checks writes nothing."""
        if self._found and (self._over or len(self._found) >= SETTLE_ROWS):
            self._settle_found()
        else:
            self._check_some()
        if not self._queue or self._clock() - self._started >= CALL_BUDGET_SECS:
            self._over = True
        return self._answer() if self._over and not self._found else None

    def _check_some(self) -> None:
        """Check items until the step's slice, the call's budget or a full write ends it."""
        ends = min(self._clock() + STEP_SLICE_SECS, self._started + CALL_BUDGET_SECS)
        while self._queue and len(self._found) < SETTLE_ROWS:
            item, refused, stored = self._queue.pop(0)
            # A held item costs a read too, so it meets the same slice and budget.
            if not (self._settle and self._held(stored)):
                result = refused if refused is not None else self._measure(item)
                if result is None:
                    # Cut short by the time earlier items took: no verdict on it, and it is
                    # the first of its kind the next call takes.
                    self._queue.insert(0, (item, refused, stored))
                    self._over = True
                    return
                self._results.append(result)
                if self._settle:
                    self._found.append((result, stored))
            if self._clock() >= ends:
                return

    def _measure(self, item: Any) -> dict[str, Any] | None:
        """*item*'s answer, or ``None`` when :data:`CHECKS_END_SECS` ended its check and it
        did not have the call to itself. One that had is an ``error``: another call would
        end the same way, and the recorded verdict puts it behind the items not judged."""
        alone = not self._results
        limit = _CheckLimit(self._started + CHECKS_END_SECS - self._clock())
        token = _CHECK_LIMIT.set(limit)
        try:
            result = self._evaluate_one(item)
        finally:
            _CHECK_LIMIT.reset(token)
        if not limit.cut:
            return result
        if not alone:
            return None
        why = f"its check did not end in the {CHECKS_END_SECS:.0f}s one call has"
        return {"id": str(item.get("id", "")), "verdict": "error", "evidence": why}

    # -- settle ---------------------------------------------------------------

    def _held(self, item: dict[str, Any]) -> bool:
        """Whether settle leaves *item* alone: ruled ``fail`` and not reported since.

        A ``fail`` leaves the item open and hands it back, and the worker's status stays
        ``done`` until it reports again; judging it again before that would count the
        same failure twice. Read from the item's own events, once per such item.
        """
        item_id = str(item.get("id", ""))
        row = self._rows.get(item_id, {})
        if row.get("verdict") != "fail" or self._reported_since_fail is None:
            return False
        if self._reported_since_fail(item_id):
            return False
        self._skipped.append(
            {"id": item_id, "why": "ruled fail and not reported done since; the worker has it"}
        )
        return True

    def _settle_found(self) -> None:
        """Write every verdict found, in one post, and take in the answer each row got."""
        found, self._found = self._found, []
        rows = [row for result, stored in found if (row := self._row(result, stored))]
        if not rows:
            return
        body: dict[str, Any] = {"action": "settle", "items": rows}
        if self._close_workers:
            body["close_workers"] = True
        assert self._record is not None
        resp = self._record(body)
        if resp.get("error"):  # of the whole write: each row shares it
            refused = {row["item_id"]: {"action": "settle", **resp} for row in rows}
        else:
            refused = {str(no.get("item_id")): no for no in resp.get("refused") or []}
        # A lost reply says nothing about the write: the items may be closed by now. Nor
        # does a refusal of a resend the gateway ran as a new write.
        lost = bool(resp.get("transport_error") or resp.get("resent_unprotected"))
        for row in rows:
            item_id, verdict = row["item_id"], row["verdict"]
            no = refused.get(item_id)
            if no is not None:
                (self._writes_unknown if lost else self._write_failures).append(
                    {
                        "id": item_id,
                        "action": str(no.get("action")),
                        "error": str(no.get("error"))[:300],
                    }
                )
                continue
            if verdict == "fail":  # the reply names the count now on the ledger
                self._rows.get(item_id, {})["fails"] = row["fails"]
            outcome = "accepted" if verdict == "pass" else verdict
            self._outcomes[outcome] = self._outcomes.get(outcome, 0) + 1
        self._workers_closing += int(resp.get("worker_closing") or 0)
        self._workers_open += resp.get("worker_open") or []

    def _row(self, result: dict[str, Any], stored: Any) -> dict[str, Any] | None:
        """The write's row for one *result*, or ``None`` when its item holds it already."""
        item_id = str(result.get("id") or "")
        verdict = str(result.get("verdict") or "error")
        held = self._rows.get(item_id, {})
        if verdict == "pending" and held.get("verdict") == "pending":
            # Already pending: writing it again would only append an event.
            self._outcomes["pending"] = self._outcomes.get("pending", 0) + 1
            return None
        row: dict[str, Any] = {"item_id": item_id, "verdict": verdict}
        # It names the bar that was evaluated, as stored, and the ``done`` report it was
        # evaluated for: the ledger refuses it once the item holds another of either, so a
        # result never lands on a bar it did not measure or closes an item whose worker
        # has since said it is not done.
        bar = stored.get("accept") if isinstance(stored, dict) else None
        if isinstance(bar, dict):
            row["acceptance"] = bar
        if held.get("last_report_at"):
            row[JUDGED_REPORT_FIELD] = report_identity(held)
        if verdict == "fail":
            fails = held.get("fails")
            row["fails"] = (fails if isinstance(fails, int) else 0) + 1
        return row

    # -- the answer -----------------------------------------------------------

    def _left(self) -> list[str]:
        return [str((item or refused or {}).get("id", "")) for item, refused, _ in self._queue]

    def _answer(self) -> str:
        left = self._left()
        if not self._settle:
            document: dict[str, Any] = {"results": list(self._results)}
            if self._skipped:
                document["skipped"] = list(self._skipped)
            document["left"] = len(left)
            if left:
                document["not_evaluated"] = left[:NOT_EVALUATED_NAMED]
                document["not_evaluated_why"] = (
                    "the call reached its time budget; call accept_eval with item_id=<id> for "
                    "each of these (without it the call starts at the first item again)"
                )
            return self._finish(document, self._board)
        facts = work_verify.row_facts(self._board)
        rows: list[dict[str, Any]] = []
        for result in self._results:
            if result.get("verdict") == "pass" and not any(
                f["id"] == result.get("id") for f in self._write_failures
            ):
                continue
            row = {
                "id": result.get("id"),
                "verdict": result.get("verdict"),
                "evidence": str(result.get("evidence") or "")[:EVIDENCE_CHARS],
            }
            for key in ("reported", "fails", "worker_session_key"):
                if key in facts.get(str(result.get("id")), {}):
                    row[key] = facts[str(result.get("id"))][key]
            rows.append(row)
        document = {
            "settled": dict(sorted(self._outcomes.items())),
            "evaluated": len(self._results),
            "not_settled": rows,
        }
        if self._skipped:
            document["skipped"] = [{"id": s.get("id"), "why": s.get("why")} for s in self._skipped]
        if self._write_failures:
            document["write_failed"] = self._write_failures
        if self._writes_unknown:
            document["write_unknown"] = self._writes_unknown
            document["write_unknown_why"] = (
                "the gateway's reply was lost, so the write may have landed (the item may be "
                "closed): read each with work_ledger_read item_id=<id> before you write it"
            )
        if self._workers_open:
            document["worker_open"] = self._workers_open
            document["worker_open_why"] = (
                "closed accepted, chat left open: the user is talking there, so do not stop it "
                "and tell the user it stayed open"
            )
        if self._workers_closing:
            document["worker_closing"] = self._workers_closing
            document["worker_closing_why"] = (
                "each closes by itself once its last turn has ended, unless the user talks there"
            )
        document["left"] = len(left)
        if left:
            document["not_evaluated"] = left[:NOT_EVALUATED_NAMED]
            document["not_evaluated_why"] = (
                f"the call reached its time budget with {len(left)} left; call accept_eval "
                "settle=true again, or with item_id=<id> for one of these now"
            )
        assert self._render is not None
        return self._render(document)


def fit_settle(
    document: dict[str, Any],
    render: Callable[[Any], str],
    budget: int,
    whole: int | None = None,
) -> str:
    """*document* whole up to *whole* chars (*budget* when not given), else under *budget*: each list that grows with the board loses rows
    from the end until the reply fits, ``skipped`` first. A cut ``not_settled`` names
    its ids under ``omitted``; any other cut list is counted under ``<list>_omitted``."""
    text = render(document)
    if length(text) <= (budget if whole is None else whole):
        return text
    document["truncated"] = True
    lists = ("skipped", "not_settled", "worker_open", "write_failed", "write_unknown")
    return _trim_until_fits(document, lists, render, budget)


def _trim_until_fits(
    document: dict[str, Any], keys: tuple[str, ...], render: Callable[[Any], str], budget: int
) -> str:
    """*document* with rows cut from each list of *keys* in turn until it fits, and from
    ``omitted``, the ids of the answers cut, last: what is left out is then counted."""
    text = ""
    for key in (*keys, "omitted"):
        if document.get(key):
            answers = key in ("results", "not_settled")
            text = trim_list(document, key, render, budget, name_ids=answers)
            if length(text) <= budget:
                break
    return text or render(document)


def trim_list(
    document: dict[str, Any],
    key: str,
    render: Callable[[Any], str],
    budget: int,
    *,
    name_ids: bool = False,
) -> str:
    """*document* with the most rows of ``document[key]`` that fit *budget*, by bisection.

    Fewer rows never render larger. The cut rows' ids go under ``omitted`` when
    *name_ids*, else their count under ``<key>_omitted``.
    """
    original = list(document.get(key) or [])

    def _keep(count: int) -> str:
        document[key] = original[:count]
        cut = original[count:]
        mark = "omitted" if name_ids else f"{key}_omitted"
        if cut:
            document[mark] = [str(r.get("id")) for r in cut] if name_ids else len(cut)
        else:
            document.pop(mark, None)
        return render(document)

    kept, upper = 0, len(original)
    while kept < upper:
        middle = (kept + upper + 1) // 2
        if length(_keep(middle)) <= budget:
            kept = middle
        else:
            upper = middle - 1
    return _keep(kept)


class _CheckLimit:
    """The time one item's checks have together, and whether it ended one of them."""

    def __init__(self, secs: float) -> None:
        self.ends = time.monotonic() + secs
        self.cut = False


_CHECK_LIMIT: contextvars.ContextVar[_CheckLimit | None] = contextvars.ContextVar(
    "accept_eval_check_limit", default=None
)


def _bounded_runner(run: Callable[..., Any]) -> Callable[..., Any]:
    """The evaluator's subprocess runner, held to the :data:`_CHECK_LIMIT` in force."""

    @functools.wraps(run)
    def _run(args: Any, **kwargs: Any) -> Any:
        limit = _CHECK_LIMIT.get()
        left = limit.ends - time.monotonic() if limit is not None else kwargs["timeout"]
        if limit is None or left >= kwargs["timeout"]:
            return run(args, **kwargs)
        if left > 0:
            try:
                return run(args, **{**kwargs, "timeout": left})
            except subprocess.TimeoutExpired:
                pass
        limit.cut = True
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    _run._bounded = True  # type: ignore[attr-defined]
    return _run


def bounded(script: Any) -> Any:
    """*script* with its one subprocess seam wrapped, once for the process. Outside a
    :class:`LedgerEval` no limit is in force and it runs as shipped."""
    if not getattr(script._run_bounded, "_bounded", False):
        script._run_bounded = _bounded_runner(script._run_bounded)
    return script


def evaluate_with(script: Any) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """One entry through *script*'s ``evaluate_document`` (the one-call evaluator)."""

    def _one(entry: dict[str, Any]) -> dict[str, Any]:
        document, code = script.evaluate_document({"items": [entry]})
        if code != 0 or not document.get("results"):
            return {
                "id": str(entry.get("id", "")),
                "verdict": "error",
                "evidence": json.dumps(document)[:EVIDENCE_CHARS],
            }
        return document["results"][0]

    return _one


# ── mcp_work's runtime-fabric half: what its seams call with the switch on ──

#: How long one write may take with the runtime fabric on (:func:`write_deadline`; a
#: settle's is one). The call runs on the step pool (``offload_calls``), whose
#: stuck-step bound (``DEFERRED_STEP_STUCK_SECS``, 60 s) answers a longer step retry
#: while its write may still land. A read waits main's ``mcp_work._LEDGER_READ_TIMEOUT_S``.
ROUTE_TIMEOUT_SECS = 55.0

#: The field of a settle's row naming the ``done`` report it was evaluated for, by its
#: ``report_identity``. Off the ``work_ledger_record`` schema, so no model sets it.
JUDGED_REPORT_FIELD = "judged_report"

#: ``work_ledger_read``'s filters the fabric adds to main's five.
READ_FIELDS_ON: tuple[str, ...] = ("summary", "limit", "after")


def write_deadline() -> float:
    """When every post of one write must be done: the route bound, since the call runs
    on the step pool and must end under the loop's stuck-step bound."""
    return time.monotonic() + ROUTE_TIMEOUT_SECS


def refuse_relative_path(item: Any, field: str, path: str) -> dict[str, str] | None:
    """A bar's path (*field*) that is not absolute, refused before any probe, or ``None``.

    It would be judged against this process's folder, which on a backend several chats
    share is ``<workspace>/_default`` and can hold another session's file of that name.
    """
    # ``Path``, not ``os.path.isabs``: on Windows a rooted path with no drive takes this
    # process's drive, and ``isabs`` accepts one before Python 3.13.
    if not Path(os.path.expanduser(path)).is_absolute():
        return {
            "id": str(item.get("id", "")),
            "verdict": "refused",
            "evidence": f"a relative {field} is not checked: it would resolve against the "
            "tool server's own folder or drive, not yours; pass an absolute path",
        }
    return None


def refuse_pr_without_repo(item: Any, accept: dict[str, Any]) -> dict[str, str] | None:
    """A ``pr_checks`` bar with no ``repo``, refused before any probe, or ``None``.

    ``gh`` would take the repository from this process's folder, the shared one
    :func:`refuse_relative_path` names: a green PR of that number in whatever checkout
    is there would pass the item. ``pr_merged`` needs no such check: the evaluator
    itself requires its ``repo``.
    """
    if accept.get("kind") != "pr_checks" or accept.get("repo"):
        return None
    return {
        "id": str(item.get("id", "")),
        "verdict": "refused",
        "evidence": "a pull request with no repo is not checked: gh would look in the tool "
        'server\'s own folder, not yours; record the bar again with "repo": "owner/name" '
        "(work_ledger_record action=accept)",
    }


def fit_lists(document: dict[str, Any], render: Callable[[Any], str], budget: int) -> str:
    """``_fit_answers``' last step: past a lifted item cap every list grows with the board,
    the ones that name what was left out included. The ids whose stored bar was left out go
    first, then skip reasons, then results (their ids under ``omitted``)."""
    return _trim_until_fits(
        document, ("elided_acceptance_for", "skipped", "results"), render, budget
    )


def read_for_eval(args: dict[str, Any], caller_key: str, from_ledger: bool) -> dict[str, Any]:
    """The check tools' ledger read. Fed from the ledger, no event tails: the evaluator
    reads bars and row fields only, and a tail per item is what made this read grow with
    the board under the board lock every worker's report waits on. ``item_id`` narrows
    the rows to one; ``accept_batch`` stays the whole board's, as the route builds it."""
    from urllib.parse import urlencode

    from kiro_crew import mcp_work

    if not from_ledger:
        return mcp_work._get(
            f"{mcp_work._READ_PATH}?compact=true",
            session_key=caller_key,
            timeout=mcp_work._LEDGER_READ_TIMEOUT_S,
        )
    query: dict[str, Any] = {"events": 0}
    if args.get("item_id") is not None:
        query["item_id"] = args["item_id"]
    return mcp_work._get(
        f"{mcp_work._READ_PATH}?{urlencode(query)}",
        session_key=caller_key,
        timeout=mcp_work._LEDGER_READ_TIMEOUT_S,
    )


def accept_eval_on(
    args: dict[str, Any],
    resp: dict[str, Any],
    from_ledger: bool,
    caller_key: str,
    budget: int | None = None,
    whole: int | None = None,
) -> "str | DeferredTool":
    """``accept_eval`` with the fabric on: a document is evaluated inline (no settle); a
    ledger-fed call is a :class:`LedgerEval` stepped on the step pool. *budget* and *whole*
    are the caller's room, as ``mcp_work._fit_answers`` takes them."""
    from kiro_crew import mcp_work

    if not from_ledger:
        if args.get("settle"):
            return (
                "Error: settle writes verdicts for items of your own ledger; leave "
                "items out to settle [invalid_value, field=settle]"
            )
        return mcp_work._accept_eval(args, None)
    return ledger_eval(args, resp, caller_key, budget, whole)


def ledger_eval(
    args: dict[str, Any],
    board: dict[str, Any],
    caller_key: str,
    budget: int | None = None,
    whole: int | None = None,
) -> DeferredTool:
    """``accept_eval`` over the caller's own *board*, as a call the stdio loop steps.

    The same selection, path screen, evaluator and reply as ``mcp_work._accept_eval``, a
    few items per step on the step pool, so a slow check never holds this server's one
    worker. ``settle`` also records each verdict and closes each ``pass`` ``accepted``,
    as the caller.
    """
    from urllib.parse import urlencode

    from kiro_crew import mcp_work

    limit = mcp_work._READ_BUDGET_CHARS if budget is None else budget

    def _finish(document: dict[str, Any], read: dict[str, Any]) -> str:
        facts = work_verify.row_facts(read)
        for answer in (*document["results"], *document.get("skipped", [])):
            answer.update(facts.get(str(answer.get("id")), {}))
        return mcp_work._fit_answers(document, limit, whole)

    def _reported_since_fail(item_id: str) -> bool:
        one = mcp_work._get(
            # The item's own events only: no whole-board ``accept_batch``.
            f"{mcp_work._READ_PATH}?{urlencode({'item_id': item_id, 'batch': 'false'})}",
            session_key=caller_key,
            timeout=mcp_work._LEDGER_READ_TIMEOUT_S,
        )
        rows = one.get("items") or [] if not one.get("error") else []
        events = rows[0].get("events") or [] if rows and isinstance(rows[0], dict) else []
        # By position in the ordered tail: ``ts`` is a second-precision local-offset
        # string, so a same-second report (or a DST change) would compare wrong.
        reported = False
        for e in events:
            if not isinstance(e, dict):
                continue
            if e.get("kind") == "verdict":
                reported = False
            elif e.get("kind") == "report" and e.get("status") == "done":
                reported = True
        return reported

    def _record(body: dict[str, Any]) -> dict[str, Any]:
        sent = mcp_work_once.post_once(
            lambda sent, wait: mcp_work._post(
                mcp_work._RECORD_PATH, sent, session_key=caller_key, timeout=wait
            ),
            body,
            write_deadline(),
        )
        return {**sent.resp, "resent_unprotected": sent.resent_unprotected}

    return LedgerEval(
        board,
        args.get("item_id"),
        screen=mcp_work._screen_file_item,
        evaluate_one=evaluate_with(bounded(mcp_work._skill_script("accept_eval"))),
        finish=_finish,
        settle=bool(args.get("settle")),
        close_workers=bool(args.get("close_workers")),
        record=_record,
        render=lambda document: fit_settle(document, mcp_work._render, limit, whole),
        reported_since_fail=_reported_since_fail,
    )
