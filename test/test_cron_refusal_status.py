"""A cron run's security-gate refusals must reach its status, not just the audit log.

The model still returns plausible prose when a tool is blocked, so the reply text
cannot carry the verdict. A run whose EVERY call was blocked records a failure (a
success would reset ``consecutive_failures`` and keep auto-pause out of reach). A
run whose SOME call was blocked is reported as not ``ok`` and names the lost call,
but spends no failure budget, since the calls that ran prove the job can work.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.cron import _AUTO_PAUSE_THRESHOLD, CronJob, CronSchedule

# (title, approved, security_blocked[, reason[, hook_refused]]) entries a turn's
# tool gate reports.
GateScript = list[
    tuple[str, bool, bool] | tuple[str, bool, bool, str] | tuple[str, bool, bool, str, bool]
]

# The two refusal classes the verdict must treat differently.
BLOCKED = ("rm -rf /", False, True)
UNAPPROVED = ("Read README.md", False, False)
APPROVED = ("Read README.md", True, False)


def _run_cron_runs(
    gate: GateScript,
    runs: int = 1,
    approval_mode: str = "",
    agent_sequence: list[str] | None = None,
    per_agent: dict[str, GateScript] | None = None,
    job: CronJob | None = None,
    deliver_raises: bool = False,
    dashboard: MagicMock | None = None,
) -> CronJob:
    """Drive the real ``_cron_callback`` *runs* times, replaying *gate* each turn.

    *per_agent* overrides *gate* for named agents, so a per-agent tally and a
    run-scoped one can be told apart. *job* reuses a job across calls, since a
    fresh job's counter reads 0 either way. *dashboard* stands in for
    ``dashboard_state`` so a test can read what the bell was told.
    """
    from kiro_crew.slack.gateway import GatewayOrchestrator

    gw = GatewayOrchestrator.__new__(GatewayOrchestrator)
    gw.sessions = MagicMock()
    gw.sessions.get_pid = MagicMock(return_value=None)
    gw.ctx_builder = MagicMock()
    gw.slack = MagicMock()
    # No DM resolves, so the Slack leg logs "no channel" instead of raising
    # into a second bell notification the assertions would have to skip.
    gw.slack.open_dm = AsyncMock(return_value=None)
    gw.conv_log = None
    gw.dashboard_state = dashboard
    gw._owner_id = "U000"
    gw.subagent_mgr = None
    gw._cron_injecting = {}
    gw._cron_runs_holding = set()
    gw._no_crons = False
    gw.sessions.get_or_create = AsyncMock(return_value=(MagicMock(), True, False))
    gw.sessions.release = MagicMock()
    gw.sessions.reset = AsyncMock()
    gw.sessions.cancel_current = AsyncMock()
    gw.ctx_builder.build_message = MagicMock(return_value=("msg", None))
    gw.ctx_builder.hooks = MagicMock()
    gw._interactive_approval = MagicMock(return_value="interactive_cb")
    if deliver_raises:
        # Fails the dashboard history read that runs AFTER the gate verdict and
        # is NOT wrapped in a local handler (the Slack post below it is), so the
        # enclosing handler sees an exception on a run the verdict already
        # counted. This is the reachable shape of the double count.
        ds = MagicMock()
        ds.has_slot = MagicMock(return_value=True)
        # No tab bound yet: prefetch_cron_history skips the read for a bound one.
        ds.get_slot = MagicMock(return_value=None)
        ds.conversation_log.read_messages = MagicMock(
            side_effect=RuntimeError("history read failed")
        )
        gw.dashboard_state = ds

    seq = list(agent_sequence or [])
    turn = {"n": 0}

    async def fake_stream(client, msg, **kwargs):
        report: Callable[..., None] | None = kwargs.get("on_tool_gate")
        assert report is not None, "the cron path must observe its tool-gate decisions"
        script = gate
        if per_agent and seq:
            script = per_agent.get(seq[turn["n"] % len(seq)], gate)
        turn["n"] += 1
        for entry in script:
            report(*entry)
        # A blocked turn still produces prose — that is the whole problem.
        return "I was unable to complete the requested changes."

    if job is None:
        job = CronJob(
            id="g1",
            name="selfheal",
            message="go",
            schedule=CronSchedule(kind="every", every_secs=900),
            approval_mode=approval_mode,
            agent_sequence=seq,
        )

    captured_cb = None

    with (
        patch("kiro_crew.slack.gateway.stream_and_collect", fake_stream),
        patch("kiro_crew.slack.gateway.CronService") as mock_cron_cls,
    ):

        def capture_cron(on_job=None, **kw):
            nonlocal captured_cb
            captured_cb = on_job
            svc = MagicMock()
            svc.start = AsyncMock()
            return svc

        mock_cron_cls.create = AsyncMock(side_effect=capture_cron)

        async def _init_and_run():
            await gw._init_cron()
            assert captured_cb is not None
            for _ in range(runs):
                await captured_cb(job)

        asyncio.run(_init_and_run())

    return job


def test_a_fully_blocked_run_records_error() -> None:
    job = _run_cron_runs([BLOCKED, ("cat ~/.ssh/id_rsa", False, True)])

    assert job.last_status == "error", "a run that accomplished nothing recorded success"
    assert job.consecutive_failures == 1
    assert "blocked by the security gate" in job.last_error


def test_a_fully_blocked_run_names_the_refused_count() -> None:
    """The operator has to be able to tell WHY the job failed from the job list."""
    job = _run_cron_runs([("a", False, True), ("b", False, True), ("c", False, True)])

    assert "all 3 tool call(s) blocked" in job.last_error


def test_a_run_that_got_one_tool_through_spends_no_failure_budget() -> None:
    """Blocked-then-adapted must not march the job toward auto-pause.

    The run is still reported (see the partial-block tests below): the refused
    call's work did not happen, so the status is not ``ok``. What this pins is
    that the failure COUNTER stays put -- the approved call proves the job can
    work, and counting it would auto-pause a healthy job.
    """
    job = _run_cron_runs([BLOCKED, APPROVED], runs=_AUTO_PAUSE_THRESHOLD)

    assert job.consecutive_failures == 0
    assert job.auto_paused is False
    assert job.enabled is True


def test_a_tool_free_run_is_still_a_success() -> None:
    """Plenty of crons only summarize or notify. No gate decisions must read as clean."""
    job = _run_cron_runs([])

    assert job.last_status != "error"
    assert job.consecutive_failures == 0


def test_an_unapproved_run_is_not_a_failure() -> None:
    """An unattended cron's approval request deny-fasts on a timeout, arriving
    unapproved but not security-blocked. Counting it would fail — and after
    five runs durably auto-pause — a job whose only problem is that no approver
    was present, and the fire-time governance denials in the same function
    deliberately keep policy state out of the failure counter for this reason.
    The run is still not ``ok``: no call ran, so it did not succeed.
    """
    job = _run_cron_runs([UNAPPROVED], runs=_AUTO_PAUSE_THRESHOLD)

    assert job.last_status == "error"
    assert job.consecutive_failures == 0
    assert job.auto_paused is False
    assert job.enabled is True


def test_a_mixed_refusal_run_is_not_a_failure() -> None:
    """A security block ALONGSIDE an unresolved refusal proves nothing.

    The unresolved tool might run under a looser policy or with an approver, so
    counting the run would auto-pause a healthy job. Only the counter is pinned here.
    """
    job = _run_cron_runs([BLOCKED, UNAPPROVED], runs=_AUTO_PAUSE_THRESHOLD)

    assert job.consecutive_failures == 0
    assert job.auto_paused is False
    assert job.enabled is True
    assert "1 of 2 tool call(s) blocked" in (job.last_error or "")


def test_a_blocked_run_counts_once_even_when_delivery_fails() -> None:
    """One run must move the failure counter by exactly one.

    A blocked turn whose dashboard history read then fails reaches both the gate
    verdict and the enclosing handler; counting twice would auto-pause in three runs.

    The handler re-raises after counting (so ``CronService._execute`` learns the
    run failed), so the job is created here to survive the raise.
    """
    job = CronJob(
        id="g1",
        name="selfheal",
        message="go",
        schedule=CronSchedule(kind="every", every_secs=900),
    )

    with pytest.raises(RuntimeError, match="history read failed"):
        _run_cron_runs([("Read /etc/shadow", False, True)], job=job, deliver_raises=True)

    assert (
        job.consecutive_failures == 1
    ), f"a single blocked run was counted {job.consecutive_failures} times"


def test_clearing_an_auto_pause_re_enables_the_job() -> None:
    """``enabled`` is not independent state, so it must move with the pause.

    ``_record_is_enabled`` reconstructs it on load as ``not user_paused and not
    auto_paused``. A job left disabled-but-not-auto-paused is paused in memory
    and enabled on disk, so it stays stopped until a restart silently resumes
    it — the surprise a manual run on an auto-paused job can create.
    """
    job = CronJob(
        id="g1",
        name="selfheal",
        message="go",
        schedule=CronSchedule(kind="every", every_secs=900),
    )
    job.auto_paused = True
    job.enabled = False

    job.record_success()

    assert job.auto_paused is False
    assert job.enabled is True, "a cleared auto-pause left the job stopped until a restart"


def test_clearing_an_auto_pause_respects_a_user_pause() -> None:
    """Re-enabling a job the user paused is the user's action, not a run's."""
    job = CronJob(
        id="g1",
        name="selfheal",
        message="go",
        schedule=CronSchedule(kind="every", every_secs=900),
    )
    job.auto_paused = True
    job.enabled = False
    job.user_paused = True

    job.record_success()

    assert job.auto_paused is False
    assert job.enabled is False, "a success overrode the user's own pause"


def test_a_success_leaves_the_persisted_enabled_invariant_intact() -> None:
    """The in-memory flag must agree with what a reload would compute."""
    job = CronJob(
        id="g1",
        name="selfheal",
        message="go",
        schedule=CronSchedule(kind="every", every_secs=900),
    )
    job.auto_paused = True
    job.enabled = False

    job.record_success()

    assert job.enabled == (not job.user_paused and not job.auto_paused)


def test_repeated_fully_blocked_runs_auto_pause_the_job() -> None:
    """A job that cannot succeed stops re-firing once it crosses the threshold."""
    job = _run_cron_runs([BLOCKED], runs=_AUTO_PAUSE_THRESHOLD)

    assert job.consecutive_failures == _AUTO_PAUSE_THRESHOLD
    assert job.auto_paused is True
    assert job.enabled is False


def test_one_run_short_of_the_threshold_stays_enabled() -> None:
    """The guard must not fire early — that would pause healthy-but-flaky jobs."""
    job = _run_cron_runs([BLOCKED], runs=_AUTO_PAUSE_THRESHOLD - 1)

    assert job.auto_paused is False
    assert job.enabled is True


def test_a_success_after_blocked_runs_clears_the_counter() -> None:
    """Recovery works: a job is not permanently marked once it succeeds again.

    The clean run reuses the SAME job — a fresh one reads 0 either way, so it
    would assert nothing about the success arm.
    """
    job = _run_cron_runs([BLOCKED], runs=2)
    assert job.consecutive_failures == 2

    _run_cron_runs([APPROVED], job=job)
    assert job.consecutive_failures == 0


def test_auto_mode_applies_the_verdict_too() -> None:
    """approval_mode="auto" takes the AUTO_APPROVE branch, which still passes
    on_tool_gate and still applies the verdict. The always-enforced deny checks
    that make a refusal reachable there live in _resolve_permission, which this
    harness replaces — test_llm_helpers_tool_gate covers that half."""
    job = _run_cron_runs([BLOCKED], approval_mode="auto")

    assert job.last_status == "error"
    assert job.consecutive_failures == 1


def _slotless_dashboard() -> MagicMock:
    """A ``dashboard_state`` double with no cron slot and no conversation log,
    so the delivery path takes the plain bell branch and ``notify`` records
    exactly what the user is shown."""
    ds = MagicMock()
    ds.has_slot = MagicMock(return_value=False)
    ds.conversation_log = None
    return ds


# The reporter's shape: many calls approved, the final document write refused
# by the input-tier scan. The model's prose still says the note was written.
REFUSED_WRITE = ("Write /vault/daily/2026-08-28.md", False, True)


class TestPartialBlock:
    """A run that lost ONE call among many must say so.

    A model whose final write was refused reports it as done, so the status must
    not be ``ok`` and the delivery names the refused call; the budget does not move.
    """

    def test_a_partially_blocked_run_is_not_ok(self) -> None:
        job = _run_cron_runs([APPROVED, APPROVED, REFUSED_WRITE])

        assert job.last_status == "error", "a run that lost a write recorded success"

    def test_the_reason_names_the_refused_tool_and_the_proportion(self) -> None:
        """The cron row must tell the operator WHICH call was lost, and that
        the rest ran -- the wording an all-blocked run uses would say the job
        did nothing."""
        job = _run_cron_runs([APPROVED, APPROVED, REFUSED_WRITE])

        assert job.last_error is not None
        assert "1 of 3 tool call(s) blocked by the security gate" in job.last_error
        assert "Write /vault/daily/2026-08-28.md" in job.last_error
        assert "all " not in job.last_error

    def test_a_partial_block_spends_no_failure_budget(self) -> None:
        """The approved calls prove the job can work. Counting the run would
        auto-pause, after five, a job that does most of its work every time."""
        job = _run_cron_runs([APPROVED, REFUSED_WRITE], runs=_AUTO_PAUSE_THRESHOLD)

        assert job.consecutive_failures == 0
        assert job.auto_paused is False
        assert job.enabled is True

    def test_a_partial_block_does_not_reset_a_failure_streak(self) -> None:
        """Not a success either: a streak of fully blocked runs must not be
        wiped by a run that still lost a call, or a job alternating between the
        two shapes could never reach auto-pause."""
        job = _run_cron_runs([BLOCKED], runs=2)
        assert job.consecutive_failures == 2

        _run_cron_runs([APPROVED, REFUSED_WRITE], job=job)

        assert job.consecutive_failures == 2

    def test_the_notification_names_the_refused_tool(self) -> None:
        """The bell body is the result text, so the banner has to be IN the
        result: the user reads the refusal beside the prose that claims the
        work was done, on every surface the result reaches."""
        ds = _slotless_dashboard()
        job = _run_cron_runs([APPROVED, REFUSED_WRITE], dashboard=ds)

        assert ds.notify.call_count == 1
        _kind, _title, body = ds.notify.call_args.args[:3]
        assert body.startswith("Blocked: 1 of 2 tool call(s) blocked by the security gate")
        assert "Write /vault/daily/2026-08-28.md" in body
        assert "I was unable to complete" in body, "the model's own prose was dropped"
        assert job.last_result is not None
        assert job.last_result.startswith("Blocked: "), "the stored result lost the banner"

    def test_an_all_approved_run_is_unchanged(self) -> None:
        """The control: a clean run stays ``ok``, records a success, and its
        delivery carries no banner."""
        ds = _slotless_dashboard()
        job = _run_cron_runs([APPROVED, APPROVED], dashboard=ds)

        assert job.last_status != "error"
        assert job.last_error is None
        assert job.consecutive_failures == 0
        body = ds.notify.call_args.args[2]
        assert not body.startswith("Blocked: ")
        assert "blocked by the security gate" not in body

    def test_an_all_blocked_run_keeps_the_failure_path(self) -> None:
        """The control on the other side: total blocks still count, still use
        the ``all N`` wording, and are not additionally bannered -- their
        verdict is the failure alert."""
        ds = _slotless_dashboard()
        job = _run_cron_runs([BLOCKED, ("cat ~/.ssh/id_rsa", False, True)], dashboard=ds)

        assert job.last_status == "error"
        assert job.consecutive_failures == 1
        assert job.last_error is not None
        assert job.last_error.startswith("all 2 tool call(s) blocked")
        body = ds.notify.call_args.args[2]
        assert not body.startswith("Blocked: ")

    def test_a_partial_block_reaches_the_sequential_path(self) -> None:
        """Both agent paths share the verdict AND the banner."""
        job = _run_cron_runs(
            [],
            agent_sequence=["researcher", "writer"],
            per_agent={"researcher": [APPROVED], "writer": [REFUSED_WRITE]},
        )

        assert job.last_status == "error"
        assert job.last_error is not None
        assert "1 of 2 tool call(s) blocked" in job.last_error
        assert job.last_result is not None
        assert job.last_result.startswith("Blocked: 1 of 2 tool call(s) blocked")
        assert job.consecutive_failures == 0

    def test_the_reason_is_capped_and_names_at_most_three(self) -> None:
        """Titles are LLM-authored; a run that tripped the gate many times
        still reads as one bounded line."""
        many = [(f"Write /vault/note-{i}.md", False, True) for i in range(6)]
        job = _run_cron_runs([APPROVED, *many])

        assert job.last_error is not None
        assert "6 of 7 tool call(s) blocked" in job.last_error
        assert "note-2.md" in job.last_error
        assert "note-3.md" not in job.last_error
        assert len(job.last_error) <= 500

    def test_a_refused_title_cannot_page_the_channel(self) -> None:
        """Titles are LLM-authored and the banner lands in the result body,
        which the Slack leg posts as parsed mrkdwn. A refused call titled
        ``<!channel>`` must reach every surface with the mention broken, in
        the reason and in the delivered body alike."""
        ds = _slotless_dashboard()
        paged = ("Write /vault/x.md # <!channel> <!here> @everyone", False, True)
        job = _run_cron_runs([APPROVED, paged], dashboard=ds)

        body = ds.notify.call_args.args[2]
        assert job.last_error is not None
        for surface in (job.last_error, body):
            assert "<!channel>" not in surface
            assert "<!here>" not in surface
            assert "@everyone" not in surface
            assert "<\u200b!channel>" in surface, "the title was dropped, not defanged"
        assert "Write /vault/x.md" in job.last_error

    def test_the_schedule_page_tells_a_partial_block_from_a_total_one(self) -> None:
        """The Schedule page shows this arm as "Partial" rather than "Error",
        while ``last_status`` stays ``error``. It recognises the arm by the
        opening of the reason this arm writes, a pattern it reads from
        ``website/src/lib/backendPhrases.json`` (backend prose the UI matches),
        so the pattern must match every partial reason and no total one --
        otherwise a reworded summary silently turns the badge back into
        "Error", or a run that did nothing reads as partial."""
        phrases = json.loads(
            (Path(__file__).resolve().parents[1] / "website/src/lib/backendPhrases.json").read_text(
                encoding="utf-8"
            )
        )
        pattern = re.compile(phrases["cronPartialGateBlockPattern"])

        partial_runs = (
            [APPROVED, APPROVED, REFUSED_WRITE],
            # An unresolved call beside the refusal keeps the run's capability
            # unknown, so it is the partial arm too, with no approved call.
            [UNAPPROVED, BLOCKED],
            # More refusals than the summary names; the head still carries the count.
            [APPROVED, *[(f"Write /vault/note-{i}.md", False, True) for i in range(6)]],
            # Calls a refused hook blocked are named after the security part.
            [APPROVED, BLOCKED, HOOK_NOT_RUN],
        )
        for gate in partial_runs:
            job = _run_cron_runs(gate)
            assert job.last_status == "error", gate
            assert job.last_error is not None and pattern.match(job.last_error), job.last_error

        total = _run_cron_runs([BLOCKED, ("cat ~/.ssh/id_rsa", False, True)])
        assert total.last_status == "error"
        assert total.last_error is not None and not pattern.match(total.last_error)


# Refusals that arrive unapproved but not security-blocked, each with the
# reason the gate records for it. A rejected or timed-out approval records none.
POLICY_DENIED = ("Write /vault/a.md", False, False, "Denied by governance profile: no writes\nnote")
HOOK_REFUSED = ("Bash ls /vault", False, False, "Refused by the agent spec's PreToolUse hook")
TIMED_OUT = ("Read /vault/b.md", False, False, "")
APPROVAL_FIELD = "This job's Approval field on the Schedule page sets which calls ask."


class TestUnapprovedRun:
    """A run whose every call was refused, none of them by the security gate,
    did nothing, so it is not ``ok``. A policy state or an absent approver says
    nothing about the job, so the failure budget does not move either."""

    @pytest.mark.parametrize(
        "gate",
        [[UNAPPROVED], [POLICY_DENIED], [HOOK_REFUSED], [TIMED_OUT, POLICY_DENIED, HOOK_REFUSED]],
        ids=["unapproved", "policy-deny", "spec-hook", "mixed"],
    )
    def test_a_run_with_no_approved_call_records_error(self, gate: GateScript) -> None:
        job = _run_cron_runs(gate)

        assert job.last_status == "error", "a run in which no call ran recorded ok"
        assert job.consecutive_failures == 0

    def test_it_spends_no_failure_budget(self) -> None:
        job = _run_cron_runs([POLICY_DENIED, HOOK_REFUSED], runs=_AUTO_PAUSE_THRESHOLD)

        assert job.consecutive_failures == 0
        assert job.auto_paused is False
        assert job.enabled is True

    def test_it_does_not_reset_a_failure_streak(self) -> None:
        """Not a success: a streak of fully blocked runs survives it."""
        job = _run_cron_runs([BLOCKED], runs=2)
        assert job.consecutive_failures == 2

        _run_cron_runs([POLICY_DENIED], job=job)

        assert job.consecutive_failures == 2
        assert job.last_status == "error"

    def test_the_reason_names_each_call_with_its_refusal_text(self) -> None:
        job = _run_cron_runs([POLICY_DENIED, HOOK_REFUSED, TIMED_OUT])

        assert job.last_error is not None
        assert "Write /vault/a.md (Denied by governance profile: no writes)" in job.last_error
        assert "Bash ls /vault (Refused by the agent spec's PreToolUse hook)" in job.last_error
        assert "Read /vault/b.md (not approved)" in job.last_error
        assert "note" not in job.last_error, "only the first line of a reason is the rule"

    def test_the_reason_names_at_most_three(self) -> None:
        many = [(f"Write /vault/note-{i}.md", False, False, "") for i in range(6)]
        job = _run_cron_runs(many)

        assert job.last_error is not None
        assert "6 tool call(s)" in job.last_error
        assert "note-2.md" in job.last_error
        assert "note-3.md" not in job.last_error
        assert len(job.last_error) <= 500

    def test_the_schedule_page_shows_it_as_error_not_partial(self) -> None:
        phrases = json.loads(
            (Path(__file__).resolve().parents[1] / "website/src/lib/backendPhrases.json").read_text(
                encoding="utf-8"
            )
        )
        pattern = re.compile(phrases["cronPartialGateBlockPattern"])

        job = _run_cron_runs([POLICY_DENIED, TIMED_OUT])

        assert job.last_error is not None
        assert not pattern.match(job.last_error), job.last_error
        assert "blocked by the security gate" not in job.last_error

    def test_the_notification_names_the_refused_calls(self) -> None:
        ds = _slotless_dashboard()
        job = _run_cron_runs([POLICY_DENIED, TIMED_OUT], dashboard=ds)

        assert ds.notify.call_count == 1
        body = ds.notify.call_args.args[2]
        assert job.last_error is not None
        assert body.startswith(f"Blocked: {job.last_error}"), "the banner and last_error disagree"
        assert "I was unable to complete" in body, "the model's own prose was dropped"
        assert job.last_result is not None and job.last_result.startswith("Blocked: ")

    @pytest.mark.parametrize(
        ("gate", "named"),
        [
            ([TIMED_OUT], True),
            ([("Read /vault/b.md", False, False, "waiting for approval")], True),
            # The unanswered call is past the three the line names.
            ([POLICY_DENIED, POLICY_DENIED, POLICY_DENIED, TIMED_OUT], True),
            ([POLICY_DENIED], False),
            ([HOOK_REFUSED], False),
            # The field does not help the call a rule blocked.
            ([BLOCKED, TIMED_OUT], False),
            ([APPROVED, TIMED_OUT], False),
        ],
        ids=["expired", "card-open", "fourth", "policy", "hook", "security", "one-ran"],
    )
    @pytest.mark.parametrize("agents", [None, ["researcher"]], ids=["single", "sequence"])
    def test_the_line_names_the_approval_field_when_nobody_approved(
        self, gate: GateScript, named: bool, agents: list[str] | None
    ) -> None:
        job = _run_cron_runs(gate, agent_sequence=agents)

        assert job.last_result is not None
        line = job.last_result.split("\n", 1)[0]
        assert line.endswith(f"did not happen. {APPROVAL_FIELD}") is named, line
        assert (APPROVAL_FIELD in job.last_result) is named
        assert APPROVAL_FIELD not in (job.last_error or "")

    def test_a_batch_guard_deferral_does_not_name_the_approval_field(self) -> None:
        """It carries no reason either, but nobody was asked."""
        from kiro_crew.slack.gateway import _annotate_partial_block, _GateTally

        tally = _GateTally()
        tally.note("Write /vault/a.md", False, False, deferred=True)

        text = _annotate_partial_block("prose", tally)
        assert text.startswith("Blocked: none of 1 tool call(s) ran")
        assert APPROVAL_FIELD not in text

    def test_it_reaches_the_sequential_path(self) -> None:
        job = _run_cron_runs(
            [],
            agent_sequence=["researcher", "writer"],
            per_agent={"researcher": [TIMED_OUT], "writer": [POLICY_DENIED]},
        )

        assert job.last_status == "error"
        assert job.consecutive_failures == 0
        assert job.last_error is not None and "Write /vault/a.md" in job.last_error
        assert job.last_result is not None and job.last_result.startswith("Blocked: ")

    def test_one_approved_call_keeps_the_run_ok(self) -> None:
        """The control: an approved call beside an unapproved one is unchanged."""
        ds = _slotless_dashboard()
        job = _run_cron_runs([APPROVED, POLICY_DENIED], dashboard=ds)

        assert job.last_status != "error"
        assert job.last_error is None
        assert not ds.notify.call_args.args[2].startswith("Blocked: ")

    def test_a_tool_free_run_stays_ok(self) -> None:
        job = _run_cron_runs([])

        assert job.last_status != "error"
        assert job.last_error is None


class TestLostCallBesideAnApprovedCall:
    """A call lost to a rejected or unanswered approval or a governance denial,
    beside a call that ran, keeps the run ``ok``, and its delivered result still
    names that call: the model's prose may report the lost step as done."""

    @pytest.mark.parametrize(
        ("gate", "named"),
        [
            ([APPROVED, UNAPPROVED], "Read README.md (not approved)"),
            ([APPROVED, TIMED_OUT], "Read /vault/b.md (not approved)"),
            (
                [APPROVED, POLICY_DENIED],
                "Write /vault/a.md (Denied by governance profile: no writes)",
            ),
        ],
        ids=["unapproved", "timed-out", "policy-deny"],
    )
    def test_the_result_names_the_lost_call(self, gate: GateScript, named: str) -> None:
        ds = _slotless_dashboard()
        job = _run_cron_runs(gate, dashboard=ds)

        line = f"1 of 2 tool call(s) did not run, refused or not approved: {named}."
        body = ds.notify.call_args.args[2]
        assert body.startswith(line + "\n\n"), body
        assert "I was unable to complete" in body, "the model's own prose was dropped"
        assert job.last_result is not None and job.last_result.startswith(line)

    def test_its_status_and_counters_stay_those_of_a_success(self) -> None:
        job = _run_cron_runs([APPROVED, TIMED_OUT], runs=_AUTO_PAUSE_THRESHOLD)

        assert job.last_status != "error"
        assert job.last_error is None
        assert job.consecutive_failures == 0
        assert job.auto_paused is False

    def test_a_fully_approved_run_gets_no_line(self) -> None:
        job = _run_cron_runs([APPROVED, APPROVED])

        assert job.last_result is not None
        assert "did not run" not in job.last_result

    def test_a_lost_title_cannot_page_the_channel(self) -> None:
        job = _run_cron_runs([APPROVED, ("<!channel> Read notes.md", False, False)])

        assert job.last_result is not None
        first = job.last_result.split("\n", 1)[0]
        assert first.startswith("1 of 2 tool call(s) did not run"), first
        assert "Read notes.md" in first
        assert "<!channel>" not in first

    def test_a_lost_title_is_never_an_attachment(self) -> None:
        """A Slack delivery uploads the local images its text references, so
        an image in a lost call's title must reach the line as literal text."""
        from kiro_crew.messaging.outbound_files import iter_local_refs
        from kiro_crew.slack.gateway import _annotate_partial_block, _GateTally

        tally = _GateTally()
        tally.note(*APPROVED)
        tally.note("Read ![x](/abs/path/a.png)", False, False, "see ![y](/abs/path/b.png)")

        text = _annotate_partial_block("prose", tally)
        assert iter_local_refs(text) == []
        named = "Read ![x](/abs/path/a.png) (see ![y](/abs/path/b.png))"
        assert named in text.replace("\u200b", "")


# A call blocked because a policy refused to run the spec hook that guards it,
# with the reason the spec floor records for it.
HOOK_NOT_RUN = (
    "Read File",
    False,
    False,
    "a1 spec hook (PreToolUse #2): Blocked by governance policy: profile denies: capability disabled",
    True,
)
HOOK_NOT_RUN_NAMED = (
    "Read File (a1 spec hook (PreToolUse #2): Blocked by governance policy: "
    "profile denies: capability disabled)"
)
HOOK_NOT_RUN_HEAD = "blocked because policy refused to run a hook: "


class TestRefusedHookBesideAnApprovedCall:
    """A run that lost calls because a policy refused to run their spec hook is
    not ``ok``, even when another call ran: the hook never gave a verdict, so
    the same calls are lost on every run. A policy state says nothing about the
    job, so the failure budget does not move either."""

    def test_the_run_records_error(self) -> None:
        job = _run_cron_runs([HOOK_NOT_RUN, APPROVED, HOOK_NOT_RUN])

        assert job.last_status == "error", "a run that lost its reads recorded ok"
        assert job.consecutive_failures == 0

    def test_the_reason_names_those_calls_with_the_hook(self) -> None:
        job = _run_cron_runs([HOOK_NOT_RUN, APPROVED, HOOK_NOT_RUN])

        assert job.last_error == (
            f"2 of 3 tool call(s) {HOOK_NOT_RUN_HEAD}{HOOK_NOT_RUN_NAMED}, {HOOK_NOT_RUN_NAMED}"
        )

    def test_another_unresolved_call_is_counted_but_not_named(self) -> None:
        job = _run_cron_runs([APPROVED, HOOK_NOT_RUN, POLICY_DENIED, TIMED_OUT])

        assert job.last_error == f"1 of 4 tool call(s) {HOOK_NOT_RUN_HEAD}{HOOK_NOT_RUN_NAMED}"

    def test_it_spends_no_failure_budget(self) -> None:
        job = _run_cron_runs([APPROVED, HOOK_NOT_RUN], runs=_AUTO_PAUSE_THRESHOLD)

        assert job.consecutive_failures == 0
        assert job.auto_paused is False
        assert job.enabled is True

    def test_it_does_not_reset_a_failure_streak(self) -> None:
        job = _run_cron_runs([BLOCKED], runs=2)
        assert job.consecutive_failures == 2

        _run_cron_runs([APPROVED, HOOK_NOT_RUN], job=job)

        assert job.consecutive_failures == 2
        assert job.last_status == "error"

    def test_the_notification_names_the_lost_calls(self) -> None:
        ds = _slotless_dashboard()
        job = _run_cron_runs([APPROVED, HOOK_NOT_RUN], dashboard=ds)

        assert ds.notify.call_count == 1
        body = ds.notify.call_args.args[2]
        assert job.last_error is not None
        assert body.startswith(f"Blocked: {job.last_error}"), "the banner and last_error disagree"
        assert "I was unable to complete" in body, "the model's own prose was dropped"

    def test_the_schedule_page_shows_it_as_error_not_partial(self) -> None:
        phrases = json.loads(
            (Path(__file__).resolve().parents[1] / "website/src/lib/backendPhrases.json").read_text(
                encoding="utf-8"
            )
        )
        pattern = re.compile(phrases["cronPartialGateBlockPattern"])

        job = _run_cron_runs([APPROVED, HOOK_NOT_RUN])

        assert job.last_error is not None
        assert not pattern.match(job.last_error), job.last_error

    def test_it_reaches_the_sequential_path(self) -> None:
        job = _run_cron_runs(
            [],
            agent_sequence=["researcher", "writer"],
            per_agent={"researcher": [APPROVED], "writer": [HOOK_NOT_RUN]},
        )

        assert job.last_status == "error"
        assert job.consecutive_failures == 0
        assert job.last_error is not None and HOOK_NOT_RUN_HEAD in job.last_error
        assert job.last_result is not None and job.last_result.startswith("Blocked: ")

    def test_the_reason_names_at_most_three(self) -> None:
        many = [(f"Read /vault/note-{i}.md", False, False, "hook refused", True) for i in range(6)]
        job = _run_cron_runs([APPROVED, *many])

        assert job.last_error is not None
        assert job.last_error.startswith(f"6 of 7 tool call(s) {HOOK_NOT_RUN_HEAD}")
        assert "note-2.md" in job.last_error
        assert "note-3.md" not in job.last_error
        assert job.last_error.endswith(", and 3 more")
        assert len(job.last_error) <= 500

    @pytest.mark.parametrize(
        "gate",
        [[APPROVED, HOOK_REFUSED], [APPROVED, POLICY_DENIED], [APPROVED, TIMED_OUT]],
        ids=["hook-exited-2", "policy-deny", "timed-out"],
    )
    def test_any_other_refusal_beside_an_approved_call_stays_ok(self, gate: GateScript) -> None:
        job = _run_cron_runs(gate)

        assert job.last_status != "error"
        assert job.last_error is None

    def test_with_no_approved_call_the_no_approved_arm_is_unchanged(self) -> None:
        job = _run_cron_runs([HOOK_NOT_RUN])

        assert job.last_status == "error"
        assert (
            job.last_error
            == f"none of 1 tool call(s) ran, all refused or not approved: {HOOK_NOT_RUN_NAMED}"
        )

    def test_a_security_block_keeps_the_partial_arm(self) -> None:
        job = _run_cron_runs([BLOCKED, APPROVED, HOOK_NOT_RUN])

        assert job.last_error is not None
        assert job.last_error.startswith("1 of 3 tool call(s) blocked by the security gate: ")
        assert job.consecutive_failures == 0

    @pytest.mark.parametrize("approved", [True, False], ids=["one-ran", "none-ran"])
    def test_a_security_block_names_the_hook_blocked_calls_after_it(self, approved: bool) -> None:
        """The calls a refused hook blocked are often what stopped the job, so
        the some-blocked arm names them after its security-gate part."""
        ds = _slotless_dashboard()
        gate: GateScript = [BLOCKED, HOOK_NOT_RUN, HOOK_NOT_RUN]
        job = _run_cron_runs([*gate, APPROVED] if approved else gate, dashboard=ds)

        total = 4 if approved else 3
        assert job.last_error == (
            f"1 of {total} tool call(s) blocked by the security gate: rm -rf /. "
            f"2 tool call(s) {HOOK_NOT_RUN_HEAD}{HOOK_NOT_RUN_NAMED}, {HOOK_NOT_RUN_NAMED}"
        )
        assert job.last_status == "error"
        assert job.consecutive_failures == 0
        assert ds.notify.call_args.args[2].startswith(f"Blocked: {job.last_error}")

    def test_both_parts_of_a_long_partial_reason_keep_their_heads(self) -> None:
        from kiro_crew.slack.gateway import _CRON_FAILURE_DETAIL_CAP, _GateTally

        tally = _GateTally()
        tally.note(*APPROVED)
        for i in range(5):
            tally.note(f"Write /vault/{i}-" + "x" * 100_000, False, True, "rule " + "y" * 100_000)
            tally.note(f"Read /vault/{i}-" + "z" * 100_000, False, False, "hook refused", True)

        summary = tally.refusal_summary()
        assert summary.startswith("5 of 11 tool call(s) blocked by the security gate: ")
        assert f", and 2 more. 5 tool call(s) {HOOK_NOT_RUN_HEAD}Read /vault/0-" in summary
        assert summary.endswith(", and 2 more")
        assert len(summary) <= _CRON_FAILURE_DETAIL_CAP

    def test_a_hook_part_that_fits_is_not_cut_beside_a_long_gate_part(self) -> None:
        """A long security-gate part takes only the room the hook part leaves,
        so a hook part that fits is shown whole, its rules included."""
        from kiro_crew.slack.gateway import _CRON_FAILURE_DETAIL_CAP, _GateTally

        tally = _GateTally()
        tally.note(*APPROVED)
        tally.note("G" + "g" * 2000, False, True, "rule " + "y" * 2000)
        long_rule = "rule " + "z" * 60
        tally.note("H0#" + "h" * 40, False, False, long_rule, True)
        tally.note("H1#", False, False, "r", True)
        tally.note("H2#", False, False, "r", True)

        summary = tally.refusal_summary()
        hooks = summary[summary.index(". 3 tool call(s) ") + len(". ") :]
        assert hooks == (
            f"3 tool call(s) {HOOK_NOT_RUN_HEAD}H0#{'h' * 40} ({long_rule}), H1# (r), H2# (r)"
        )
        assert summary.startswith("1 of 5 tool call(s) blocked by the security gate: G")
        assert len(summary) <= _CRON_FAILURE_DETAIL_CAP


@pytest.mark.parametrize("security_blocked", [True, False], ids=["security-blocked", "unresolved"])
def test_the_tally_counts_every_call_but_keeps_three_bounded_names(security_blocked: bool) -> None:
    """Titles are LLM-authored and a run can note any number of calls, so
    the tally keeps the exact count but only the calls the summary names,
    each field cut to the line it can appear in, and the summary says how
    many it left out."""
    from kiro_crew.slack.gateway import _CRON_FAILURE_DETAIL_CAP, _GateTally

    tally = _GateTally()
    for i in range(10):
        title = f"Write /vault/{i}-" + "x" * 100_000
        tally.note(title, False, security_blocked, "rule " + "y" * 100_000 + "\nnote")

    if security_blocked:
        count, kept, head = tally.refused, tally.refused_calls, "all 10 tool call(s) blocked"
    else:
        count, kept, head = tally.unresolved, tally.unresolved_calls, "none of 10 tool call(s)"
    assert count == 10
    assert len(kept) == 3
    for i, (title, rule) in enumerate(kept):
        assert title.startswith(f"Write /vault/{i}-")
        assert len(title) <= _CRON_FAILURE_DETAIL_CAP
        assert rule.startswith("rule ") and "note" not in rule
        assert len(rule) <= _CRON_FAILURE_DETAIL_CAP

    summary = tally.refusal_summary()
    assert summary.startswith(head)
    assert summary.endswith(", and 7 more"), "the summary hid the calls it did not name"
    assert len(summary) <= _CRON_FAILURE_DETAIL_CAP


def test_a_long_refused_title_gives_way_to_its_rule() -> None:
    """A long chained command must not push the rule that refused it past the cap,
    and the cut keeps the command's end, where the refused segment sits."""
    from kiro_crew.slack.gateway import _CRON_FAILURE_DETAIL_CAP, _GateTally

    tally = _GateTally()
    tally.approved = 13
    chain = "mkdir -p out && " + "aws logs filter-log-events --start-time X && " * 20 + "tail-step"
    tally.note(chain, False, True, "Blocked: command matches rule zebra")

    summary = tally.refusal_summary()
    assert summary.startswith("1 of 14 tool call(s) blocked by the security gate: mkdir -p out")
    assert summary.endswith("tail-step (Blocked: command matches rule zebra)")
    assert len(summary) <= _CRON_FAILURE_DETAIL_CAP
    assert "\n" not in summary


class TestMultiAgentSequence:
    """The sequential (agent_sequence) path carries the same verdict as the
    single-agent one, so a multi-agent job's failure counter moves in both
    directions and auto-pause is both reachable and clearable there."""

    _AGENTS = ["researcher", "coder"]

    def test_a_fully_blocked_sequence_records_error(self) -> None:
        job = _run_cron_runs([BLOCKED], agent_sequence=self._AGENTS)

        assert job.last_status == "error"
        assert job.consecutive_failures == 1
        assert "blocked by the security gate" in job.last_error

    def test_the_tally_spans_the_whole_sequence(self) -> None:
        """Scripted asymmetrically on purpose: agent 1 gets a tool through and
        agent 2 is blocked outright. A per-agent tally would fail agent 2, count
        a failure and report ``all 1 tool call(s) blocked``; a run-scoped one
        sees the run did work and reports the block as one of two calls."""
        job = _run_cron_runs(
            [],
            agent_sequence=self._AGENTS,
            per_agent={"researcher": [APPROVED], "coder": [BLOCKED]},
        )

        assert job.consecutive_failures == 0, "the tally is per-agent, not per-run"
        assert "1 of 2 tool call(s) blocked" in (job.last_error or "")

    def test_repeated_blocked_sequences_auto_pause(self) -> None:
        job = _run_cron_runs(
            [BLOCKED],
            runs=_AUTO_PAUSE_THRESHOLD,
            agent_sequence=self._AGENTS,
        )

        assert job.auto_paused is True
        assert job.enabled is False

    def test_a_clean_sequence_clears_a_prior_auto_pause(self) -> None:
        """The arm that makes the failure arm safe: without a success arm on this
        path, auto_paused set here could never be lifted."""
        job = _run_cron_runs(
            [BLOCKED],
            runs=_AUTO_PAUSE_THRESHOLD,
            agent_sequence=self._AGENTS,
        )
        assert job.auto_paused is True

        job.enabled = True
        _run_cron_runs([APPROVED], agent_sequence=self._AGENTS, job=job)

        assert job.auto_paused is False
        assert job.consecutive_failures == 0


class TestSchedulerContract:
    """The cron callback signals failure by MUTATING last_status rather than
    raising, so these pin the two scheduler behaviors that verdict rides on.
    Neither is covered elsewhere, and either one changing would silently restore
    a success verdict for a run that did nothing.
    """

    @pytest.mark.asyncio
    async def test_execute_preserves_an_explicit_error_from_the_callback(self, tmp_path) -> None:
        """``_execute`` sets "ok" only when the callback did not claim an error.

        Without this guard the LLM path's mutation would be overwritten to "ok"
        on the way out and the run would report success again.
        """
        from kiro_crew.cron import CronService

        svc = CronService(base_dir=tmp_path)

        async def blocked_cb(job):
            job.last_status = "error"
            job.last_error = "all 1 tool call(s) blocked by the security gate: rm -rf /"
            return "prose the model produced anyway"

        svc._on_job = blocked_cb
        job = svc.add_job("blocked", "go", every_secs=900)
        await svc._execute(job)

        assert job.last_status == "error", "the callback's verdict was overwritten"
        assert "blocked by the security gate" in job.last_error

    @pytest.mark.asyncio
    async def test_an_error_status_becomes_a_failure_history_record(self, tmp_path) -> None:
        """The history status is derived from last_status; pin the mapping so the
        operator-visible run log keeps reflecting a blocked run as a failure."""
        from kiro_crew.cron import CronService

        svc = CronService(base_dir=tmp_path)
        svc._history.append = AsyncMock()

        async def blocked_cb(job):
            job.last_status = "error"
            job.last_error = "all 2 tool call(s) blocked by the security gate: a, b"
            return "prose"

        svc._on_job = blocked_cb
        job = svc.add_job("blocked", "go", every_secs=900)
        await svc._run_job_isolated(job, svc._claim_run(job.id, "scheduled"))

        assert svc._history.append.await_count == 1
        record = svc._history.append.await_args.args[0]
        assert record.status == "failure"

    @pytest.mark.asyncio
    async def test_a_clean_run_still_becomes_a_success_history_record(self, tmp_path) -> None:
        """The control for the test above — healthy runs must stay "success"."""
        from kiro_crew.cron import CronService

        svc = CronService(base_dir=tmp_path)
        svc._history.append = AsyncMock()

        async def clean_cb(job):
            return "all good"

        svc._on_job = clean_cb
        job = svc.add_job("okjob", "go", every_secs=900)
        await svc._run_job_isolated(job, svc._claim_run(job.id, "scheduled"))

        assert svc._history.append.await_count == 1
        record = svc._history.append.await_args.args[0]
        assert record.status == "success"

    @pytest.mark.asyncio
    async def test_an_unapproved_one_shot_is_kept_and_auto_paused(self, tmp_path) -> None:
        """A ``delete_after_run`` one-shot whose every call was refused by
        policy did nothing, so it is kept and auto-paused instead of consumed."""
        from kiro_crew.cron import CronService
        from kiro_crew.slack.gateway import _apply_gate_verdict, _GateTally

        svc = CronService(base_dir=tmp_path)
        svc._history.append = AsyncMock()

        async def unapproved_cb(job):
            tally = _GateTally()
            tally.note(*POLICY_DENIED)
            _apply_gate_verdict(job, tally)
            return "prose"

        svc._on_job = unapproved_cb
        job = svc.add_job("once", "go", at_ts=time.time() - 1, delete_after_run=True)
        await svc._run_job_isolated(job, svc._claim_run(job.id, "scheduled"))

        kept = svc.get_job(job.id)
        assert kept is not None, "a one-shot that did nothing was consumed"
        assert kept.last_status == "error"
        assert kept.auto_paused is True
        assert kept.enabled is False
        assert kept.consecutive_failures == 0

    @pytest.mark.asyncio
    async def test_a_one_shot_whose_hook_policy_refused_to_run_is_kept(self, tmp_path) -> None:
        """A ``delete_after_run`` one-shot that lost calls to a hook a policy
        refused to run is kept and auto-paused, so someone looks at it."""
        from kiro_crew.cron import CronService
        from kiro_crew.slack.gateway import _apply_gate_verdict, _GateTally

        svc = CronService(base_dir=tmp_path)
        svc._history.append = AsyncMock()

        async def hook_refused_cb(job):
            tally = _GateTally()
            tally.note(*APPROVED)
            tally.note(*HOOK_NOT_RUN)
            _apply_gate_verdict(job, tally)
            return "prose"

        svc._on_job = hook_refused_cb
        job = svc.add_job("once", "go", at_ts=time.time() - 1, delete_after_run=True)
        await svc._run_job_isolated(job, svc._claim_run(job.id, "scheduled"))

        kept = svc.get_job(job.id)
        assert kept is not None, "a one-shot that lost its reads was consumed"
        assert kept.last_status == "error"
        assert kept.last_error == f"1 of 2 tool call(s) {HOOK_NOT_RUN_HEAD}{HOOK_NOT_RUN_NAMED}"
        assert kept.auto_paused is True
        assert kept.consecutive_failures == 0
