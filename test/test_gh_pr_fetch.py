"""The gh-pr FETCHER: transport, completeness, and what it hands the judge.

The module under test makes no wake decision, so nothing here asserts one. What
it must get right is a reading that is either whole or says it is not, which is
what these tests pin:

- every gh call bounded, audited, retried, and host-pinned;
- a rate-limited window backed off from rather than hammered;
- check runs paginated against the API's own ``total_count``, so a page that
  returns fewer rows than the count declares is caught;
- a failed page reported as ``partial`` rather than silently short;
- comment and review bodies carried, clipped per item and in total, with the
  bot's own comments skipped;
- a message that can never be valid refused permanently, because that is a watch
  to remove rather than a tick to retry.

The seam throughout is ``run_gh``, the single chokepoint every spawn in the
module goes through. Faking above it would leave a real subprocess in the path.
"""

from __future__ import annotations

import dataclasses
import json
import types
from datetime import datetime, timedelta, timezone

import pytest

from kiro_crew import irq
from kiro_crew.decisions import gate
from kiro_crew.monitoring import models
from kiro_crew.probes import gh_pr


def _iso(age_secs: float) -> str:
    stamp = datetime.now(timezone.utc) - timedelta(seconds=age_secs)
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def _msg(**overrides) -> str:
    base: dict = {"repo": "acme/widgets", "pr": 42, "host": "github.com"}
    base.update(overrides)
    return json.dumps(base)


def _core(**overrides) -> dict:
    base: dict = {
        "state": "OPEN",
        "mergedAt": None,
        "mergeable": "MERGEABLE",
        "mergeStateStatus": "BLOCKED",
        "reviewDecision": "REVIEW_REQUIRED",
        "isDraft": False,
        "headRefOid": "a" * 40,
        "comments": [],
        "reviews": [],
    }
    base.update(overrides)
    return base


def _check(name: str, conclusion: str = "SUCCESS", **extra) -> dict:
    """One check-run row in the shape the REST endpoint really serves.

    The workflow's name is deliberately absent. REST check runs carry the app that
    posted them and a details URL holding the workflow RUN's id; the workflow's own
    name is a GraphQL field. A fake that supplies it tests a payload the fetcher
    never receives, and the identity defect that hides behind the app slug -- shared
    by every Actions row -- cannot be expressed at all.
    """
    run = extra.pop("run", "11")
    row = {
        "name": name,
        "status": "COMPLETED",
        "conclusion": conclusion,
        "app": {"slug": "github-actions"},
        "details_url": f"https://github.com/acme/widgets/actions/runs/{run}/job/{run}0",
    }
    row.update(extra)
    return row


def _reply(body: dict | str, *, rc: int = 0, headers: str = "", stderr: str = ""):
    """One canned gh response, headers spelled the way ``gh api --include`` emits."""
    payload = body if isinstance(body, str) else json.dumps(body)
    prefix = f"HTTP/2.0 200 OK\r\n{headers}\r\n" if headers else ""
    if prefix:
        prefix += "\r\n"
    return types.SimpleNamespace(returncode=rc, stdout=prefix + payload, stderr=stderr)


class _Forge:
    """A scripted forge: one queue of replies per endpoint family.

    A queue rather than a single value, because the behaviours under test are about
    what happens on the SECOND attempt -- a retry after a 5xx, a page after the
    first one, a call after a rate-limit wait.
    """

    def __init__(self, core: dict | None = None) -> None:
        self.core = [_reply(core if core is not None else _core())]
        self.check_pages: list = [_reply({"total_count": 0, "check_runs": []})]
        self.statuses: list = [_reply({"state": "pending", "total_count": 0, "statuses": []})]
        #: Which workflow each run id belongs to. A run absent from here answers
        #: the way the forge does for anything unscripted: unreadable.
        self.runs: dict[str, str] = {"11": "CI", "12": "CI"}
        self.argv: list[list[str]] = []
        self.slept: list[float] = []
        #: The per-call timeout each spawn was made under, so a test can assert the
        #: whole-tick deadline actually bounds it.
        self.timeouts: list[float] = []

    def install(self, monkeypatch) -> "_Forge":
        monkeypatch.setattr(gh_pr, "resolve_monitor_gh", lambda: "/usr/bin/gh")
        monkeypatch.setattr(gh_pr, "run_gh", self._run)
        monkeypatch.setattr(
            gh_pr._Transport, "_sleep", lambda _self, seconds: self.slept.append(seconds)
        )
        return self

    @staticmethod
    def _next(queue: list):
        if not queue:
            return _reply({}, rc=1, stderr="no scripted reply left")
        return queue[0] if len(queue) == 1 else queue.pop(0)

    def _run(self, argv, **kwargs):
        self.argv.append(list(argv))
        if "timeout" in kwargs:
            self.timeouts.append(float(kwargs["timeout"]))
        args = list(argv)[1:]
        if args[:2] == ["pr", "view"]:
            return self._next(self.core)
        target = args[-1]
        if "check-runs" in target:
            return self._next(self.check_pages)
        if "/actions/runs/" in target:
            run = target.rsplit("/", 1)[-1]
            workflow = self.runs.get(run)
            if workflow is None:
                return _reply({}, rc=1, stderr=f"run {run} unreadable")
            return _reply({"path": f".github/workflows/{workflow}.yml", "workflow_id": 1})
        return self._next(self.statuses)

    def paginate(self, rows: list[dict], declared: int | None = None) -> "_Forge":
        """Serve *rows* as real pages of the API's own size, with a truthful count."""
        size = gh_pr._CHECK_PAGE_SIZE
        total = len(rows) if declared is None else declared
        pages = [rows[i : i + size] for i in range(0, len(rows), size)] or [[]]
        self.check_pages = [_reply({"total_count": total, "check_runs": page}) for page in pages]
        return self


def _bare_observation(**fields):
    """A reading built directly, for assertions about what ``as_facts`` RETAINS."""
    base = {
        "repo": "acme/widgets",
        "pr": 42,
        "host": "github.com",
        "status": gh_pr.STATUS_OK,
        "observed_at": 1_000.0,
        "state": "OPEN",
        "head": "a" * 40,
    }
    base.update(fields)
    return gh_pr.PrObservation(**base)


def _core_calls(forge: "_Forge") -> int:
    """How many times the forge was asked for the pull request itself.

    The transport keeps no attempt counter -- a count of its own calls has no reader
    in the product -- so the number of attempts is read from the fake that served
    them, which is the same fact without a field that exists only for a test.
    """
    return len([argv for argv in forge.argv if list(argv)[1:3] == ["pr", "view"]])


class TestTheMessageIsValidatedOnce:
    """A message that can never be valid is refused, not retried.

    Every refusal here is permanent, so the caller converts it to a removed watch.
    A tick that raises every interval auto-pauses the job instead, which is a watch
    that dies from a configuration typo with nothing on screen to say so.
    """

    @pytest.mark.parametrize(
        "message",
        [
            "not json at all",
            "[1, 2, 3]",
            json.dumps({"pr": 42}),
            json.dumps({"repo": "acme/widgets"}),
            json.dumps({"repo": "acme/widgets", "pr": 0}),
            json.dumps({"repo": "acme/widgets", "pr": -1}),
            json.dumps({"repo": "acme/widgets", "pr": True}),
            json.dumps({"repo": "acme/widgets", "pr": "42"}),
            json.dumps({"repo": "no-slash", "pr": 42}),
            json.dumps({"repo": "acme/widgets/extra", "pr": 42}),
        ],
    )
    def test_a_malformed_message_raises_rather_than_returning(self, message: str) -> None:
        with pytest.raises(ValueError):
            gh_pr.fetch(message)

    def test_a_host_other_than_the_pinnable_one_is_refused(self) -> None:
        """An arbitrary host would point a credentialed call at a chosen server.

        Whoever composes a watch message must not be able to choose the server. An
        enterprise host is selected by the operator's own gh configuration, so the
        one value accepted here PINS the public host against an ambient ``GH_HOST``
        rather than choosing one.
        """
        with pytest.raises(ValueError):
            gh_pr.fetch(_msg(host="ghe.internal.example"))

    def test_a_deeply_nested_message_is_refused_rather_than_crashing(self) -> None:
        """Nested JSON blows the interpreter stack inside the parser.

        ``RecursionError`` is not a decode error, so without catching it too the
        exception escapes as something no caller expects instead of the removal a
        permanently-invalid message deserves.
        """
        with pytest.raises(ValueError):
            gh_pr.fetch("[" * 3_000 + "]" * 3_000)

    def test_keys_this_build_does_not_read_are_ignored(self, monkeypatch) -> None:
        """A watch armed by an earlier build keeps working.

        Refusing an unknown key would turn every already-armed watch carrying a
        retired knob into a removed one on the first tick after an upgrade.
        """
        _Forge().install(monkeypatch)
        observation = gh_pr.fetch(
            _msg(known_reds=["Lint"], wake_on_green=False, coalesce_secs=45, note="hi")
        )
        assert observation.status == gh_pr.STATUS_OK


class TestTheTransport:
    """Retry, backoff, rate limits, and the bounds each call is made under."""

    def test_the_host_is_pinned_on_every_call(self, monkeypatch) -> None:
        """A bare ``owner/name`` slug resolves through the ambient ``GH_HOST``.

        The module never passes ``--hostname``, so on a machine configured for an
        enterprise server the same slug names a DIFFERENT repository -- where a pull
        request of that number could be merged, which would end a watch on a live one.
        """
        seen: list[str] = []

        def _fake(argv, **kwargs):
            seen.append(kwargs.get("pin_host", ""))
            return _reply(_core())

        monkeypatch.setattr(gh_pr, "resolve_monitor_gh", lambda: "/usr/bin/gh")
        monkeypatch.setattr(gh_pr, "run_gh", _fake)
        gh_pr.fetch(_msg())
        assert seen and set(seen) == {"github.com"}

    def test_an_unpinned_subject_keeps_the_operators_own_resolution(self, monkeypatch) -> None:
        """A watch that named no host is not re-pointed at one either.

        An operator deliberately watching an enterprise pull request arms a message
        with no host, and forcing the public host on it would observe the wrong
        repository just as surely as the reverse.
        """
        seen: list[str] = []

        def _fake(argv, **kwargs):
            seen.append(kwargs.get("pin_host", ""))
            return _reply(_core())

        monkeypatch.setattr(gh_pr, "resolve_monitor_gh", lambda: "/usr/bin/gh")
        monkeypatch.setattr(gh_pr, "run_gh", _fake)
        gh_pr.fetch(json.dumps({"repo": "acme/widgets", "pr": 42}))
        assert seen and set(seen) == {""}

    def test_a_server_fault_is_retried_with_exponential_backoff(self, monkeypatch) -> None:
        """A 5xx is transient, so one reading should not be lost to it.

        The backoff carries jitter because several loops on one host tick on the same
        cadence: a fixed delay retries them in step, which is the pattern a rate
        limiter exists to refuse.
        """
        forge = _Forge().install(monkeypatch)
        forge.core = [
            _reply({}, rc=1, stderr="HTTP 502: Bad gateway"),
            _reply(_core()),
        ]
        observation = gh_pr.fetch(_msg())
        assert observation.status == gh_pr.STATUS_OK
        assert _core_calls(forge) == 2, "the 502 was retried once"
        assert forge.slept and all(0 <= delay <= gh_pr._BACKOFF_CAP_SECS for delay in forge.slept)

    def test_attempts_are_bounded_and_exhaustion_reads_as_unavailable(self, monkeypatch) -> None:
        """A call that keeps failing reports a status, never raises.

        The whole point of the status vocabulary is that a refusal the fetcher cannot
        get past becomes data its caller can act on.
        """
        forge = _Forge().install(monkeypatch)
        forge.core = [_reply({}, rc=1, stderr="HTTP 503: unavailable")]
        observation = gh_pr.fetch(_msg())
        assert observation.status == gh_pr.STATUS_UNAVAILABLE
        assert _core_calls(forge) == gh_pr._MAX_ATTEMPTS
        assert "pull request unread" in observation.incomplete

    def test_a_refusal_that_names_itself_is_not_retried(self, monkeypatch) -> None:
        """Retrying a permanent refusal spends the budget to be refused identically.

        A missing pull request and a missing credential answer the same way on every
        attempt, so the attempts are better spent on the reading than on the repeat.
        """
        forge = _Forge().install(monkeypatch)
        forge.core = [_reply({}, rc=1, stderr="GraphQL: Could not resolve to a PullRequest")]
        observation = gh_pr.fetch(_msg())
        assert observation.status == gh_pr.STATUS_UNAVAILABLE
        assert _core_calls(forge) == 1, "a named permanent refusal is answered once"

    def test_a_rate_limit_waits_for_the_window_the_response_names(self, monkeypatch) -> None:
        """``retry-after`` is obeyed, capped, and then the call is made again.

        A secondary rate limit says in seconds how long to hold off and carries no
        reset epoch, so it is the only signal available for that case.
        """
        forge = _Forge().install(monkeypatch)
        forge.core = [
            _reply(
                {},
                rc=1,
                stderr="You have exceeded a secondary rate limit",
                headers="retry-after: 3",
            ),
            _reply(_core()),
        ]
        observation = gh_pr.fetch(_msg())
        assert observation.status == gh_pr.STATUS_OK
        assert 3.0 in forge.slept

    def test_a_rate_limit_wait_is_capped_rather_than_obeyed_literally(self, monkeypatch) -> None:
        """A reading delayed past its own interval describes some later moment."""
        forge = _Forge().install(monkeypatch)
        forge.core = [
            _reply({}, rc=1, stderr="API rate limit exceeded", headers="retry-after: 4000"),
            _reply(_core()),
        ]
        gh_pr.fetch(_msg())
        assert forge.slept
        assert max(forge.slept) <= gh_pr._MAX_RATE_LIMIT_WAIT_SECS

    def test_no_call_is_given_longer_than_the_tick_has_left(self, monkeypatch) -> None:
        """A per-call timeout is bounded by the REMAINING budget, with no floor.

        A floor is how a hanging call outlives the deadline the whole budget exists
        to enforce: with a fraction of a second left, a one-second floor hands that
        call several times the tick it is running inside. A timeout too small to
        finish is the honest answer -- the tick is over, and the reading says so.
        """
        forge = _Forge().install(monkeypatch)
        gh_pr.fetch(_msg(), budget_secs=1.0)
        assert forge.timeouts, "the spawn must be given a timeout at all"
        assert all(
            0 < seen <= 1.0 for seen in forge.timeouts
        ), "no call may be given longer than the tick's own budget"

    def test_a_secondary_rate_limit_is_classified_by_the_shared_marker_set(
        self, monkeypatch
    ) -> None:
        """One marker set classifies this binary's refusals for every reader.

        GitHub spells a budget refusal several ways, and a second private marker list
        beside one caller drifts from the shared one in both directions -- the reader
        holding the shorter list retries where the other waits.
        """
        from kiro_crew.monitoring.pull_request import (
            ProviderErrorKind,
            classify_provider_error_text,
        )

        for text in ("You have exceeded a secondary rate limit", "abuse detection mechanism"):
            assert classify_provider_error_text(text) is ProviderErrorKind.RATE_LIMITED, text
        forge = _Forge().install(monkeypatch)
        forge.core = [
            _reply({}, rc=1, stderr="You have exceeded a secondary rate limit"),
            _reply(_core()),
        ]
        observation = gh_pr.fetch(_msg())
        assert observation.status == gh_pr.STATUS_OK
        assert forge.slept, "a budget refusal waits rather than retrying immediately"

    def test_a_nearly_spent_window_is_yielded_to_before_the_next_call(self, monkeypatch) -> None:
        """The budget is shared with everything else on the host.

        Spending it to zero refuses every other caller too, so the fetcher yields
        while a little is left rather than discovering the floor by being refused.
        """
        import time as _time

        forge = _Forge().install(monkeypatch)
        forge.core = [
            _reply(
                _core(),
                headers=f"x-ratelimit-remaining: 0\r\nx-ratelimit-reset: {int(_time.time()) + 2}",
            )
        ]
        gh_pr.fetch(_msg())
        assert forge.slept, "a spent window must be waited on before the next call"

    def test_a_window_that_cannot_reopen_in_time_gives_up_rather_than_waiting(
        self, monkeypatch
    ) -> None:
        """Past the cap the tick reports what it has instead of sleeping through."""
        import time as _time

        forge = _Forge().install(monkeypatch)
        reset = int(_time.time()) + 9_000
        forge.core = [
            _reply(
                _core(),
                headers=f"x-ratelimit-remaining: 0\r\nx-ratelimit-reset: {reset}",
            )
        ]
        observation = gh_pr.fetch(_msg())
        assert observation.status == gh_pr.STATUS_PARTIAL
        assert any("rate-limit" in note or "unread" in note for note in observation.incomplete)

    def test_response_headers_are_stripped_from_the_body(self, monkeypatch) -> None:
        """``--include`` prepends the status line and headers to the payload.

        Parsing the whole thing as JSON fails, and a failed parse reads as an
        unreadable subject -- so a fetcher that asked for headers and did not split
        them off would report every tick blind.
        """
        headers, body = gh_pr._parse_headers(
            'HTTP/2.0 200 OK\r\nX-RateLimit-Remaining: 12\r\n\r\n{"ok": true}'
        )
        assert headers["x-ratelimit-remaining"] == "12"
        assert json.loads(body) == {"ok": True}

    def test_a_payload_with_no_header_block_is_returned_whole(self) -> None:
        """A caller that guessed wrong about the shape must not lose the response."""
        headers, body = gh_pr._parse_headers('{"ok": true}')
        assert headers == {}
        assert json.loads(body) == {"ok": True}


class TestTheCheckBoardIsReadWhole:
    """Pagination against the API's own count, and what a short read reports."""

    def test_a_board_past_one_page_is_paginated(self, monkeypatch) -> None:
        """A single page of 100 silently drops row 101.

        The count is the reason this reads the check-runs endpoint rather than the
        rollup served beside the pull request: the rollup is a bare array, so a
        truncated read of it cannot be detected at all.
        """
        rows = [_check(f"Lane {n}") for n in range(150)]
        _Forge().install(monkeypatch).paginate(rows)
        observation = gh_pr.fetch(_msg())
        assert observation.checks_declared == 150
        assert observation.checks_read == 150
        assert len(observation.bucket("passing")) == 150
        assert observation.checks_complete
        assert observation.status == gh_pr.STATUS_OK

    def test_a_count_the_rows_do_not_reach_reports_an_incomplete_board(self, monkeypatch) -> None:
        """The case the count exists to catch, and it must not read as a small board.

        A criterion about failing checks means something different when the board is
        short, and the tallies cannot show that -- so the reading says it, and the
        status says the whole reading is partial.
        """
        rows = [_check(f"Lane {n}") for n in range(5)]
        _Forge().install(monkeypatch).paginate(rows, declared=90)
        observation = gh_pr.fetch(_msg())
        assert not observation.checks_complete
        assert observation.status == gh_pr.STATUS_PARTIAL
        assert any("read 5 of 90" in note for note in observation.incomplete)

    def test_a_failed_page_reports_partial_rather_than_a_short_board(self, monkeypatch) -> None:
        """Rows already read are kept; the reading says a page is missing."""
        forge = _Forge().install(monkeypatch)
        forge.check_pages = [
            _reply({"total_count": 200, "check_runs": [_check(f"Lane {n}") for n in range(100)]}),
            _reply({}, rc=1, stderr="GraphQL: something went wrong"),
        ]
        observation = gh_pr.fetch(_msg())
        assert observation.status == gh_pr.STATUS_PARTIAL
        assert not observation.checks_complete
        assert len(observation.bucket("passing")) == 100, "what was read is kept"
        assert any("page 2" in note for note in observation.incomplete)

    def test_commit_statuses_are_read_beside_the_check_runs(self, monkeypatch) -> None:
        """A required gate can be published as a commit status and appears on no page.

        A reading without them is short by exactly the rows most likely to be gating.
        """
        forge = _Forge().install(monkeypatch)
        forge.paginate([_check("Lane 1")])
        forge.statuses = [
            _reply(
                {
                    "state": "failure",
                    "total_count": 1,
                    "statuses": [{"context": "PR Readiness", "state": "failure"}],
                }
            )
        ]
        observation = gh_pr.fetch(_msg())
        assert "PR Readiness" in observation.bucket("failing")
        assert observation.checks_complete

    def test_unreadable_commit_statuses_make_the_reading_partial(self, monkeypatch) -> None:
        forge = _Forge().install(monkeypatch)
        forge.paginate([_check("Lane 1")])
        forge.statuses = [_reply({}, rc=1, stderr="GraphQL: nope")]
        observation = gh_pr.fetch(_msg())
        assert observation.status == gh_pr.STATUS_PARTIAL
        assert "statuses page 1 unread" in observation.incomplete

    def test_statuses_past_one_page_are_paginated_like_the_check_runs(self, monkeypatch) -> None:
        """The sibling sequence is read whole, for the same reason and by the same rule.

        A gating lane can arrive as a commit status, so a first-page-only read of them
        omits exactly the rows most likely to be gating -- and unlike a short check
        board, nothing else on the reading would have said so.
        """
        forge = _Forge().install(monkeypatch)
        forge.paginate([_check("Lane 1")])
        size = gh_pr._CHECK_PAGE_SIZE
        rows = [{"context": f"gate {index}", "state": "success"} for index in range(size)]
        rows.append({"context": "late gate", "state": "failure"})
        forge.statuses = [
            _reply({"state": "failure", "total_count": len(rows), "statuses": rows[:size]}),
            _reply({"state": "failure", "total_count": len(rows), "statuses": rows[size:]}),
        ]
        observation = gh_pr.fetch(_msg())
        assert "late gate" in observation.bucket("failing"), "the second page carries the red"
        assert observation.checks_complete is True
        assert observation.status == gh_pr.STATUS_OK

    def test_a_status_count_the_rows_do_not_reach_reports_an_incomplete_board(
        self, monkeypatch
    ) -> None:
        """A count that disagrees with the rows is the whole reason the count is read."""
        forge = _Forge().install(monkeypatch)
        forge.paginate([_check("Lane 1")])
        forge.statuses = [
            _reply(
                {
                    "state": "success",
                    "total_count": 40,
                    "statuses": [{"context": "one gate", "state": "success"}],
                }
            )
        ]
        observation = gh_pr.fetch(_msg())
        assert observation.status == gh_pr.STATUS_PARTIAL
        assert "statuses read 1 of 40" in observation.incomplete
        assert observation.checks_complete is False

    def test_a_check_run_and_a_status_sharing_a_name_stay_two_rows(self, monkeypatch) -> None:
        """They are separate sequences in the forge's model, so they are never one lane.

        The pair that folds them is ordinary output: a status carrying no target URL
        has no qualifier, and neither has a check run whose name needed no resolution.
        A newer passing status would then stand for a failing check and the board would
        still call itself whole.
        """
        forge = _Forge().install(monkeypatch)
        forge.paginate([_check("PR Readiness", "FAILURE", started_at="2026-09-25T01:00:00Z")])
        forge.statuses = [
            _reply(
                {
                    "state": "success",
                    "total_count": 1,
                    "statuses": [
                        {
                            "context": "PR Readiness",
                            "state": "success",
                            "created_at": "2026-09-25T02:00:00Z",
                        }
                    ],
                }
            )
        ]
        observation = gh_pr.fetch(_msg())
        assert len(observation.checks) == 2, "one row here is a failing gate reported as a pass"
        assert observation.bucket("failing") == ("PR Readiness",)
        assert "PR Readiness" in observation.bucket("passing")

    def test_a_rerun_supersedes_the_stale_row_of_the_same_identity(self, monkeypatch) -> None:
        """Recency arbitrates in BOTH directions, which is what makes it right.

        A re-run leaves the old row and the new one on the board, so a tally over raw
        rows counts a superseded attempt as a current one. A re-run green supersedes a
        stale red, and a re-run red supersedes a stale green.
        """
        _Forge().install(monkeypatch).paginate(
            [
                _check("Lint", "FAILURE", started_at="2026-09-25T01:00:00Z"),
                _check("Lint", "SUCCESS", started_at="2026-09-25T02:00:00Z"),
                _check("Tests", "SUCCESS", started_at="2026-09-25T01:00:00Z"),
                _check("Tests", "FAILURE", started_at="2026-09-25T02:00:00Z"),
            ]
        )
        observation = gh_pr.fetch(_msg())
        assert observation.bucket("passing") == ("Lint",)
        assert observation.bucket("failing") == ("Tests",)
        assert observation.checks_read == 4, "the fold is reported, so the tally is not a guess"

    def test_the_check_runs_read_asks_for_history_not_just_the_latest_attempt(
        self, monkeypatch
    ) -> None:
        """The recency fold is only correct if the API returns BOTH attempts.

        ``commits/{ref}/check-runs`` defaults to ``filter=latest`` -- one row per
        name. ``_collapse`` is built on seeing the stale attempt AND the fresh one so
        recency can pick the current verdict in either direction; under the default
        the stale row is dropped server-side before the fold runs, and a re-run that
        flipped a lane's verdict is read as whatever row the server happened to keep.
        A fake cannot reproduce that server-side drop, so the guarantee is pinned at
        the request itself: every check-runs read this fetcher makes must carry
        ``filter=all``. Drop the parameter and this fails while the fold tests, which
        hand the fake both rows regardless of the query, keep passing -- which is
        exactly why the collapse defect was invisible for six sites.
        """
        rows = [_check(f"Lane {n}") for n in range(150)]  # forces a second page too
        forge = _Forge().install(monkeypatch).paginate(rows)
        gh_pr.fetch(_msg())
        check_calls = [argv[-1] for argv in forge.argv if "check-runs" in argv[-1]]
        assert check_calls, "the board must actually be read"
        assert all(
            "filter=all" in target for target in check_calls
        ), f"a check-runs read without filter=all cannot see a superseded attempt: {check_calls}"
        # The pagination pair must still compose onto the query it already carries,
        # not clobber it: a '?' is present, so per_page/page join with '&'.
        assert any(
            "per_page=" in target and "page=2" in target for target in check_calls
        ), "the second page is still requested, and its params join the existing query"

    def test_undated_duplicates_keep_the_conservative_row(self, monkeypatch) -> None:
        """When recency cannot arbitrate, the choice is declared rather than hidden.

        A row may carry no start time because it is a just-queued re-run or because it
        is a commit status, which has none at all -- so silence about when it began is
        never evidence that it is stale. With nothing to order them by, the row that
        says something may be unfinished is the one to keep.
        """
        _Forge().install(monkeypatch).paginate(
            [
                _check("Lint", "SUCCESS"),
                _check("Lint", conclusion=None, status="QUEUED"),
            ]
        )
        observation = gh_pr.fetch(_msg())
        rows = [row for row in observation.checks if row.bare == "Lint"]
        assert len(rows) == 1
        assert rows[0].bucket == "pending"
        assert observation.status == gh_pr.STATUS_PARTIAL
        assert any(
            "conservative" in note and "Lint" in note for note in observation.incomplete
        ), observation.incomplete
        assert observation.checks_complete, "every row was read; only the order is short"

    def test_one_undated_row_is_enough_to_declare_the_choice(self, monkeypatch) -> None:
        """A dated row and an undated one cannot be ordered either."""
        _Forge().install(monkeypatch).paginate(
            [
                _check("Lint", "SUCCESS", started_at="2026-10-01T10:00:00Z"),
                _check("Lint", conclusion=None, status="QUEUED"),
            ]
        )
        observation = gh_pr.fetch(_msg())
        rows = [row for row in observation.checks if row.bare == "Lint"]
        assert [row.bucket for row in rows] == ["pending"]
        assert observation.status == gh_pr.STATUS_PARTIAL
        assert any("Lint" in note for note in observation.incomplete), observation.incomplete

    def test_undated_duplicates_that_agree_add_no_note(self, monkeypatch) -> None:
        """Nothing was chosen, so the reading stays whole."""
        _Forge().install(monkeypatch).paginate(
            [_check("Lint", "SUCCESS"), _check("Lint", "SUCCESS")]
        )
        observation = gh_pr.fetch(_msg())
        assert observation.status == gh_pr.STATUS_OK
        assert observation.incomplete == ()

    def test_dated_duplicates_add_no_note(self, monkeypatch) -> None:
        """Recency decided, so there is no choice to declare."""
        _Forge().install(monkeypatch).paginate(
            [
                _check("Lint", "FAILURE", started_at="2026-10-01T10:00:00Z"),
                _check("Lint", "SUCCESS", started_at="2026-10-01T11:00:00Z"),
            ]
        )
        observation = gh_pr.fetch(_msg())
        assert [row.bucket for row in observation.checks if row.bare == "Lint"] == ["passing"]
        assert observation.status == gh_pr.STATUS_OK

    def test_the_same_check_name_from_two_workflows_stays_two_rows(self, monkeypatch) -> None:
        """Collapsing them lets one workflow's green swallow the other's red.

        Every Actions row carries the same app slug, so the slug cannot separate two
        workflow files that each define a job called ``Tests``. The run id in the
        details URL resolves to the workflow, which can.
        """
        forge = _Forge().install(monkeypatch)
        forge.runs = {"11": "backend", "12": "frontend"}
        forge.paginate(
            [
                _check("Tests", "SUCCESS", run="11", started_at="2026-09-25T01:00:00Z"),
                _check("Tests", "FAILURE", run="12", started_at="2026-09-25T02:00:00Z"),
            ]
        )
        observation = gh_pr.fetch(_msg())
        assert len(observation.checks) == 2, "one row here is a failure reported as a pass"
        assert observation.bucket("failing") == (".github/workflows/frontend.yml / Tests",)
        assert observation.bucket("passing") == (".github/workflows/backend.yml / Tests",)
        assert observation.checks_complete is True

    def test_two_workflows_that_differ_only_in_a_key_stay_two_rows(self, monkeypatch) -> None:
        """Their labels read the same once the key is replaced; the lanes are told apart
        by what the forge sent."""
        forge = _Forge().install(monkeypatch)
        keys = ["sk-" + "a1B2c3D4e5" * 3, "sk-" + "f6G7h8J9k0" * 3]
        forge.runs = {"11": f"ci {keys[0]}", "12": f"ci {keys[1]}"}
        for named in (False, True):
            rows = [
                _check("Tests", "SUCCESS", run="11", started_at="2026-09-25T02:00:00Z"),
                _check("Tests", "FAILURE", run="12", started_at="2026-09-25T01:00:00Z"),
            ]
            if named:
                rows = [{**row, "workflowName": f"ci {key}"} for row, key in zip(rows, keys)]
            forge.paginate(rows)
            observation = gh_pr.fetch(_msg())
            assert [row.bucket for row in observation.checks] == ["passing", "failing"], named
            assert not any(key[:8] in row.name for key in keys for row in observation.checks)

    def test_two_long_workflow_paths_stay_two_rows_and_are_kept_short(self, monkeypatch) -> None:
        """What outlives the tick is a label and a digest, whatever length the forge sent."""
        forge = _Forge().install(monkeypatch)
        long = "deploy " * 5_000
        forge.runs = {"11": long + "eu", "12": long + "us"}
        rows = [
            _check("Tests", "SUCCESS", run="11", started_at="2026-09-25T02:00:00Z"),
            _check("Tests", "FAILURE", run="12", started_at="2026-09-25T01:00:00Z"),
        ]
        for _tick in range(2):  # the second one reads what the first kept
            forge.paginate(rows)
            observation = gh_pr.fetch(_msg())
            assert [row.bucket for row in observation.checks] == ["passing", "failing"]
            assert len({row.name for row in observation.checks}) == 2
        kept = [part for value in gh_pr._RUN_WORKFLOWS.values() for part in value]
        assert len(kept) == 4 and max(map(len, kept)) <= irq.LABEL_MAX_CHARS

    def test_two_runs_of_one_workflow_still_collapse_by_recency(self, monkeypatch) -> None:
        """Separating workflows must not stop a re-run superseding its own stale row.

        A concurrency group cancels an earlier run of the same workflow on the same
        head, leaving two runs whose rows are one lane: the later one is current.
        """
        forge = _Forge().install(monkeypatch)
        forge.runs = {"11": "ci", "12": "ci"}
        forge.paginate(
            [
                _check("Tests", "CANCELLED", run="11", started_at="2026-09-25T01:00:00Z"),
                _check("Tests", "SUCCESS", run="12", started_at="2026-09-25T02:00:00Z"),
            ]
        )
        observation = gh_pr.fetch(_msg())
        assert observation.bucket("passing") == (".github/workflows/ci.yml / Tests",)
        assert observation.bucket("failing") == ()
        rows = [row for row in observation.checks if row.bare == "Tests"]
        assert len(rows) == 1, "two runs of one workflow are one lane"

    def test_an_unresolved_workflow_never_lets_a_green_erase_a_red(self, monkeypatch) -> None:
        """Without the workflow, two rows may be two lanes, so recency proves nothing.

        The reading keeps the failure and reports itself short of what it needs --
        the direction that costs a redundant look instead of a silently dropped gate.
        Saying so is the READING's job, not the row's: ``partial`` plus the note is
        what a consumer reads, and a per-row flag none of them opens adds nothing.
        """
        forge = _Forge().install(monkeypatch)
        forge.runs = {}
        forge.paginate(
            [
                _check("Tests", "FAILURE", run="11", started_at="2026-09-25T01:00:00Z"),
                _check("Tests", "SUCCESS", run="12", started_at="2026-09-25T02:00:00Z"),
            ]
        )
        observation = gh_pr.fetch(_msg())
        rows = [row for row in observation.checks if row.bare == "Tests"]
        assert len(rows) == 1
        assert rows[0].bucket == "failing"
        assert observation.status == gh_pr.STATUS_PARTIAL
        assert observation.checks_complete is False
        assert any("workflow identity" in note for note in observation.incomplete)

    def test_an_unambiguous_board_resolves_nothing_and_spends_no_call(self, monkeypatch) -> None:
        """A check name appearing once needs no qualifier, so it costs no lookup.

        This is the ordinary board. Measured on a real one: forty rows across
        nineteen workflow runs with no name shared between two of them, so resolving
        every run would spend nineteen calls a tick to separate nothing.
        """
        forge = _Forge().install(monkeypatch)
        forge.paginate([_check(f"lane {index}", run=str(index)) for index in range(40)])
        observation = gh_pr.fetch(_msg())
        assert [argv for argv in forge.argv if "/actions/runs/" in argv[-1]] == []
        assert observation.status == gh_pr.STATUS_OK
        assert "lane 7" in observation.bucket("passing"), "an unshared name is its own row"

    def test_only_the_runs_behind_a_shared_name_are_resolved(self, monkeypatch) -> None:
        """The lookup is spent where identity is genuinely in question, and nowhere else."""
        forge = _Forge().install(monkeypatch)
        forge.runs = {"11": "backend", "12": "frontend"}
        forge.paginate(
            [
                _check("Tests", run="11"),
                _check("Tests", "FAILURE", run="12"),
                _check("Docs Lint", run="13"),
            ]
        )
        gh_pr.fetch(_msg())
        resolved = sorted(argv[-1].rsplit("/", 1)[-1] for argv in forge.argv if "runs/" in argv[-1])
        assert resolved == ["11", "12"], "run 13 holds no shared name, so it is not looked up"

    def test_a_row_naming_its_workflow_needs_no_resolution(self, monkeypatch) -> None:
        """A payload carrying the workflow name is believed without a second call."""
        forge = _Forge().install(monkeypatch)
        forge.paginate([{"name": "Tests", "conclusion": "SUCCESS", "workflowName": "CI"}])
        observation = gh_pr.fetch(_msg())
        assert observation.bucket("passing") == ("CI / Tests",)
        assert [argv for argv in forge.argv if "/actions/runs/" in argv[-1]] == []

    @staticmethod
    def _shared_name_board(forge: "_Forge") -> list[dict]:
        rows = [
            _check("Tests", run="11"),
            _check("Tests", "FAILURE", run="12"),
            _check("Docs Lint", run="13"),
        ]
        forge.paginate(rows)
        return rows

    def test_a_quiet_tick_asks_about_no_resolved_run_again(self, monkeypatch) -> None:
        """A run belongs to one workflow for life, so the first answer is the answer."""
        forge = _Forge().install(monkeypatch)
        forge.runs = {"11": "backend", "12": "frontend"}
        self._shared_name_board(forge)
        lookups, readings = [], []
        for _tick in range(3):
            forge.argv.clear()
            readings.append(dataclasses.replace(gh_pr.fetch(_msg()), observed_at=0.0))
            lookups.append([argv for argv in forge.argv if "/actions/runs/" in argv[-1]])
        assert len(lookups[0]) == len(forge.runs)
        assert lookups[1:] == [[], []], "a quiet tick re-asked which workflow a run is in"
        assert readings[0] == readings[1] == readings[2]
        assert readings[0].checks_complete is True

    def test_an_unreadable_run_is_asked_about_until_it_answers(self, monkeypatch) -> None:
        """Only an answer is remembered, so the reading stays partial until one comes."""
        forge = _Forge().install(monkeypatch)
        forge.runs = {}
        shared = gh_pr._ambiguous_runs(self._shared_name_board(forge))
        for _tick in range(2):
            forge.argv.clear()
            observation = gh_pr.fetch(_msg())
            looked_up = [argv for argv in forge.argv if "/actions/runs/" in argv[-1]]
            assert len(looked_up) == len(shared), "an unreadable run must be asked about again"
            assert observation.checks_complete is False
        forge.runs = {"11": "backend", "12": "frontend"}
        observation = gh_pr.fetch(_msg())
        assert observation.checks_complete is True
        assert observation.bucket("failing") == (".github/workflows/frontend.yml / Tests",)

    def test_one_run_id_in_another_repo_is_its_own_question(self, monkeypatch) -> None:
        """A run id is unique to its repository, so another repo's answer is not reused."""
        forge = _Forge().install(monkeypatch)
        forge.runs = {"11": "backend", "12": "frontend"}
        self._shared_name_board(forge)
        gh_pr.fetch(_msg())
        forge.runs = {"11": "frontend", "12": "backend"}
        forge.argv.clear()
        observation = gh_pr.fetch(_msg(repo="acme/gadgets"))
        looked_up = [argv[-1] for argv in forge.argv if "/actions/runs/" in argv[-1]]
        assert looked_up and all("repos/acme/gadgets/" in target for target in looked_up)
        assert observation.bucket("failing") == (".github/workflows/backend.yml / Tests",)

    def test_the_remembered_answers_stay_within_their_cap(self, monkeypatch) -> None:
        """The memo lives as long as the gateway, so its size is bounded."""
        forge = _Forge().install(monkeypatch)
        forge.runs = {"11": "backend", "12": "frontend"}
        self._shared_name_board(forge)
        monkeypatch.setattr(gh_pr, "_RUN_WORKFLOWS_MAX", 1)
        assert gh_pr.fetch(_msg()).checks_complete is True
        assert len(gh_pr._RUN_WORKFLOWS) == gh_pr._RUN_WORKFLOWS_MAX

    def test_two_external_apps_posting_one_name_stay_two_rows(self, monkeypatch) -> None:
        """A workflow-less row is discriminated by its details URL prefix.

        Two different apps posting the same check name must not collapse, while a
        RE-RUN by the same app -- same host and prefix, a new run id deeper in the
        path -- still does.
        """
        _Forge().install(monkeypatch).paginate(
            [
                {
                    "name": "scan",
                    "conclusion": "SUCCESS",
                    "status": "COMPLETED",
                    "detailsUrl": "https://one.example/checks/1",
                },
                {
                    "name": "scan",
                    "conclusion": "FAILURE",
                    "status": "COMPLETED",
                    "detailsUrl": "https://two.example/checks/9",
                },
            ]
        )
        observation = gh_pr.fetch(_msg())
        assert len(observation.checks) == 2
        assert len(observation.bucket("failing")) == 1

    def test_an_unknown_conclusion_is_reported_as_unknown(self, monkeypatch) -> None:
        """A vocabulary this build does not know is named, not filed as passing.

        A judge can be told "one lane reports something unrecognised"; it cannot
        un-see a row folded into a bucket it may not belong to.
        """
        _Forge().install(monkeypatch).paginate([_check("Lane", "SOMETHING_NEW")])
        observation = gh_pr.fetch(_msg())
        assert observation.bucket("unknown") == ("Lane",)

    def test_a_superseded_row_is_reported_separately_from_a_failure(self, monkeypatch) -> None:
        """A cancelled row is overwhelmingly a force-push twin, and it is not a red.

        Reported in its own bucket rather than dropped: whether a cancellation matters
        is a judgment, and a reading that discards it has taken that judgment away.
        """
        _Forge().install(monkeypatch).paginate([_check("Lane", "CANCELLED")])
        observation = gh_pr.fetch(_msg())
        assert observation.bucket("noise") == ("Lane",)
        assert observation.bucket("failing") == ()
        assert observation.as_facts()["checks"]["superseded"] == ["Lane"]

    def test_the_three_bucket_consumers_share_one_vocabulary(self) -> None:
        """``BUCKETS`` is load-bearing for every place that spells a bucket name.

        Three places carry the vocabulary independently: ``_bucket()`` produces it,
        ``_UNDATED_RANK`` ranks it, and ``_bounded_buckets()`` retains it. A sixth
        name added to the producer alone would take ``0`` from the rank's ``.get``
        default -- the LOWEST rank, so it loses every undated tie-break to a passing
        row -- and would be dropped from the retained board entirely, and nothing
        would go red. Pinning all three to the tuple is what makes such a drift red.
        """
        # Every conclusion this build knows, one it does not, and the status-only
        # path: together they walk every return of the producer.
        conclusions = sorted(gh_pr._FAILING | gh_pr._PASSING | gh_pr._NOISE | gh_pr._PENDING)
        rows = [{"name": "Lane", "conclusion": c} for c in conclusions]
        rows.append({"name": "Lane", "conclusion": "SOMETHING_NEW"})
        rows.append({"name": "Lane", "status": "IN_PROGRESS", "conclusion": None})
        emitted = {gh_pr._bucket(row)[1] for row in rows}
        assert emitted <= set(gh_pr.BUCKETS), emitted - set(gh_pr.BUCKETS)
        assert emitted == set(gh_pr.BUCKETS), "a BUCKETS member the producer never emits"

        # The tie-break knows every name, and no name the producer cannot emit.
        assert set(gh_pr._UNDATED_RANK) == set(gh_pr.BUCKETS)

        # Every emitted bucket lands in exactly one retained list: four named
        # states plus the displaced field.
        observation = _bare_observation(
            checks=tuple(
                gh_pr.CheckRow(f"CI / {bucket}", bucket, bucket, "") for bucket in emitted
            ),
            checks_complete=True,
        )
        retained = observation.as_facts()["checks"]
        assert set(retained) == {
            "failed",
            "pending",
            "passed",
            "unknown",
            models.PULL_REQUEST_SUPERSEDED_CHECK_FIELD,
        }
        landed = [name for names in retained.values() for name in names]
        assert sorted(landed) == sorted(f"CI / {bucket}" for bucket in emitted)
        assert retained["failed"] == ["CI / failing"]
        assert retained["pending"] == ["CI / pending"]
        assert retained["passed"] == ["CI / passing"]
        assert retained["unknown"] == ["CI / unknown"]
        assert retained[models.PULL_REQUEST_SUPERSEDED_CHECK_FIELD] == ["CI / noise"]


class TestWhatPeopleSaidIsCarried:
    """Comment and review bodies: the evidence no typed reading produces."""

    @staticmethod
    def _comment(ident: str, age: float = 60.0, **extra) -> dict:
        row = {
            "id": ident,
            "createdAt": _iso(age),
            "author": {"login": "a-reviewer"},
            "viewerDidAuthor": False,
            "body": "please add a guard for the windows branch",
        }
        row.update(extra)
        return row

    @staticmethod
    def _review(ident: str, age: float = 60.0, **extra) -> dict:
        row = {
            "id": ident,
            "submittedAt": _iso(age),
            "author": {"login": "a-reviewer"},
            "state": "CHANGES_REQUESTED",
            "body": "one blocking finding",
        }
        row.update(extra)
        return row

    def test_a_comment_body_reaches_the_reading(self, monkeypatch) -> None:
        """A reviewer's ask sits in prose while its lane reports success.

        Without the body, a criterion about "a reviewer asked for a change" has
        nothing to read and the one signal that needs an answer is invisible.
        """
        _Forge(_core(comments=[self._comment("IC_1")])).install(monkeypatch)
        observation = gh_pr.fetch(_msg())
        assert [(r.kind, r.author) for r in observation.remarks] == [("comment", "a-reviewer")]
        assert "windows branch" in observation.remarks[0].body
        assert observation.bodies() == {"comment:IC_1": observation.remarks[0].body}

    def test_a_review_carries_its_verdict_and_its_body(self, monkeypatch) -> None:
        _Forge(_core(reviews=[self._review("PRR_1")])).install(monkeypatch)
        observation = gh_pr.fetch(_msg())
        assert observation.remarks[0].kind == "review"
        assert observation.remarks[0].verdict == "CHANGES_REQUESTED"
        assert observation.remarks[0].body == "one blocking finding"

    def test_our_own_comment_is_skipped(self, monkeypatch) -> None:
        """Without this the watch is a feedback loop.

        The woken agent posts a disposition, the next tick reads a new comment, and it
        is woken again to read what it just wrote.
        """
        _Forge(_core(comments=[self._comment("IC_own", viewerDidAuthor=True)])).install(monkeypatch)
        observation = gh_pr.fetch(_msg())
        assert observation.remarks == ()
        assert observation.remarks_total == 0, "our own comment is not a remark anyone awaits"

    def test_a_remark_past_the_horizon_is_counted_but_not_carried(self, monkeypatch) -> None:
        """The horizon is a FETCH bound, and the total is what makes it visible.

        This module holds no memory between ticks, so it cannot know which remarks a
        previous tick already carried; without a horizon, arming a watch on a long
        pull request would carry its whole history. Reporting the total is what keeps
        "two remarks" from being mistaken for "two in total".
        """
        old = gh_pr.DEFAULT_REMARK_HORIZON_SECS + 600
        _Forge(
            _core(comments=[self._comment("IC_old", age=old), self._comment("IC_new", age=30)])
        ).install(monkeypatch)
        observation = gh_pr.fetch(_msg())
        assert [r.ident for r in observation.remarks] == ["comment:IC_new"]
        assert observation.remarks_total == 2

    def test_a_remark_with_an_unusable_stamp_is_left_out(self, monkeypatch) -> None:
        """An age that cannot be read is not evidence of freshness.

        A remark of unknown age assumed fresh would be carried on every tick for as
        long as the watch runs, and a watch that cries wolf is turned off.
        """
        _Forge(_core(comments=[self._comment("IC_bad", createdAt="not a date")])).install(
            monkeypatch
        )
        observation = gh_pr.fetch(_msg())
        assert observation.remarks == ()

    def test_bodies_are_clipped_per_item_and_in_total(self, monkeypatch) -> None:
        """The per-item bound alone is a product.

        Six remarks at the item bound is more than the judge's whole state budget, so
        the total is what actually bounds the carry -- and it clips the OLDEST bodies,
        keeping who said something and when even when there is no room for the words.
        """
        comments = [
            self._comment(f"IC_{n}", age=30 + n, body="x" * 5_000)
            for n in range(gh_pr._MAX_REMARKS)
        ]
        _Forge(_core(comments=comments)).install(monkeypatch)
        observation = gh_pr.fetch(_msg())
        assert all(len(r.body) <= gh_pr._MAX_BODY_CHARS for r in observation.remarks)
        assert sum(len(r.body) for r in observation.remarks) <= gh_pr._MAX_TOTAL_BODY_CHARS
        assert all(r.clipped for r in observation.remarks)
        assert all(r.ident for r in observation.remarks), "identity survives a clipped body"

    def test_only_the_newest_remarks_are_carried(self, monkeypatch) -> None:
        """The recent end is what needs an answer.

        A pull request twenty review rounds deep holds hundreds of remarks, and the
        one still waiting on a reply is at the tail.
        """
        comments = [self._comment(f"IC_{n}", age=30 + n * 10) for n in range(20)]
        _Forge(_core(comments=comments)).install(monkeypatch)
        observation = gh_pr.fetch(_msg())
        assert len(observation.remarks) == gh_pr._MAX_REMARKS
        assert [r.ident for r in observation.remarks] == [
            f"comment:IC_{n}" for n in range(gh_pr._MAX_REMARKS)
        ]

    def test_control_characters_are_stripped_from_a_body(self) -> None:
        """Third-party prose reaches a log, a transcript row and a notification.

        A terminal escape sequence in it is stripped where the prose enters the
        process rather than at each of those three readers.
        """
        assert "\x1b" not in gh_pr._clipped_body("before\x1b[31mafter\x00end")[0]
        assert gh_pr._clipped_body("a\n\n\n\n\nb")[0] == "a\n\nb"
        assert gh_pr._clipped_body(None)[0] == ""
        assert gh_pr._clipped_body(12)[0] == ""

    def test_the_retained_buckets_are_bounded_like_the_canonical_record(self) -> None:
        """These identities are third-party and they are KEPT, so they need a bound.

        The facts become the durable monitor record and are rewritten every tick, and a
        fork matrix names its own workflows, so an unbounded list is provider-chosen
        text in the record. The caps are the canonical writer's, because one population
        with two bounds drifts and the reader holding the smaller one disagrees about
        what a whole board is.
        """
        per_bucket = gh_pr.MAX_MONITOR_CHECK_IDENTITIES_PER_BUCKET
        chars = gh_pr.MAX_MONITOR_CHECK_IDENTITY_CHARS
        shared = "w" * (chars + 40)
        rows = [
            gh_pr.CheckRow(f"CI / lane{i:04d}", f"lane{i:04d}", "failing", "")
            for i in range(per_bucket + 25)
        ]
        rows.append(gh_pr.CheckRow(f"{shared}/one", "one", "pending", ""))
        rows.append(gh_pr.CheckRow(f"{shared}/two", "two", "pending", ""))
        observation = _bare_observation(checks=tuple(rows), checks_complete=True)
        checks = observation.as_facts()["checks"]

        assert len(checks["failed"]) == per_bucket, "an over-full bucket is sliced"
        assert all(len(name) <= chars for names in checks.values() for name in names)
        pending = checks["pending"]
        assert len(pending) == 2
        assert len(set(pending)) == 2, "a clip must not collapse two lanes into one"
        assert all(name[-17] == "#" for name in pending), "each keeps a digest suffix"
        assert "checks:incomplete" in checks["unknown"], "truncation is said out loud"

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("sk-" + "a1B2c3D4e5" * 3, "sk-" + "a1B2c3D4e5" * 3),
            ('--password "correct horse battery staple9"', "correct horse battery staple9"),
        ],
        ids=["bare", "quoted"],
    )
    def test_no_check_name_keeps_part_of_a_key_its_cap_crosses(self, key: str, value: str) -> None:
        """A job names itself, and the board goes to the judge. Two caps: one name's own,
        and the longer one of a name with its workflow."""
        assert gate.scrub_reason("", [], unclipped=f"w w {key} end") is not None
        held = [value[i : i + 6] for i in range(len(value) - 5)]
        for place in range(1, len(key)):
            lead = ("w " * 60)[: 119 - place] + " "
            name, _bucket = gh_pr._bucket({"name": lead + key + " end", "conclusion": "FAILURE"})
            assert name.startswith("w w ") and len(name) <= 120
            identity = gh_pr._bounded_check_identity(
                ("w " * 100)[: 199 - place] + " " + key + " end"
            )
            assert len(identity) <= gh_pr.MAX_MONITOR_CHECK_IDENTITY_CHARS
            for sent in (name, identity):
                assert not [part for part in held if part in sent], (place, sent)

    def test_two_long_check_names_stay_two_lanes(self) -> None:
        """The digest of the whole name tells apart what the cut leaves the same."""
        names = {
            gh_pr._bucket({"name": lead + tail, "conclusion": "FAILURE"})[0]
            for lead in ("build " * 25, "x" * 200)
            for tail in ("linux", "windows")
        }
        assert len(names) == 4
        assert gh_pr._bucket({"name": "b" * 120, "state": "success"})[0] == "b" * 120

    def test_a_whole_small_board_is_left_alone(self) -> None:
        """The bound may not invent a truncation marker on a board that fits."""
        observation = _bare_observation(
            checks=(gh_pr.CheckRow("CI / Lint", "Lint", "failing", ""),),
            checks_complete=True,
        )
        checks = observation.as_facts()["checks"]
        assert checks["failed"] == ["CI / Lint"]
        assert "checks:incomplete" not in checks["unknown"]
        assert checks["unknown"] == []

    def test_displaced_rows_do_not_make_a_measured_board_read_short(self) -> None:
        """A displaced row carries no verdict, so any number of them leaves the board whole.

        One cancelled large matrix that was never re-run puts hundreds of rows in the
        displaced bucket while every live lane is still measured. Counting those rows in
        the board-wide overflow test would stamp a fully-read board incomplete, and the
        judge would then be told a lane is unknown that does not exist -- which is the
        outcome ``models.py`` names as forbidden for this population.
        """
        per_bucket = gh_pr.MAX_MONITOR_CHECK_IDENTITIES_PER_BUCKET
        rows = [
            gh_pr.CheckRow(f"CI / stale{i:04d}", f"stale{i:04d}", "noise", "")
            for i in range(per_bucket + 40)
        ]
        rows.append(gh_pr.CheckRow("CI / Lint", "Lint", "passing", ""))
        observation = _bare_observation(checks=tuple(rows), checks_complete=True)
        facts = observation.as_facts()
        checks = facts["checks"]

        assert facts["checks_complete"] is True, "every live lane was measured"
        assert "checks:incomplete" not in checks["unknown"], (
            "the board-wide marker must not be spent on displaced rows -- a reader "
            "would take it for a live lane nobody read"
        )
        assert checks["unknown"] == [], "and no lane may be fabricated in it"
        assert checks["passed"] == ["CI / Lint"]

    def test_an_over_full_displaced_bucket_says_so_inside_itself(self) -> None:
        """Its cut spends the canonical displaced sentinel, not the board-wide one.

        A saturated list with no sentinel reads as the whole list, and the count derived
        from it as the whole count. The sentinel goes inside the bucket because these
        rows carry no verdict, so losing some of them leaves the board fully measured --
        the same trade the canonical writer makes.
        """
        per_bucket = gh_pr.MAX_MONITOR_CHECK_IDENTITIES_PER_BUCKET
        rows = [
            gh_pr.CheckRow(f"CI / stale{i:04d}", f"stale{i:04d}", "noise", "")
            for i in range(per_bucket + 40)
        ]
        observation = _bare_observation(checks=tuple(rows), checks_complete=True)
        facts = observation.as_facts()
        displaced = facts["checks"][models.PULL_REQUEST_SUPERSEDED_CHECK_FIELD]

        assert len(displaced) == per_bucket, "the displaced bucket is cut at the cap"
        assert displaced[-1] == models.PULL_REQUEST_SUPERSEDED_INCOMPLETE_IDENTITY, (
            "the last slot says the list was clipped, in the spelling the compact "
            "reader already knows"
        )
        assert facts["checks_complete"] is True, "and the board stays measured"

    def test_a_displaced_bucket_that_fits_gets_no_sentinel(self) -> None:
        """The cut must not be announced on a bucket that was never cut."""
        observation = _bare_observation(
            checks=(gh_pr.CheckRow("CI / stale", "stale", "noise", ""),),
            checks_complete=True,
        )
        displaced = observation.as_facts()["checks"][models.PULL_REQUEST_SUPERSEDED_CHECK_FIELD]
        assert displaced == ["CI / stale"]
        assert models.PULL_REQUEST_SUPERSEDED_INCOMPLETE_IDENTITY not in displaced

    def test_only_the_clip_marks_a_body_clipped(self) -> None:
        """Normalisation shortens too, so length alone cannot say the body was cut.

        A CRLF pair becomes one newline, a run of blank lines collapses, and outer
        whitespace goes -- so comparing against what the forge returned marks any
        comment written in a web editor as truncated. That flag is durable and renders
        to the judge as a clipped body, which invites a reader to discount prose that
        is in fact complete.
        """
        for whole in (
            "line one\r\nline two\r\nline three",
            "a\n\n\n\n\nb",
            "   padded on both sides   ",
            "plain",
        ):
            text, clipped, digest, _cut = gh_pr._clipped_body(whole)
            assert text, whole
            assert clipped is False, whole
            assert digest, whole

        over = "x " * (gh_pr._MAX_BODY_CHARS // 2 + 5)
        text, clipped, _, _cut = gh_pr._clipped_body(over)
        assert clipped is True, "a body past the limit is genuinely cut"
        assert len(text) == gh_pr._MAX_BODY_CHARS

        exact = "y" * gh_pr._MAX_BODY_CHARS
        _text, clipped, _digest, _cut = gh_pr._clipped_body(exact)
        assert clipped is False, "a body exactly at the limit is not cut"

    def test_the_digest_describes_the_whole_body_not_the_kept_prefix(self) -> None:
        """An edit past the clip boundary has to change the digest, or the wake is lost.

        The kept prefix of a long comment is byte-identical after its tail is edited, so
        a digest taken from the clipped text reads as an unchanged remark -- and the
        reading built from it matches the last one, which suppresses the very wake the
        edit is asking for.
        """
        head = "please look at this" + "x" * gh_pr._MAX_BODY_CHARS
        before_text, before_clipped, before_digest, _cut = gh_pr._clipped_body(
            head + " and the original tail"
        )
        after_text, after_clipped, after_digest, _cut = gh_pr._clipped_body(
            head + " and now it asks for a change"
        )

        assert before_clipped is True and after_clipped is True, "both are past the limit"
        assert before_text == after_text, (
            "the kept prefix is identical, which is exactly why a digest of it cannot "
            "see the edit"
        )
        assert before_digest != after_digest, "the whole-body digest must see the edit"

    def test_an_edited_tail_changes_the_published_remark_digest(self) -> None:
        """The same property through the facts, which is where the core reads it."""
        head = "please look" + "y" * gh_pr._MAX_BODY_CHARS

        def digest_for(body: str) -> str:
            text, clipped, digest, _cut = gh_pr._clipped_body(body)
            remark = gh_pr.Remark(
                kind="comment",
                ident="comment:1",
                author="a-reviewer",
                at="2026-01-01T00:00:00Z",
                age_s=1.0,
                body=text,
                clipped=clipped,
                whole_body_digest=digest,
            )
            observation = _bare_observation(remarks=(remark,))
            return str(observation.as_facts()["remarks"][0]["body_digest"])

        assert digest_for(head + " tail one") != digest_for(
            head + " tail two"
        ), "an edit past the clip must reach the facts the core compares"

    def test_every_string_the_facts_retain_is_bounded(self) -> None:
        """The invariant, walked over the WHOLE dict rather than field by field.

        The facts become the durable monitor record and are re-serialised every tick, so
        any string a third party names is unbounded text on disk until something clips
        it. Four rounds of review on this file each found one more such field, which is
        what a per-field assertion buys: a fifth field added later passes every existing
        test. This walks every string the dict holds, at any depth, so a new one is
        caught by a test nobody has to remember to update.

        The longest legitimate value is a check identity, whose own bound is larger than
        the retained-field bound because it spends room on a collision digest -- so the
        ceiling here is the larger of the two.
        """
        flood = "Z" * 4000
        rows = [gh_pr.CheckRow(f"{flood}/lane{i}", f"lane{i}", "failing", "") for i in range(3)]
        remark = gh_pr.Remark(
            kind="comment",
            ident=f"comment:{flood}",
            author=flood,
            at=flood,
            age_s=1.0,
            verdict=flood,
            body=flood,
            clipped=True,
            whole_body_digest=gh_pr._body_digest(flood),
        )
        observation = _bare_observation(
            state=flood,
            mergeability=flood,
            merge_state=flood,
            review_decision=flood,
            head=flood,
            checks=tuple(rows),
            checks_complete=True,
            remarks=(remark,),
            incomplete=(flood,),
        )
        facts = observation.as_facts()

        ceiling = max(
            gh_pr._MAX_RETAINED_FIELD_CHARS,
            gh_pr.MAX_MONITOR_CHECK_IDENTITY_CHARS,
            gh_pr._MAX_BODY_CHARS,
        )

        def walk(node: object, path: str) -> list[str]:
            if isinstance(node, str):
                return [f"{path} ({len(node)} chars)"] if len(node) > ceiling else []
            if isinstance(node, dict):
                return [b for k, v in node.items() for b in walk(v, f"{path}.{k}")]
            if isinstance(node, (list, tuple)):
                return [b for i, v in enumerate(node) for b in walk(v, f"{path}[{i}]")]
            return []

        unbounded = walk(facts, "facts")
        assert not unbounded, (
            "every string the reading retains must be clipped at the point of retention "
            f"-- these are not: {unbounded}"
        )

        # Control: the flood really was long enough to trip the ceiling, so an empty
        # offender list means the clipping happened rather than that nothing was tested.
        assert len(flood) > ceiling, "the probe value has to exceed the ceiling"
        assert facts["remarks"][0]["id"].startswith("comment:Z"), "and it reached the dict"

    def test_the_total_budget_reclip_keeps_the_whole_body_digest(self) -> None:
        """The second clip must not be mistaken for an edit, nor hide one.

        The total-body budget re-clips a remark that does not fit beside its
        NEIGHBOURS, which is pressure from them rather than a change to its own text.
        Recomputing the digest there would make a busy tick look like every comment had
        been edited, and taking it from the twice-clipped text would hide a real edit
        past that shorter cut. The single-remark path never reaches this branch, so it
        cannot pin either direction.
        """
        long_body = "z" * gh_pr._MAX_BODY_CHARS
        rows = [
            {
                "id": f"IC_{i}",
                "createdAt": _iso(10.0 + i),
                "author": {"login": "a-reviewer"},
                "viewerDidAuthor": False,
                "body": f"{long_body} tail {i}",
            }
            for i in range(6)
        ]
        remarks, _total = gh_pr._remarks(
            {"comments": rows, "reviews": []}, datetime.now(timezone.utc).timestamp()
        )

        reclipped = [r for r in remarks if r.clipped and len(r.body) < gh_pr._MAX_BODY_CHARS]
        assert reclipped, (
            "the total-body budget has to have re-clipped at least one remark, or this "
            "test is not exercising the branch it is about"
        )
        for remark in reclipped:
            body_index = int(remark.ident.split("_")[1])
            whole = f"{long_body} tail {body_index}"
            assert remark.whole_body_digest == gh_pr._body_digest(whole), (
                "a re-clipped remark keeps the digest of its WHOLE body, so neighbour "
                "pressure is not reported as an edit and a real edit is not hidden"
            )
            assert remark.whole_body_digest != gh_pr._body_digest(remark.body)

    def test_a_quiet_tick_leaves_a_digest_of_what_was_screened(self, monkeypatch) -> None:
        """A wrong quiet has to be examinable, and the bodies are gone after the tick.

        Without this the record says a remark existed and nothing about what it said,
        so nobody can check the verdict against the words it was reached on. A digest
        identifies the prose while keeping it out of the durable half.
        """
        said = self._comment("IC_1", body="please rename it")
        forge = _Forge(_core(comments=[said])).install(monkeypatch)
        forge.paginate([])
        facts = gh_pr.fetch(_msg()).as_facts()
        row = facts["remarks"][0]
        assert len(row["body_digest"]) == 12
        assert row["body_digest"] == gh_pr._body_digest("please rename it")
        assert "rename" not in json.dumps(facts), "a digest, never the prose"

    def test_a_remark_with_no_body_gets_no_digest(self, monkeypatch) -> None:
        """An empty body is not a thing to identify, so it gets no identifier."""
        assert gh_pr._body_digest("") == ""

    def test_the_durable_half_carries_no_prose(self, monkeypatch) -> None:
        """The split that keeps review text off the disk.

        ``as_facts`` is what a caller may keep, and it says who spoke and when.
        ``bodies`` is the prose, and it is a separate call so keeping the first cannot
        accidentally keep the second.
        """
        _Forge(_core(comments=[self._comment("IC_1")])).install(monkeypatch)
        observation = gh_pr.fetch(_msg())
        facts = observation.as_facts()
        assert json.dumps(facts, allow_nan=False), "the durable half must be strict JSON"
        assert "please add a guard" not in json.dumps(facts)
        digest = facts["remarks"][0]["body_digest"]
        assert (
            digest and digest not in observation.remarks[0].body
        ), "the record stands in for the body without carrying any of it"
        assert observation.bodies()["comment:IC_1"].startswith("please add a guard")

    def test_an_edited_body_changes_the_record_it_stands_in_for(self, monkeypatch) -> None:
        """Otherwise an edit that asks for something reads as an unchanged subject.

        The body lives for one tick and the digest is what the durable record keeps of
        it, so the digest is the only thing that can tell a reworded comment from the
        same one seen twice.
        """
        _Forge(_core(comments=[self._comment("IC_1")])).install(monkeypatch)
        first = gh_pr.fetch(_msg()).as_facts()["remarks"][0]["body_digest"]
        _Forge(_core(comments=[self._comment("IC_1", body="actually, ship it")])).install(
            monkeypatch
        )
        second = gh_pr.fetch(_msg()).as_facts()["remarks"][0]["body_digest"]
        assert first and second and first != second


class TestTheReadingSpeaksForItself:
    """The status and the terminal facts a caller reads, and nothing it may act on."""

    def test_no_wake_is_emitted_for_a_failing_check(self, monkeypatch) -> None:
        """The whole point: a red lane is a FACT, and what it means is not this
        module's call.

        A reading that decided would be judging the owner's criterion for them, and
        the criterion is the thing that differs between two loops on one board.
        """
        _Forge().install(monkeypatch).paginate([_check("Lint", "FAILURE")])
        probe = gh_pr.PrWatchProbe()
        ctx = types.SimpleNamespace(
            message=_msg(), job=types.SimpleNamespace(id="job-1"), in_process=True
        )
        probe.identity(ctx)
        tick = probe.observe(ctx)
        assert tick.observations == [], "a fetcher emits no wake"
        assert tick.epoch == "a" * 40, "the kernel still gets an epoch, for its own reset"
        assert probe.observation is not None
        assert probe.observation.bucket("failing") == ("Lint",)

    def test_a_merged_pull_request_reads_as_terminal_and_as_merged(self, monkeypatch) -> None:
        """The one mapping a caller acts on, stated as two separate facts.

        A merge and a close are different endings: a close leaves a question --
        reopen or abandon -- and a caller that records both as done tells the owner
        "nothing to do" about the one case that needs them.
        """
        _Forge(_core(state="MERGED", mergedAt="2026-09-25T00:00:00Z")).install(monkeypatch)
        observation = gh_pr.fetch(_msg())
        assert observation.is_terminal and observation.merged
        assert observation.status == gh_pr.STATUS_OK, "nothing is missing from an ended reading"

    def test_a_closed_pull_request_is_terminal_but_not_merged(self, monkeypatch) -> None:
        _Forge(_core(state="CLOSED")).install(monkeypatch)
        observation = gh_pr.fetch(_msg())
        assert observation.is_terminal and not observation.merged

    def test_a_merge_stamp_alone_is_enough(self, monkeypatch) -> None:
        """Two independent signals, so a missing ``state`` cannot hide a merge."""
        _Forge(_core(state="", mergedAt="2026-09-25T00:00:00Z")).install(monkeypatch)
        observation = gh_pr.fetch(_msg())
        assert observation.is_terminal and observation.merged

    def test_an_ended_pull_request_does_not_have_its_board_read(self, monkeypatch) -> None:
        """It runs no more checks, so reading them spends calls to learn nothing."""
        forge = _Forge(_core(state="MERGED")).install(monkeypatch)
        gh_pr.fetch(_msg())
        assert not any("check-runs" in " ".join(argv) for argv in forge.argv)

    def test_an_unreachable_subject_is_never_terminal(self, monkeypatch) -> None:
        """An absence of evidence must not retire a watch.

        This is the direction that matters: a wrongly-terminal reading stops the work
        permanently, and a wrongly-live one costs one more tick.
        """
        forge = _Forge().install(monkeypatch)
        forge.core = [_reply({}, rc=1, stderr="HTTP 503")]
        observation = gh_pr.fetch(_msg())
        assert not observation.is_terminal and not observation.merged

    def test_a_head_that_cannot_be_read_reports_partial(self, monkeypatch) -> None:
        """Without a head there is no board to read, and that is not a calm tick."""
        _Forge(_core(headRefOid="")).install(monkeypatch)
        observation = gh_pr.fetch(_msg())
        assert observation.status == gh_pr.STATUS_PARTIAL
        assert "head revision unknown" in observation.incomplete

    def test_a_nested_response_reads_as_unobservable(self, monkeypatch) -> None:
        """A pathological payload is a failed reading, not an escaped exception."""
        forge = _Forge().install(monkeypatch)
        forge.core = [_reply("[" * 3_000 + "]" * 3_000)]
        observation = gh_pr.fetch(_msg())
        assert observation.status == gh_pr.STATUS_UNAVAILABLE

    def test_an_unreadable_reading_is_a_failed_tick_for_the_kernel(self, monkeypatch) -> None:
        """The kernel's consecutive-failure backstop is what reports a blind watch.

        That is state a stateless reading cannot hold, and it is the reason the kernel
        is still in the path at all.
        """
        forge = _Forge().install(monkeypatch)
        forge.core = [_reply({}, rc=1, stderr="HTTP 503")]
        probe = gh_pr.PrWatchProbe()
        ctx = types.SimpleNamespace(
            message=_msg(), job=types.SimpleNamespace(id="job-1"), in_process=True
        )
        probe.identity(ctx)
        assert probe.observe(ctx).fetch_ok is False

    def test_the_facts_use_the_key_names_the_other_reader_already_publishes(
        self, monkeypatch
    ) -> None:
        """One spelling for the two readers, so a consumer needs no second one."""
        _Forge().install(monkeypatch).paginate([_check("Lint", "FAILURE")])
        facts = gh_pr.fetch(_msg()).as_facts()
        for key in ("state", "mergeability", "review_decision", "head_revision", "checks"):
            assert key in facts
        assert facts["checks"]["failed"] == ["Lint"]
        assert facts["observation_status"] == gh_pr.STATUS_OK


class TestTheRetiredScriptDriverIsRefusedAndKept:
    """A watch driven from a subprocess is refused, and its job is kept.

    The judge that decides a wake runs in the gateway, so a script cron holding a
    copy of the retired driver can reach this probe but never reach a decision.
    Refusing on every tick is the answer, because the scheduler counts a raising job:
    the message lands in ``last_error`` and the job is auto-paused, still listed,
    saying what to arm instead. Deleting it would take the only durable record that
    the watch existed.
    """

    def test_a_script_context_is_refused_without_ending_the_job(self) -> None:
        """The exception TYPE is the behaviour, not an implementation detail.

        ``irq.run`` turns a ``ValueError`` from ``identity`` into ``Done``, and the
        scheduler answers ``Done`` by deleting the job. Anything else propagates and
        is counted as a failure instead, which is what auto-pauses it.
        """
        probe = gh_pr.PrWatchProbe()
        ctx = types.SimpleNamespace(message=_msg(), job=types.SimpleNamespace(id="cron-1"))
        with pytest.raises(RuntimeError) as caught:
            irq.run(ctx, probe)
        assert not isinstance(caught.value, irq.Done), "Done would delete the job record"
        assert not isinstance(caught.value, ValueError), "a ValueError is converted to Done"
        assert "retired" in str(caught.value)
        assert "monitor_start" in str(caught.value), "the message names what to arm instead"

    def test_a_malformed_message_still_ends_the_job(self) -> None:
        """The two refusals are not the same refusal.

        A watch driven the wrong way is recoverable by re-arming it, so its record is
        worth keeping. A cron message that can never parse names no pull request to
        watch, so there is nothing to re-arm and nothing to keep.
        """
        probe = gh_pr.PrWatchProbe()
        ctx = types.SimpleNamespace(
            message="not json at all", job=types.SimpleNamespace(id="cron-2"), in_process=True
        )
        with pytest.raises(irq.Done):
            irq.run(ctx, probe)

    def test_the_in_process_driver_is_unaffected(self, monkeypatch) -> None:
        """The same refusal must not reach the driver the judge does run behind."""
        _Forge().install(monkeypatch).paginate([_check("Lint", "FAILURE")])
        probe = gh_pr.PrWatchProbe()
        verdict = irq.poll("loop-1", _msg(), probe)
        assert verdict.outcome is not irq.Outcome.TERMINAL
        assert probe.observation is not None
        assert probe.observation.bucket("failing") == ("Lint",)
