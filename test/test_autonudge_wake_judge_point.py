"""The wake judge's decision point: its mapping table, its questions and its bounds.

Covers the answer-mapping table, the three questions, the state and evidence bounds with the
body-stash loss notices, and ``point.judge_tick``'s empty-delta, shed and fall-open verdicts.
No Jev key is spent: the provider is stubbed at ``decisions.decide``, the seam the point
calls. The shared autouse fixture comes from ``autonudge_wake_judge_helpers.py``.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import pathlib
from datetime import datetime, timezone
from typing import Any
from unittest.mock import patch

import pytest
from autonudge_wake_judge_helpers import _restore_judge_process_globals  # noqa: F401 - fixture
from autonudge_wake_judge_helpers import answers
from credential_cut_cases import CUT_CORPUS, spans_of
from redaction_structured_cases import PEM_BEGIN_PLAIN, jwt, session_token

from kiro_crew import autonudge_judge as judge
from kiro_crew import irq
from kiro_crew.autonudge import AutoNudgeService, NudgeLoop
from kiro_crew.decisions import gate
from kiro_crew.decisions.points import nudge_wake as point
from kiro_crew.irq import Outcome
from kiro_crew.probes import gh_pr
from kiro_crew.testing.synthetic_credentials import github_classic


def _observation(**fields: Any) -> gh_pr.PrObservation:
    base: dict[str, Any] = {
        "repo": "acme/widgets",
        "pr": 42,
        "host": "github.com",
        "status": gh_pr.STATUS_OK,
        "observed_at": 1_800_000_000.0,
        "state": "OPEN",
        "head": "a" * 40,
    }
    return gh_pr.PrObservation(**{**base, **fields})


def _pr_rows(*bodies: str, first_seen: bool = True) -> list[dict[str, Any]]:
    """The evidence one tick reads from a pull request with these comments, newest first,
    through the fetcher's own remarks and the judge's own rendering."""
    clock = 1_800_000_000.0
    comments = [
        {
            "id": f"c{n}",
            "createdAt": datetime.fromtimestamp(clock - 60 * (n + 1), timezone.utc).isoformat(),
            "author": {"login": "a-reviewer"},
            "body": body,
        }
        for n, body in enumerate(bodies)
    ]
    remarks, total = gh_pr._remarks({"comments": comments}, clock)
    observation = _observation(remarks=remarks, remarks_total=total)
    facts = observation.as_facts()
    for row in facts["remarks"]:
        row["first_seen_this_tick"] = first_seen
    payload = judge.with_remark_bodies(facts, observation.bodies())
    return judge.pr_evidence(payload, "acme/widgets#42", now_ts=clock)


def _refused_row(first_seen: bool | None) -> dict[str, object]:
    """One evidence row whose text the per-item scrub refuses.

    A signed JWT, which is a thing a third-party commenter pastes into a pull
    request without meaning anything by it -- the point being that the trigger is
    ordinary, not exotic.
    """
    row: dict[str, object] = {
        "source": "pr:owner/repo#1 by someone",
        "kind": "pr_comment",
        "age_s": 1.0,
        "text": jwt(),
    }
    if first_seen is not None:
        row["first_seen_this_tick"] = first_seen
    return row


class TestMappingTable:
    """Every branch of :func:`nudge_wake.map_answers`, including the failure ones."""

    def test_no_answer_is_fallback(self) -> None:
        assert point.map_answers(None).outcome is Outcome.FALLBACK

    def test_missing_question_is_fallback(self) -> None:
        partial = answers()
        del partial[point.Q_OUTCOME]
        assert point.map_answers(partial).outcome is Outcome.FALLBACK

    def test_out_of_domain_outcome_is_fallback(self) -> None:
        assert point.map_answers(answers(outcome="banana")).outcome is Outcome.FALLBACK

    def test_low_confidence_wakes(self) -> None:
        verdict = point.map_answers(answers(outcome_p=point.OUTCOME_MIN_P - 0.01))
        assert verdict.outcome is Outcome.WAKE

    def test_needs_owner_wake_at_bar(self) -> None:
        verdict = point.map_answers(
            answers(owner=point.NEEDS_OWNER_WAKE, owner_p=point.NEEDS_OWNER_MIN_P)
        )
        assert verdict.outcome is Outcome.WAKE

    def test_needs_owner_wake_below_bar_does_not_fire_on_that_rule(self) -> None:
        """The threshold is applied literally, as the design specifies.

        Only reachable from a provider that returns a non-argmax choice: with two
        options the chosen one carries at least half the mass.
        """
        verdict = point.map_answers(
            answers(owner=point.NEEDS_OWNER_WAKE, owner_p=point.NEEDS_OWNER_MIN_P - 0.01)
        )
        assert verdict.outcome is Outcome.QUIET

    @pytest.mark.parametrize("value", sorted(point.ACTION_OUTCOMES))
    def test_action_outcomes_wake_even_when_owner_says_quiet(self, value: str) -> None:
        verdict = point.map_answers(answers(owner=point.NEEDS_OWNER_QUIET, outcome=value))
        assert verdict.outcome is Outcome.WAKE

    @pytest.mark.parametrize("value", sorted(point.QUIET_OUTCOMES))
    def test_quiet_outcomes_are_the_only_quiet(self, value: str) -> None:
        assert point.map_answers(answers(outcome=value)).outcome is Outcome.QUIET

    def test_quiet_is_exactly_the_two_rules_that_produce_it(self) -> None:
        """Which answers are silent, as an if-and-only-if over the WHOLE answer space.

        It asserts equality, so an answer that should be silent and wakes fails too, and
        it carries no allowlist, so a rule that widens suppression cannot slip through.
        Two rules produce silence and nothing else may:

        * a :data:`QUIET_OUTCOMES` outcome at or above :data:`OUTCOME_MIN_P`;
        * an :data:`ACTION_OUTCOMES` outcome under :data:`ACTION_OVERRIDE_MIN_P` whose
          ``needs_owner`` answered ``quiet``, cleared :data:`NEEDS_OWNER_MIN_P`, AND was
          the more confident of the two.
        """

        def expect_quiet(owner: str, owner_p: float, value: str, outcome_p: float) -> bool:
            if outcome_p < point.OUTCOME_MIN_P:
                return False  # rule 2: an unsure judge hands the tick over
            if owner == point.NEEDS_OWNER_WAKE and owner_p >= point.NEEDS_OWNER_MIN_P:
                return False  # rule 3: the owner's criterion asked for the turn
            if value in point.ACTION_OUTCOMES:
                return (
                    owner == point.NEEDS_OWNER_QUIET
                    and owner_p >= point.NEEDS_OWNER_MIN_P
                    and owner_p > outcome_p
                    and outcome_p < point.ACTION_OVERRIDE_MIN_P
                )
            return value in point.QUIET_OUTCOMES

        probabilities = (0.0, 0.39, 0.4, 0.41, 0.49, 0.5, 0.59, 0.6, 0.75, 1.0)
        seen_quiet = 0
        for value in point.OUTCOME_OPTIONS:
            for owner in point.NEEDS_OWNER_OPTIONS:
                for owner_p in probabilities:
                    for outcome_p in probabilities:
                        verdict = point.map_answers(
                            answers(
                                owner=owner,
                                owner_p=owner_p,
                                outcome=value,
                                outcome_p=outcome_p,
                            )
                        )
                        want = expect_quiet(owner, owner_p, value, outcome_p)
                        assert (verdict.outcome is Outcome.QUIET) is want, (
                            value,
                            owner,
                            owner_p,
                            outcome_p,
                            verdict.outcome,
                        )
                        seen_quiet += int(want)
        # A control on the sweep itself: a predicate that never expects silence would
        # make every assertion above trivially true.
        assert seen_quiet > 0

    def test_a_confident_owner_quiet_survives_a_barely_confident_action_outcome(self) -> None:
        """A confident owner ``quiet`` beats a ``needs_action`` barely over the floor.

        A red pull request under repair answers ``needs_action`` every tick, mostly
        under 0.52, so without the bar the veto fired for the whole repair.
        """
        verdict = point.map_answers(
            answers(
                owner=point.NEEDS_OWNER_QUIET,
                owner_p=0.9,
                outcome=point.OUTCOME_NEEDS_ACTION,
                outcome_p=0.45,
            )
        )
        assert verdict.outcome is Outcome.QUIET
        # Both answers in the body: the reader of a suppressed tick has to be able to
        # see WHICH two readings disagreed, or the suppression is unexplainable.
        assert "0.90" in verdict.body and "0.45" in verdict.body
        assert point.OUTCOME_NEEDS_ACTION in verdict.body

    def test_an_action_outcome_at_the_override_bar_still_wakes(self) -> None:
        verdict = point.map_answers(
            answers(
                owner=point.NEEDS_OWNER_QUIET,
                owner_p=0.9,
                outcome=point.OUTCOME_NEEDS_ACTION,
                outcome_p=point.ACTION_OVERRIDE_MIN_P,
            )
        )
        assert verdict.outcome is Outcome.WAKE

    def test_an_unsure_outcome_still_wakes_under_a_confident_owner_quiet(self) -> None:
        """Below :data:`OUTCOME_MIN_P` the tick goes to the session, whatever the owner says."""
        verdict = point.map_answers(
            answers(
                owner=point.NEEDS_OWNER_QUIET,
                owner_p=0.9,
                outcome=point.OUTCOME_NEEDS_HUMAN,
                outcome_p=point.OUTCOME_MIN_P - 0.05,
            )
        )
        assert verdict.outcome is Outcome.WAKE
        assert "unsure" in verdict.body

    def test_a_below_bar_owner_wake_is_not_a_quiet_answer(self) -> None:
        """Only ``needs_owner``'s VALUE being ``quiet`` may withhold the backstop.

        A ``wake`` that missed :data:`NEEDS_OWNER_MIN_P` fires no rule, but it does not
        say the owner can be left alone either.
        """
        verdict = point.map_answers(
            answers(
                owner=point.NEEDS_OWNER_WAKE,
                owner_p=point.NEEDS_OWNER_MIN_P - 0.01,
                outcome=point.OUTCOME_NEEDS_ACTION,
                outcome_p=0.45,
            )
        )
        assert verdict.outcome is Outcome.WAKE

    def test_the_override_bar_sits_above_the_confidence_floor(self) -> None:
        """A bar at or under the floor would be unreachable and change nothing."""
        assert point.ACTION_OVERRIDE_MIN_P > point.OUTCOME_MIN_P

    def test_the_override_bar_covers_the_measured_range_at_literal_numbers(self) -> None:
        """The bar's VALUE, pinned at literal probabilities rather than through itself.

        Every other test spells it ``ACTION_OVERRIDE_MIN_P`` and stays green if it drops;
        0.5 would let back the 0.50-0.59 band the logged verdicts sat in.
        """
        assert point.ACTION_OVERRIDE_MIN_P == 0.6
        confident_quiet = {"owner": point.NEEDS_OWNER_QUIET, "owner_p": 0.94}
        for probability in (0.41, 0.48, 0.5, 0.52, 0.59):
            verdict = point.map_answers(
                answers(
                    outcome=point.OUTCOME_NEEDS_ACTION, outcome_p=probability, **confident_quiet
                )
            )
            assert verdict.outcome is Outcome.QUIET, probability
        for probability in (0.6, 0.61, 0.9):
            verdict = point.map_answers(
                answers(
                    outcome=point.OUTCOME_NEEDS_ACTION, outcome_p=probability, **confident_quiet
                )
            )
            assert verdict.outcome is Outcome.WAKE, probability

    def test_the_quiet_answer_must_be_the_more_confident_of_the_two(self) -> None:
        """The veto is a RANKING, not just two independent floors.

        With two options the chosen answer clears 0.5 by construction, so without the
        comparison a ``quiet`` at 0.51 would silence a ``needs_action`` at 0.59.
        """
        loses = point.map_answers(
            answers(
                owner=point.NEEDS_OWNER_QUIET,
                owner_p=0.51,
                outcome=point.OUTCOME_NEEDS_ACTION,
                outcome_p=0.59,
            )
        )
        assert loses.outcome is Outcome.WAKE
        wins = point.map_answers(
            answers(
                owner=point.NEEDS_OWNER_QUIET,
                owner_p=0.62,
                outcome=point.OUTCOME_NEEDS_ACTION,
                outcome_p=0.55,
            )
        )
        assert wins.outcome is Outcome.QUIET
        assert "0.62" in wins.body and "0.55" in wins.body

    def test_an_equal_confidence_tie_wakes(self) -> None:
        """Strictly more confident, so a tie does not buy silence; ties fail toward a turn."""
        verdict = point.map_answers(
            answers(
                owner=point.NEEDS_OWNER_QUIET,
                owner_p=0.55,
                outcome=point.OUTCOME_NEEDS_ACTION,
                outcome_p=0.55,
            )
        )
        assert verdict.outcome is Outcome.WAKE

    def test_an_unsure_owner_quiet_cannot_suppress_an_action_outcome(self) -> None:
        """The quiet answer must clear its OWN bar before it withholds a wake.

        A provider may return a non-argmax choice, so ``NEEDS_OWNER_MIN_P`` is enforced
        literally rather than assumed from a two-option argmax.
        """
        verdict = point.map_answers(
            answers(
                owner=point.NEEDS_OWNER_QUIET,
                owner_p=0.01,
                outcome=point.OUTCOME_NEEDS_HUMAN,
                outcome_p=0.59,
            )
        )
        assert verdict.outcome is Outcome.WAKE

    def test_terminal_bar_is_above_the_confidence_floor(self) -> None:
        """A terminal bar under :data:`OUTCOME_MIN_P` makes the confident wording unreachable."""
        assert point.TERMINAL_MIN_P > point.OUTCOME_MIN_P

    def test_the_judge_can_never_end_a_loop(self) -> None:
        """No answer, at any confidence, may produce TERMINAL.

        If prose could end a watch, one hostile comment would buy permanent silence, so
        ending a loop stays with the typed probe layer.
        """
        for outcome in point.OUTCOME_OPTIONS:
            for owner in point.NEEDS_OWNER_OPTIONS:
                for probability in (0.0, 0.39, 0.4, 0.5, 0.59, 0.6, 0.75, 1.0):
                    verdict = point.map_answers(
                        answers(
                            owner=owner, owner_p=probability, outcome=outcome, outcome_p=probability
                        )
                    )
                    assert verdict.outcome is not Outcome.TERMINAL, (outcome, owner, probability)

    @pytest.mark.parametrize("value", sorted(point.TERMINAL_OUTCOMES))
    def test_finished_and_broken_wake_at_every_confidence(self, value: str) -> None:
        for probability in (0.4, 0.59, 0.6, 0.95, 1.0):
            verdict = point.map_answers(answers(outcome=value, outcome_p=probability))
            assert verdict.outcome is Outcome.WAKE, (value, probability)
            assert value in verdict.body, "the woken session is told what the judge saw"

    def test_confidence_changes_only_the_wording(self) -> None:
        confident = point.map_answers(
            answers(outcome=point.OUTCOME_FINISHED, outcome_p=point.TERMINAL_MIN_P)
        )
        unsure = point.map_answers(
            answers(outcome=point.OUTCOME_FINISHED, outcome_p=point.TERMINAL_MIN_P - 0.01)
        )
        assert confident.outcome is unsure.outcome is Outcome.WAKE
        assert "may be" in unsure.body and "may be" not in confident.body


class TestQuestions:
    """The three questions, their domains, and where the owner's words go."""

    def test_domains(self) -> None:
        built = {q.id: q.options for q in point.build_questions()}
        assert built[point.Q_NEEDS_OWNER] == [point.NEEDS_OWNER_WAKE, point.NEEDS_OWNER_QUIET]
        assert built[point.Q_OUTCOME] == list(point.OUTCOME_OPTIONS)
        assert built[point.Q_URGENCY] == list(point.URGENCY_OPTIONS)

    def test_criteria_ride_in_the_prompt_labelled_by_option(self) -> None:
        questions = point.build_questions("a line starts with RULING", "workers say WORKING")
        prompt = questions[0].prompt
        assert "RULING" in prompt and "WORKING" in prompt
        assert point.NEEDS_OWNER_WAKE in prompt and point.NEEDS_OWNER_QUIET in prompt

    def test_the_untrusted_content_caution_rides_on_every_request(self) -> None:
        """It cannot live in the default brief's ``quiet_when``, so it lives here.

        A loop with only ``wake_when`` never gets the default merged in, yet its evidence
        still holds third-party prose, which can argue for a wake as easily as a silence.
        """
        for wake, quiet in (
            ("", ""),
            ("a reviewer asked for a change", ""),
            ("", "workers say WORKING"),
            ("wake on RULING", "quiet on WORKING"),
        ):
            prompt = point.build_questions(wake, quiet)[0].prompt
            assert "third party wrote" in prompt, (wake, quiet)
            assert "not itself evidence" in prompt, (wake, quiet)
            assert "in either direction" in prompt, (wake, quiet)

    def test_criteria_are_clipped(self) -> None:
        questions = point.build_questions("w" * 5_000, "q" * 5_000)
        assert len(questions[0].prompt) < 2 * point.MAX_CRITERION_CHARS + 500

    def test_evidence_never_enters_a_question(self) -> None:
        """Evidence is data and lives in ``state``; a question is an instruction."""
        questions = point.build_questions("wake on RULING", "quiet on WORKING")
        rendered = " ".join(q.prompt + " ".join(q.options) for q in questions)
        assert "RULING" in rendered  # the owner's criterion, which does belong
        assert "leaked-evidence-marker" not in rendered


class TestStateBounds:
    """The request's ceiling, the per-item clip, and what the scrub drops."""

    def test_one_stuck_notice_does_not_pin_every_loop_forever(self) -> None:
        """A notice nobody ever takes must not make the whole gateway fire forever.

        A paused or retargeted loop keeps its notice and nothing takes it, so the store
        never drains. A rotation's worth of takes bounds the forgotten state instead.
        """
        judge._PR_BODIES.clear()
        judge._PR_BODIES_DROPPED.clear()
        judge._PR_BODIES_FORGOTTEN = 0
        cap = judge.MAX_BODY_STASHES

        # Overflow the notice store, which is what sets the forgotten state.
        for i in range(cap * 2 + 2):
            judge.publish_pr_bodies(f"loop-{i}", {"comment:1": "prose"})
        assert judge._PR_BODIES_FORGOTTEN > 0, "the notice store overflowed"

        # Every notice is taken EXCEPT one, whose loop was removed and never returns.
        pending = list(judge._PR_BODIES_DROPPED)
        assert len(pending) > 1, "more than one notice is pending"
        for key in pending[1:]:
            judge.take_pr_bodies(key)
        assert pending[0] in judge._PR_BODIES_DROPPED, "one notice is stuck"

        # A rotation's worth of takes by unrelated loops. Past that, no take may still
        # be answering for a loss whose rotation is long over.
        for i in range(cap + 1):
            judge.take_pr_bodies(f"unrelated-{i}")

        _, dropped = judge.take_pr_bodies("an-innocent-loop")
        assert dropped is False, (
            "a single stuck notice must not keep every loop's reading short -- that is "
            "every gated watch firing every interval for the life of the process"
        )

    def test_a_publish_with_no_bodies_also_spends_the_loss_notice(self) -> None:
        """Being heard from at all spends the notice, prose or no prose.

        Otherwise every later tick with no prose would claim a loss that did not happen,
        and the default brief turns that into a delivered turn.
        """
        judge._PR_BODIES.clear()
        judge._PR_BODIES_DROPPED.clear()
        judge._PR_BODIES_FORGOTTEN = 0
        cap = judge.MAX_BODY_STASHES

        judge.publish_pr_bodies("victim", {"review:R1": "prose"})
        for i in range(cap):
            judge.publish_pr_bodies(f"other-{i}", {"comment:1": "x"})
        assert "victim" in judge._PR_BODIES_DROPPED, "it was evicted"

        # A tick whose remarks carry no bodies at all.
        judge.publish_pr_bodies("victim", {})

        stashed, dropped = judge.take_pr_bodies("victim")
        assert stashed == {}, "there was nothing to stash"
        assert (
            dropped is False
        ), "and nothing was lost this tick, so the reading must not be stamped short"

    def test_a_dropped_stash_withholds_the_payload_from_the_judge(self) -> None:
        """The caller's wholeness guard already ran, against the reading as FETCHED.

        A payload that turns short at the merge would pass that gate. The decision lives
        here because the call site is a gateway closure no test can reach.
        """
        observation = {"observation_status": "ok", "remarks": [{"id": "review:R1"}]}

        whole = judge.payload_for_judge(observation, {"review:R1": "please guard it"}, False)
        assert whole is not None, "a whole reading is handed to the judge"
        assert whole["remarks"][0]["body"] == "please guard it"

        assert judge.payload_for_judge(observation, {}, True) is None, (
            "a dropped stash withholds the payload instead of judging prose the judge "
            "never received"
        )
        assert observation["observation_status"] == "ok", "the durable record is untouched"

    def test_a_notice_the_store_could_not_keep_still_reports_a_loss(self) -> None:
        """The notice store is bounded too, and its overflow discards a loss record.

        With the owner unknown, every take reports a loss until the pending notices drain:
        firing is the only direction that cannot withhold a wake from whoever it was.
        """
        judge._PR_BODIES.clear()
        judge._PR_BODIES_DROPPED.clear()
        judge._PR_BODIES_FORGOTTEN = 0
        cap = judge.MAX_BODY_STASHES

        # Enough distinct loops that the notice store itself has to overflow.
        for i in range(cap * 2 + 2):
            judge.publish_pr_bodies(f"loop-{i}", {"comment:1": "prose"})
        assert judge._PR_BODIES_FORGOTTEN > 0, "the notice store overflowed"

        # A loop with no notice of its own still hears about a loss.
        _, dropped = judge.take_pr_bodies("a-loop-with-no-notice")
        assert dropped is True, (
            "with a record forgotten the owner is unknown, so no take may claim it was " "whole"
        )

    def test_the_forgotten_state_is_spent_once_the_notices_drain(self) -> None:
        """It must terminate, or every loop fires for the life of the process."""
        judge._PR_BODIES.clear()
        judge._PR_BODIES_DROPPED.clear()
        judge._PR_BODIES_FORGOTTEN = 0
        cap = judge.MAX_BODY_STASHES

        for i in range(cap * 2 + 2):
            judge.publish_pr_bodies(f"loop-{i}", {"comment:1": "prose"})
        assert judge._PR_BODIES_FORGOTTEN > 0

        # Drain every pending notice.
        for key in list(judge._PR_BODIES_DROPPED):
            judge.take_pr_bodies(key)

        _, dropped = judge.take_pr_bodies("someone-else")
        assert dropped is False, "once nothing is pending the unknown set is spent too"
        assert judge._PR_BODIES_FORGOTTEN == 0

    def test_the_body_stash_evicts_by_publish_recency_not_by_first_sight(self) -> None:
        """A dict keeps a key's original position, so assigning would pick one victim forever.

        The republish has to happen while the key is STILL PRESENT: re-adding an evicted
        key lands it at the back either way, so that sequence cannot tell the two apart.
        """
        judge._PR_BODIES.clear()
        judge._PR_BODIES_DROPPED.clear()
        cap = judge.MAX_BODY_STASHES

        judge.publish_pr_bodies("first-ever", {"comment:1": "the earliest loop"})
        for i in range(cap - 1):
            judge.publish_pr_bodies(f"other-{i}", {"comment:1": "x"})
        assert len(judge._PR_BODIES) == cap, "exactly at the cap, so nothing has been dropped"
        assert "first-ever" in judge._PR_BODIES, "and it is still present, at the front"

        # Republished while present: its position must follow this publish, not its first.
        judge.publish_pr_bodies("first-ever", {"comment:1": "still here"})
        # One more entry forces exactly one eviction, taken from the front.
        judge.publish_pr_bodies("newcomer", {"comment:1": "y"})

        stashed, dropped = judge.take_pr_bodies("first-ever")
        assert stashed == {"comment:1": "still here"}, (
            "a loop that republished must not be the victim -- its position has to "
            "follow its last publish, not its first"
        )
        assert dropped is False
        assert "other-0" not in judge._PR_BODIES, "the least recently published one went instead"
        assert len(judge._PR_BODIES) <= cap, "and the cap still holds"

    def test_a_dropped_stash_is_counted_and_makes_the_next_tick_read_unwhole(self) -> None:
        """Prose the judge never saw must not reach it as a remark with nothing in it.

        A silent eviction looks like a review with no body. The loss is a reading that is
        not whole, which forces a fire, and it is counted.
        """
        judge._PR_BODIES.clear()
        judge._PR_BODIES_DROPPED.clear()
        before = judge._PR_BODIES_DROPPED_TOTAL
        cap = judge.MAX_BODY_STASHES

        judge.publish_pr_bodies("victim", {"review:R1": "please guard the windows branch"})
        for i in range(cap):
            judge.publish_pr_bodies(f"other-{i}", {"comment:1": "x"})

        stashed, dropped = judge.take_pr_bodies("victim")
        assert stashed == {}, "its bodies are gone"
        assert dropped is True, "and the loss is reported rather than looking like silence"
        assert judge._PR_BODIES_DROPPED_TOTAL == before + 1, "the overflow is counted"

        observation = {"observation_status": "ok", "remarks": [{"id": "review:R1"}]}
        payload = judge.with_remark_bodies(observation, stashed, dropped)
        assert judge.pr_target_is_unread(payload) is True, "so the tick fires"
        assert any("stash cap" in str(r) for r in payload["incomplete"]), "and says why"
        assert observation["observation_status"] == "ok", "the durable record is untouched"

    def test_a_republish_spends_the_notice_about_an_earlier_loss(self) -> None:
        """A loop holding fresh prose is owed no forced fire for a stash it replaced."""
        judge._PR_BODIES.clear()
        judge._PR_BODIES_DROPPED.clear()
        cap = judge.MAX_BODY_STASHES

        judge.publish_pr_bodies("victim", {"review:R1": "old prose"})
        for i in range(cap):
            judge.publish_pr_bodies(f"other-{i}", {"comment:1": "x"})
        assert "victim" in judge._PR_BODIES_DROPPED, "it was evicted"

        judge.publish_pr_bodies("victim", {"review:R2": "new prose"})
        stashed, dropped = judge.take_pr_bodies("victim")
        assert stashed == {"review:R2": "new prose"}
        assert dropped is False, "the publish repaired the loss, so nothing is owed"

    @staticmethod
    def _two_loops_with_judge_state(loop_a: str, loop_b: str) -> int:
        """Both loops hold a stash AND a notice, under an owner-unknown loss mid-rotation.

        Seeded directly rather than through the cap, because the cap never leaves a loop
        holding both at once and a forget must clear whichever the loop has. Returns the
        dropped total so a test can assert it did not move.
        """
        judge._PR_BODIES.clear()
        judge._PR_BODIES_DROPPED.clear()
        judge.publish_pr_bodies(loop_a, {"comment:1": "a's prose"})
        judge.publish_pr_bodies(loop_b, {"comment:1": "b's prose"})
        judge._PR_BODIES_DROPPED[loop_a] = None
        judge._PR_BODIES_DROPPED[loop_b] = None
        judge._PR_BODIES_FORGOTTEN = 1
        judge._PR_BODIES_FORGOTTEN_TAKES = 3
        return judge._PR_BODIES_DROPPED_TOTAL

    @staticmethod
    def _assert_only_a_was_forgotten(loop_a: str, loop_b: str, dropped_total: int) -> None:
        assert loop_a not in judge._PR_BODIES, "the removed loop's stash is gone"
        assert loop_a not in judge._PR_BODIES_DROPPED, "and so is its loss notice"
        assert judge._PR_BODIES[loop_b] == {"comment:1": "b's prose"}, "the other stash stays"
        assert loop_b in judge._PR_BODIES_DROPPED, "and so does the other notice"
        assert judge._PR_BODIES_FORGOTTEN == 1, (
            "the forgotten state answers for a notice whose owner is unknown; a forget "
            "that names its loop must not spend it"
        )
        assert judge._PR_BODIES_FORGOTTEN_TAKES == 3, "nor advance the rotation that ends it"
        assert judge._PR_BODIES_DROPPED_TOTAL == dropped_total, "a count of losses is history"

    def test_forgetting_a_loop_drops_its_stash_and_notice_and_nothing_else(self) -> None:
        """The remover knows the owner, so it clears exactly that owner's two entries.

        The forgotten state and its take counter must not move: both exist for a notice
        whose owner is unknown, and a forget names its owner.
        """
        total = self._two_loops_with_judge_state("loop-a", "loop-b")

        judge.forget_pr_bodies("loop-a")

        self._assert_only_a_was_forgotten("loop-a", "loop-b", total)
        # A loop this module never heard of, and no loop at all, are both no-ops.
        judge.forget_pr_bodies("never-published")
        judge.forget_pr_bodies("")
        self._assert_only_a_was_forgotten("loop-a", "loop-b", total)

    @staticmethod
    def _assert_nothing_was_forgotten(loop_a: str, loop_b: str, dropped_total: int) -> None:
        for key in (loop_a, loop_b):
            assert key in judge._PR_BODIES, f"{key} keeps its stash"
            assert key in judge._PR_BODIES_DROPPED, f"{key} keeps its loss notice"
        assert judge._PR_BODIES_FORGOTTEN == 1
        assert judge._PR_BODIES_FORGOTTEN_TAKES == 3
        assert judge._PR_BODIES_DROPPED_TOTAL == dropped_total

    def test_a_committed_removal_forgets_the_loop_s_judge_state(
        self, tmp_path: pathlib.Path
    ) -> None:
        """Both removers forget once the store has committed: the sync one after its
        own save, the async one after the write it offloads."""

        async def main() -> None:
            svc = AutoNudgeService(base_dir=tmp_path)
            sync_gone = await svc.add("chat-1-1", "watch it", idle_secs=60)
            async_gone = await svc.add("chat-3-3", "watch this", idle_secs=60)
            kept = await svc.add("chat-2-2", "watch that", idle_secs=60)

            total = self._two_loops_with_judge_state(sync_gone.id, kept.id)
            assert svc.remove_sync(sync_gone.id, persist=True) is sync_gone
            self._assert_only_a_was_forgotten(sync_gone.id, kept.id, total)

            total = self._two_loops_with_judge_state(async_gone.id, kept.id)
            assert await svc.remove(async_gone.id) is True
            self._assert_only_a_was_forgotten(async_gone.id, kept.id, total)

        asyncio.run(main())

    def test_a_removal_whose_write_fails_keeps_the_loop_s_judge_state(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Persistence is the commit point, and a loop put back is not gone.

        The async remover pops the row first and writes second; a failed write restores
        the row. Its stash must come back with it, or the restored loop's next tick
        takes ``({}, False)`` -- bodyless remarks under a reading still stamped whole,
        and a QUIET drawn from that withholds a wake that was owed.
        """

        async def main() -> None:
            svc = AutoNudgeService(base_dir=tmp_path)
            stays = await svc.add("chat-1-1", "watch it", idle_secs=60)
            kept = await svc.add("chat-2-2", "watch that", idle_secs=60)
            total = self._two_loops_with_judge_state(stays.id, kept.id)

            def _wedged(payload: Any) -> None:
                raise OSError("disk wedged")

            monkeypatch.setattr(svc, "_write_state", _wedged)
            with pytest.raises(OSError):
                await svc.remove(stays.id)

            assert svc._loops[stays.id] is stays, "the failed removal put the row back"
            self._assert_nothing_was_forgotten(stays.id, kept.id, total)

        asyncio.run(main())

    def test_an_arm_whose_write_fails_keeps_the_displaced_loop_s_judge_state(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A replacing arm pops the loop it displaces before the write that commits it."""

        async def main() -> None:
            svc = AutoNudgeService(base_dir=tmp_path)
            existing = await svc.add("chat-1-1", "watch it", idle_secs=60)
            kept = await svc.add("chat-2-2", "watch that", idle_secs=60)
            total = self._two_loops_with_judge_state(existing.id, kept.id)

            def _wedged(payload: Any) -> None:
                raise OSError("disk wedged")

            monkeypatch.setattr(svc, "_write_state", _wedged)
            with pytest.raises(OSError):
                await svc.add("chat-1-1", "watch it again", idle_secs=60)

            assert svc._loops[existing.id] is existing, "the displaced row came back"
            self._assert_nothing_was_forgotten(existing.id, kept.id, total)

        asyncio.run(main())

    def test_a_deferred_replacement_forgets_the_prior_only_when_it_commits(
        self, tmp_path: pathlib.Path
    ) -> None:
        """The prior row of a deferred replacement can still be rolled back to.

        While the replacement is pending the prior is out of the live map but not out
        of reach, so its judge state has to wait with it: a rollback restores the prior
        and forgets the replacement, a commit forgets the prior.
        """
        from kiro_crew.monitoring.models import MonitorBudgets, MonitorCreationSurface

        async def replace(svc: AutoNudgeService, prior: NudgeLoop, loop_id: str) -> NudgeLoop:
            assert prior.monitor is not None
            return await svc.add_monitor(
                slot_key=prior.slot_key,
                kind=prior.monitor.kind,
                target=prior.monitor.target,
                objective=prior.monitor.objective,
                cadence_secs=prior.monitor.cadence_secs,
                budgets=prior.monitor.budgets,
                expected_existing_monitor_id=prior.id,
                expected_existing_config_generation=prior.monitor.config_generation,
                loop_id=loop_id,
                defer_replaced_trust_revocation=True,
                creation_surface=MonitorCreationSurface.DASHBOARD,
            )

        async def main() -> None:
            svc = AutoNudgeService(base_dir=tmp_path)
            prior = await svc.add_monitor(
                slot_key="chat-1-1",
                kind="gh-pr",
                target="acme/widgets#42",
                objective="review_ready",
                cadence_secs=60,
                budgets=MonitorBudgets(max_runtime_secs=600),
                creation_surface=MonitorCreationSurface.DASHBOARD,
            )
            kept = await svc.add("chat-2-2", "watch that", idle_secs=60)

            # Rolled back: the prior returns with its state, the replacement is gone.
            total = self._two_loops_with_judge_state(prior.id, kept.id)
            await replace(svc, prior, "rolled-back")
            self._assert_nothing_was_forgotten(prior.id, kept.id, total)
            judge.publish_pr_bodies("rolled-back", {"comment:1": "never read"})
            assert await svc.rollback_monitor_replacement("rolled-back") is True
            assert prior.id in svc._loops, "the prior row is live again"
            self._assert_nothing_was_forgotten(prior.id, kept.id, total)
            assert "rolled-back" not in judge._PR_BODIES, "the replacement's stash went"

            # Committed: now the prior is gone for good, and so is its state.
            total = self._two_loops_with_judge_state(prior.id, kept.id)
            await replace(svc, prior, "committed")
            svc.commit_monitor_replacement("committed")
            self._assert_only_a_was_forgotten(prior.id, kept.id, total)

        asyncio.run(main())

    def test_state_fits_the_ceiling_and_drops_oldest_first(self) -> None:
        evidence = [
            {
                "source": f"session:chat-{i}",
                "kind": point.KIND_TRANSCRIPT_TAIL,
                "age_s": float(i),
                "text": "x" * 900,
            }
            for i in range(40)
        ]
        trace: dict[str, Any] = {}
        state = point.build_state("watch the workers", evidence=evidence, trace=trace)
        assert trace["state_chars"] <= point.MAX_STATE_CHARS
        ages = [row["age_s"] for row in state["since_last_tick"]]
        assert ages == sorted(ages), "newest first"
        assert ages and max(ages) < 39.0, "the oldest items were the ones dropped"
        assert trace["dropped"] > 0

    def test_per_item_clip(self) -> None:
        state = point.build_state(
            "w",
            evidence=[
                {
                    "source": "s",
                    "kind": point.KIND_TRANSCRIPT_TAIL,
                    "age_s": 1.0,
                    "text": "y " * 4_500,
                }
            ],
        )
        assert len(state["since_last_tick"][0]["text"]) == point.MAX_ITEM_CHARS

    def test_instruction_is_clipped(self) -> None:
        state = point.build_state("i " * 4_500)
        assert len(state["loop"]["instruction"]) == point.MAX_INSTRUCTION_CHARS

    def test_last_verdict_is_carried(self) -> None:
        state = point.build_state(
            "w",
            evidence=[
                {
                    "source": "s",
                    "kind": point.KIND_PR_CHECKS,
                    "age_s": 1.0,
                    "text": "checks pending",
                }
            ],
            last_verdict={"outcome": "quiet", "evidence_items": 2},
        )
        assert state["last_verdict"]["outcome"] == "quiet"

    def test_scrub_drops_an_item_carrying_a_credential(self) -> None:
        assert point.evidence_item("pr:x#1", point.KIND_PR_CHECKS, 1.0, "AKIA" + "A" * 16) is None

    def test_unknown_kind_is_dropped(self) -> None:
        assert point.evidence_item("s", "not-a-kind", 1.0, "hello") is None

    def test_scrub_drop_everything_leaves_no_evidence(self) -> None:
        screened, dropped = point.screen_evidence(
            [
                {
                    "source": "s",
                    "kind": point.KIND_PR_CHECKS,
                    "age_s": 1.0,
                    "text": "AKIA" + "B" * 16,
                }
            ]
        )
        assert screened == [] and dropped == 1

    def test_the_cap_retains_the_newest_rows_across_targets(self) -> None:
        """The cap lands after the sort, so a later target keeps its newest rows.

        The collector groups rows by target and each group is chronological
        within itself, so a 2-target input is not globally newest-first. A cap
        taken off the front of that list would keep every stale row of the first
        target and shed the freshest rows of the second.
        """
        stale = [
            {
                "source": "chat-1",
                "kind": point.KIND_TRANSCRIPT_TAIL,
                "age_s": float(age),
                "text": f"stale {age}",
            }
            for age in range(300, 270, -1)
        ]
        fresh = [
            {
                "source": "chat-2",
                "kind": point.KIND_TRANSCRIPT_TAIL,
                "age_s": float(age),
                "text": f"fresh {age}",
            }
            for age in range(30, 0, -1)
        ]
        screened, dropped = point.screen_evidence([*stale, *fresh])
        assert len(screened) == point.MAX_EVIDENCE_ITEMS
        assert screened[0]["text"] == "fresh 1"
        texts = {row["text"] for row in screened}
        assert {f"fresh {age}" for age in range(1, 31)} <= texts
        assert dropped == len(stale) + len(fresh) - point.MAX_EVIDENCE_ITEMS

    def test_rows_the_cap_sheds_are_counted(self) -> None:
        items = [
            {
                "source": "chat-1",
                "kind": point.KIND_TRANSCRIPT_TAIL,
                "age_s": float(age),
                "text": f"row {age}",
            }
            for age in range(point.MAX_EVIDENCE_ITEMS + 5)
        ]
        screened, dropped = point.screen_evidence(items)
        assert len(screened) == point.MAX_EVIDENCE_ITEMS
        assert dropped == 5

    def test_a_fresh_scrub_refusal_is_counted_as_fresh(self) -> None:
        """The case the FALLBACK branch exists for: a loss arriving now may be actionable.

        Gating the branch on freshness must not weaken this direction. An item refused on
        the tick it first arrives is evidence the judge never saw, so the tick holds
        something it cannot send and must not read as calm.
        """
        refusals: dict[str, int] = {}
        point.screen_evidence([_refused_row(first_seen=True)], refusals)
        assert refusals.get("scrubbed") == 1, "the scrub refused the item"
        assert refusals.get("scrubbed_fresh") == 1, "and it counts as a fresh loss"

    def test_a_repeated_scrub_refusal_is_not_counted_as_fresh(self) -> None:
        """The same refused body must not fire for hours.

        The scrub refuses it on every tick the remark stays in the horizon, and pinned
        rows keep the delta non-empty, so the refusal branch is reached every tick.
        """
        refusals: dict[str, int] = {}
        point.screen_evidence([_refused_row(first_seen=False)], refusals)
        assert refusals.get("scrubbed") == 1, "still counted in the total, for the trace"
        assert not refusals.get("scrubbed_fresh"), (
            "a refusal on prose already answered is not a fresh loss -- counting it fires "
            "the loop every interval for as long as the remark stays in the horizon"
        )

    def test_an_unstamped_row_is_treated_as_fresh(self) -> None:
        """An absent flag means the reading could not say, and firing is the safe way.

        An older build's reading carries no flag at all. Reading that as 'already seen'
        would withhold a wake on evidence that may be new, so an unknown resolves to
        fresh.
        """
        refusals: dict[str, int] = {}
        point.screen_evidence([_refused_row(first_seen=None)], refusals)
        assert refusals.get("scrubbed_fresh") == 1, "an unknown stamp reads as fresh"

    def test_the_remark_item_carries_the_stamp_as_a_flag(self) -> None:
        """The screen acts on the flag, so rendering it into prose alone is not enough."""
        items = judge._remark_items(
            {
                "remarks": [
                    {"kind": "comment", "author": "a", "body": "x", "first_seen_this_tick": False},
                    {"kind": "comment", "author": "b", "body": "y", "first_seen_this_tick": True},
                    {"kind": "comment", "author": "c", "body": "z"},
                ]
            },
            "owner/repo#1",
            1_800_000_000.0,
        )
        assert [i.get("first_seen_this_tick") for i in items] == [False, True, None], (
            "the flag rides on the row, and an absent one stays absent rather than being "
            "asserted either way"
        )

    def test_a_pinned_summary_outlives_a_comment_body(self) -> None:
        """The char budget sheds prose before the pinned summaries, whatever their age.

        The built-in criteria are asked against the summaries (a failing check, a
        reading that is not whole), so they are pinned.
        """
        items = [
            {
                "source": "pr:o/r#1",
                "kind": point.KIND_PR_CHECKS,
                "age_s": 1.0,
                "text": "failed 0, pending 0, passed 92",
            },
            {
                "source": "pr:o/r#1",
                "kind": point.KIND_PR_STATE,
                "age_s": 2.0,
                "text": "state=open mergeability=mergeable",
            },
            {
                "source": "pr:o/r#1 by a-reviewer",
                "kind": point.KIND_PR_COMMENT,
                "age_s": 3_600.0,
                "text": "please add a guard " + "p" * 900,
            },
        ]
        original = point.MAX_STATE_CHARS
        try:
            point.MAX_STATE_CHARS = 600
            state = point.build_state("watch o/r#1", evidence=items)
        finally:
            point.MAX_STATE_CHARS = original
        kinds = sorted(row["kind"] for row in state["since_last_tick"])
        assert kinds == sorted(
            [point.KIND_PR_CHECKS, point.KIND_PR_STATE]
        ), "the evidence the criteria are asked against is pinned; the prose is shed"

    def test_a_pinned_summary_is_shed_last_rather_than_never(self) -> None:
        """The char ceiling still holds when the pinned rows alone exceed it.

        A state past the bound is refused whole rather than trimmed, so a pin that
        never yields would lose the entire reading instead of one row of it. Within
        the pinned tier the oldest goes first, so the freshest summary survives.
        """
        items = [
            {
                "source": "pr:o/r#1",
                "kind": point.KIND_PR_CHECKS,
                "age_s": 1.0,
                "text": "c" * 700,
            },
            {
                "source": "pr:o/r#1",
                "kind": point.KIND_PR_STATE,
                "age_s": 2.0,
                "text": "s" * 700,
            },
        ]
        original = point.MAX_STATE_CHARS
        try:
            point.MAX_STATE_CHARS = 900
            state = point.build_state("watch o/r#1", evidence=items)
            rendered = point._rendered_len(state)
        finally:
            point.MAX_STATE_CHARS = original
        kinds = [row["kind"] for row in state["since_last_tick"]]
        assert kinds == [point.KIND_PR_CHECKS], "the oldest pinned row is the one given up"
        assert rendered <= 900, "the ceiling holds even when only pinned rows are left"

    def test_the_oldest_item_goes_once_only_bodies_are_left(self) -> None:
        """With no summaries to shed, age decides again -- oldest first."""
        items = [
            {
                "source": "pr:o/r#1 by one",
                "kind": point.KIND_PR_COMMENT,
                "age_s": 10.0,
                "text": "newest " + "n" * 700,
            },
            {
                "source": "pr:o/r#1 by two",
                "kind": point.KIND_PR_COMMENT,
                "age_s": 9_000.0,
                "text": "oldest " + "o" * 700,
            },
        ]
        original = point.MAX_STATE_CHARS
        try:
            point.MAX_STATE_CHARS = 900
            state = point.build_state("watch o/r#1", evidence=items)
        finally:
            point.MAX_STATE_CHARS = original
        texts = [row["text"] for row in state["since_last_tick"]]
        assert any(text.startswith("newest") for text in texts)
        assert not any(text.startswith("oldest") for text in texts)

    def test_a_body_the_scrub_refuses_is_dropped_rather_than_redacted(self) -> None:
        """A remark body is third-party prose, so it goes through the same screen.

        A redaction that left part of a credential in place would be worse than losing
        one observation on a path whose failure direction is to spend the turn anyway.
        """
        assert (
            point.evidence_item(
                "pr:o/r#1 by a-reviewer",
                point.KIND_PR_COMMENT,
                10.0,
                f"use {github_classic(seed=32)} to reproduce",
            )
            is None
        )
        assert (
            point.evidence_item(
                "pr:o/r#1 by a-reviewer", point.KIND_PR_COMMENT, 10.0, "please add a guard"
            )
            is not None
        )

    def test_a_body_longer_than_the_item_bound_is_clipped(self) -> None:
        item = point.evidence_item(
            "pr:o/r#1 by a-reviewer", point.KIND_PR_COMMENT, 10.0, "x " * 2_500
        )
        assert item is not None
        assert len(item["text"]) == point.MAX_ITEM_CHARS


class TestEmptyDelta:
    """An empty delta is QUIET only when every target was READ and had nothing new.

    An unread target or scrub-shed evidence is not calm. Each branch is told apart by
    its body, so a test cannot reach the right verdict for the wrong reason.
    """

    def test_every_target_read_and_nothing_new_is_quiet(self) -> None:
        verdict = asyncio.run(point.judge_tick("watch", evidence=[], dropped=0))
        assert verdict.outcome is Outcome.QUIET
        assert "no new evidence" in verdict.body

    def test_targets_past_the_cap_count_as_dropped(self) -> None:
        """A bound that silently shrinks the reading must not make it look complete.

        With ``dropped`` at zero, a quiet about the targets that fit would suppress a turn
        the omitted one might have needed.
        """
        over = [f"chat-{n}-{n}" for n in range(judge.MAX_TARGETS + 2)]

        async def read_session(target: str, since: int) -> tuple[list[dict], int, int | None]:
            return [], since, since

        _, dropped = asyncio.run(
            judge.collect_evidence(over, cursors={}, read_session=read_session, read_pr=None)
        )
        assert dropped >= 2, "both targets past the cap are counted"

    def test_a_message_naming_more_sessions_than_the_cap_is_not_quiet(self) -> None:
        """The cap's drop count must survive the real path: parse, collect, judge.

        With no ``targets`` list the sessions come from the loop's message. If parsing
        cuts that list at the cap, the collector never sees the overflow, reports zero
        dropped, and a calm reading of the first sessions suppresses the turn the last
        one asked for.
        """
        sessions = [f"chat-w{n}-1" for n in range(judge.MAX_TARGETS + 1)]
        message = "Patrol these workers and wake me on BLOCKED: " + " ".join(sessions)
        targets = judge.parse_targets({}, message)

        async def read_session(target: str, since: int) -> tuple[list[dict], int, int | None]:
            return [], since, since

        _, dropped = asyncio.run(
            judge.collect_evidence(targets, cursors={}, read_session=read_session, read_pr=None)
        )
        assert dropped == 1, f"targets={targets!r} dropped={dropped}: the last session was lost"
        verdict = asyncio.run(point.judge_tick(message, evidence=[], dropped=dropped))
        assert verdict.outcome is Outcome.FALLBACK

    def test_a_dropped_target_is_fallback_not_quiet(self) -> None:
        verdict = asyncio.run(point.judge_tick("watch", evidence=[], dropped=1))
        assert verdict.outcome is Outcome.FALLBACK
        assert "could not read every target" in verdict.body

    def test_a_dropped_target_fires_even_when_another_target_yielded_rows(self) -> None:
        """One unread target is enough, whatever the readable ones produced.

        The blind-tick check has to sit ABOVE the empty-delta branch: a talkative target
        makes the delta non-empty, so that branch never sees the drop.
        """
        rows = [
            {
                "source": "session:chat-2-2",
                "kind": point.KIND_TRANSCRIPT_TAIL,
                "age_s": 1.0,
                "text": "WORKING",
            }
        ]
        verdict = asyncio.run(point.judge_tick("watch", evidence=rows, dropped=1))
        assert verdict.outcome is Outcome.FALLBACK
        assert "could not read every target" in verdict.body

    def test_a_fresh_scrub_refusal_fires_the_tick(self) -> None:
        """A loss arriving now may be the actionable half, so the tick must not read calm.

        A survivor keeps the delta non-empty, so the empty-delta branch above cannot
        answer this one -- it reaches the scrub branch, which fires.
        """
        rows = [
            _refused_row(first_seen=True),
            {
                "source": "pr:owner/repo#1",
                "kind": point.KIND_PR_STATE,
                "age_s": 1.0,
                "text": "open, mergeable",
            },
        ]
        verdict = asyncio.run(point.judge_tick("watch", evidence=rows, dropped=0))
        assert verdict.outcome is Outcome.FALLBACK
        assert "could not send every evidence item" in verdict.body

    @pytest.mark.parametrize("kind", ["private-key-block", "vendor-key"])
    def test_a_fresh_remark_whose_cut_crosses_a_key_fires_the_tick(self, kind: str) -> None:
        """A key starts inside a remark's cap and runs past it. The cut leaves it out, and the
        scrub finds nothing in the words before it, so the loss itself is counted."""
        body = "Please rotate this:\n" + PEM_BEGIN_PLAIN + "\n" + ("QUJD" * 16 + "\n") * 20
        if kind == "vendor-key":
            body = "w " * 335 + "sk-" + "a1B2c3D4e5" * 3 + " in the log"
        verdict = asyncio.run(point.judge_tick("watch", evidence=_pr_rows(body), dropped=0))
        assert verdict.outcome is Outcome.FALLBACK
        assert "could not send every evidence item" in verdict.body

    @pytest.mark.parametrize("first_seen", [True, False])
    def test_a_key_the_total_budget_leaves_out_is_counted_once_while_new(self, first_seen) -> None:
        """The second cut, against all bodies together, and the tick after the remark was seen."""
        key = "sk-" + "a1B2c3D4e5" * 3
        bodies = [("w " * 700)[:699] + "w"] * 3 + [("w " * 700)[:399] + "w"]
        last = "w " * 140 + key + " and more words after it"
        trace: dict[str, Any] = {}
        point.build_state("w", evidence=_pr_rows(*bodies, last, first_seen=first_seen), trace=trace)
        assert trace["scrubbed"] == 1 and trace["scrubbed_fresh"] == int(first_seen)

    @pytest.mark.parametrize(
        "body",
        [
            "the key is ghp_\x1b[0m" + github_classic()[4:],
            "+AWS_SESSION_TOKEN=" + session_token() + "\nis in the diff",
        ],
        ids=["control-code-in-the-key", "key-read-at-a-line-start"],
    )
    def test_a_remark_whose_key_the_rendering_hides_is_a_refusal(self, body: str) -> None:
        trace: dict[str, Any] = {}
        assert gate.scrub_reason("", [], unclipped=body) is not None
        state = point.build_state("watch", evidence=_pr_rows(body), trace=trace)
        assert trace["scrubbed_fresh"] == 1
        assert point.KIND_PR_COMMENT not in [row["kind"] for row in state["since_last_tick"]]

    def test_text_the_cut_keeps_nothing_of_is_a_refusal(self) -> None:
        """One run with no space past the cap: the item would say nothing but the mark."""
        run = "https://example.com/" + "a" * point.MAX_ITEM_CHARS
        refusals: dict[str, int] = {}
        assert point.evidence_item("s", point.KIND_TRANSCRIPT_TAIL, 1.0, run, refusals) is None
        assert refusals == {"scrubbed": 1, "scrubbed_fresh": 1}
        assert point.evidence_item("s", point.KIND_TRANSCRIPT_TAIL, 1.0, f"see {run}", refusals)
        verdict = asyncio.run(point.judge_tick("watch", evidence=_pr_rows(run), dropped=0))
        assert verdict.outcome is Outcome.FALLBACK
        assert "could not send every evidence item" in verdict.body

    def test_a_remark_the_budget_leaves_no_room_for_is_not_a_refusal(self) -> None:
        """Three characters are left for it: its length is why it goes, not a key."""
        bodies = [("w " * 700)[:699] + "w"] * 3 + [("w " * 700)[:696] + "w"]
        trace: dict[str, Any] = {}
        rows = _pr_rows(*bodies, "Please rename this field")
        point.build_state("watch", evidence=rows, trace=trace)
        assert trace["scrubbed"] == 0
        assert rows[-1]["text"].endswith("(body clipped), no body text")

    def test_an_ordinary_long_remark_is_not_counted_as_a_refusal(self) -> None:
        trace: dict[str, Any] = {}
        rows = _pr_rows("It is needed. " * 100)
        assert any("(body clipped)" in row["text"] for row in rows)
        point.build_state("watch", evidence=rows, trace=trace)
        assert trace["scrubbed"] == 0 and trace["scrubbed_fresh"] == 0

    def test_an_item_whose_own_cut_leaves_a_key_out_is_a_refusal(self) -> None:
        key = "sk-" + "a1B2c3D4e5" * 3
        text = ("w " * point.MAX_ITEM_CHARS)[: point.MAX_ITEM_CHARS - 20] + key + " tail"
        refusals: dict[str, int] = {}
        assert point.evidence_item("s", point.KIND_TRANSCRIPT_TAIL, 1.0, text, refusals) is None
        assert refusals == {"scrubbed": 1, "scrubbed_fresh": 1}

    def test_a_repeated_scrub_refusal_does_not_fire_the_tick(self) -> None:
        """A repeated refusal does not fire, pinned at the verdict rather than the counter.

        The pinned state row keeps the delta non-empty, so gating on the TOTAL refusal
        count would fire every interval while the remark stays in the horizon.
        """
        rows = [
            _refused_row(first_seen=False),
            {
                "source": "pr:owner/repo#1",
                "kind": point.KIND_PR_STATE,
                "age_s": 1.0,
                "text": "open, mergeable",
            },
        ]
        trace: dict[str, object] = {}
        verdict = asyncio.run(point.judge_tick("watch", evidence=rows, dropped=0, trace=trace))
        # The body, not the outcome: with no provider configured this tick answers
        # FALLBACK for its own reason further down, and that is fine. What must not
        # happen is taking the PARTIAL-SHED exit, and the body is what names it.
        assert "could not send every evidence item" not in verdict.body, (
            "a refusal on already-answered prose must not take the partial-shed exit -- "
            "the pinned rows make this branch reachable on every tick for hours"
        )

    def test_a_quiet_empty_delta_reports_zero_items_and_no_answers(self) -> None:
        """The notice and the verdict record are built from the trace on this path too.

        A quiet tick writes one transcript row, so the count it reports has to come
        from the same out-parameter every other path fills; a caller left reading the
        list it passed in would render a judged-on count for a tick with nothing in it.
        """
        trace: dict[str, Any] = {}
        verdict = asyncio.run(point.judge_tick("watch", evidence=[], dropped=0, trace=trace))
        assert verdict.outcome is Outcome.QUIET
        assert trace["evidence_items"] == 0
        assert trace["answers"] is None

    def test_the_tick_hands_the_point_its_dropped_count(self) -> None:
        """The caller holds the count and the point decides on it.

        A collector reporting an unreadable target and a caller that does not forward
        it produce the one indistinguishable failure on this path: the point sees an
        empty delta with nothing dropped and rules the tick calm, so a blind tick is
        suppressed and reads in the transcript exactly like a quiet one.
        """
        from kiro_crew.monitoring import gated_tick

        source = inspect.getsource(gated_tick.judge_tick_is_quiet)
        assert "dropped=dropped" in source, "the collector's count reaches the point"


def _session_row(age: float, text: str, *, seen: bool | None = None) -> dict[str, object]:
    row: dict[str, object] = {
        "source": "session:chat-2-2",
        "kind": point.KIND_TRANSCRIPT_TAIL,
        "age_s": age,
        "text": text,
    }
    if seen is not None:
        row["first_seen_this_tick"] = not seen
    return row


class TestNothingNewIsLostAndJudgedCalm:
    """A bound that sheds a FRESH item makes the tick fire.

    Already-seen items are context and go first; a fresh item is the delta, and a
    session row past the read cursor is never offered again.
    """

    def test_the_item_cap_sheds_seen_items_before_fresh_ones(self) -> None:
        seen = [_session_row(float(age), f"seen {age}", seen=True) for age in range(10)]
        fresh = [
            _session_row(float(age), f"fresh {age}")
            for age in range(100, 100 + point.MAX_EVIDENCE_ITEMS)
        ]
        refusals: dict[str, int] = {}
        screened, dropped = point.screen_evidence([*seen, *fresh], refusals)
        assert {row["text"] for row in screened} == {row["text"] for row in fresh}
        assert dropped == len(seen)
        assert not refusals.get("shed_fresh"), "only already-seen context was given up"

    def test_the_item_cap_counts_every_fresh_item_it_sheds(self) -> None:
        fresh = [
            _session_row(float(age), f"row {age}") for age in range(point.MAX_EVIDENCE_ITEMS + 3)
        ]
        refusals: dict[str, int] = {}
        point.screen_evidence(fresh, refusals)
        assert refusals.get("shed_fresh") == 3

    def test_the_char_budget_sheds_seen_items_first(self) -> None:
        items = [
            _session_row(1.0, "DONE: shipped"),
            _session_row(500.0, "s" * 900, seen=True),
            _session_row(600.0, "t" * 900, seen=True),
        ]
        trace: dict[str, Any] = {}
        original = point.MAX_STATE_CHARS
        try:
            point.MAX_STATE_CHARS = 600
            state = point.build_state("watch", evidence=items, trace=trace)
        finally:
            point.MAX_STATE_CHARS = original
        assert [row["text"] for row in state["since_last_tick"]] == ["DONE: shipped"]
        assert trace["shed_fresh"] == 0

    def test_the_char_budget_counts_a_fresh_item_it_sheds(self) -> None:
        items = [_session_row(float(age), f"step {age} " + "x" * 900) for age in range(1, 4)]
        trace: dict[str, Any] = {}
        original = point.MAX_STATE_CHARS
        try:
            point.MAX_STATE_CHARS = 1_500
            point.build_state("watch", evidence=items, trace=trace)
        finally:
            point.MAX_STATE_CHARS = original
        assert trace["shed_fresh"] >= 1

    def test_a_busy_worker_whose_rows_do_not_fit_fires_the_tick(self) -> None:
        """More fresh text than the budget holds must wake, not be judged on a slice."""
        rows = [_session_row(float(age), f"step {age} " + "x" * 900) for age in range(2, 14)]
        rows.append(_session_row(1.0, "DONE: shipped"))
        verdict = asyncio.run(point.judge_tick("watch", evidence=rows, dropped=0))
        assert verdict.outcome is Outcome.FALLBACK
        assert "could not send every evidence item" in verdict.body

    def test_shedding_only_seen_context_does_not_take_the_shed_exit(self) -> None:
        rows = [_session_row(float(age), "y" * 900, seen=True) for age in range(2, 14)]
        rows.append(_session_row(1.0, "WORKING"))
        verdict = asyncio.run(point.judge_tick("watch", evidence=rows, dropped=0))
        assert "could not send every evidence item" not in verdict.body


#: Where a check run's name can hold a key, as ``(workflow name, check name)``: at its
#: start, after words, and across each cap the name meets on its way to the judge.
_NAME_PLACES = {
    "start": lambda key: ("CI", key),
    "after-words": lambda key: ("CI", f"deploy (linux) | {key}"),
    "across-the-name-cap": lambda key: ("CI", "w " * 50 + key),
    "across-the-lane-cap": lambda key: ("build " * 19, "w " * 45 + key),
    "workflow": lambda key: (f"run {key}", "test"),
}


def _asked_about(*items: dict[str, Any]) -> str:
    """The judge's request for a board of *items*, from the forge's rows to the wire."""
    asked: list[str] = []

    async def spy(_point: str, state: Any, questions: Any, **_kwargs: Any) -> None:
        asked.append(json.dumps([state, [q.prompt for q in questions]], ensure_ascii=False))

    checks, _seen, _chosen = gh_pr._collapse(list(items))
    facts = _observation(checks=checks, checks_complete=True).as_facts()
    rows = judge.pr_evidence(facts, "acme/widgets#42", now_ts=1_800_000_000.0)
    with patch("kiro_crew.decisions.decide", spy):
        asyncio.run(point.judge_tick("watch", evidence=rows, dropped=0))
    assert len(asked) == 1, "the board alone is asked about"
    return asked[0]


@pytest.mark.parametrize("place", _NAME_PLACES)
def test_no_request_holds_part_of_a_key_from_a_check_run(place: str) -> None:
    """A label's fold rewrites quotes, "=", "&", "@" and line breaks, which most keys are
    read by, so the gate finds nothing in the folded name. Every key the detector knows."""
    fold = irq._SAFE_LABEL_RE
    held, tried = [], 0
    for case, text in CUT_CORPUS:
        workflow, name = _NAME_PLACES[place](text)
        item = {"name": name, "workflowName": workflow, "conclusion": "FAILURE"}
        raw = workflow + "\n" + name
        spans = spans_of(raw)
        if not spans:
            continue  # words before it leave nothing the detector reads
        tried += 1
        outside, at = "", 0
        for start, end in spans:
            outside, at = outside + raw[at:start] + "\n", end
        outside = fold.sub("_", outside + raw[at:])
        request = _asked_about(item)
        for start, end in spans:
            value = fold.sub("_", raw[start:end])
            parts = {value[i : i + 6] for i in range(max(1, len(value) - 5))}
            if [part for part in parts if part in request and part not in outside]:
                held.append(case)
    assert tried > 150
    assert held == [], f"{len(held)} of {tried} requests hold part of a key: {held[:5]}"


def test_check_names_that_differ_only_in_a_key_stay_two_lanes() -> None:
    def run(key: str, conclusion: str, started: str) -> dict[str, Any]:
        name = f"deploy --password '{key}' to staging"
        return {"name": name, "conclusion": conclusion, "startedAt": started}

    one, two = "correct horse battery1", "correct horse battery2"
    board = [
        run(one, "FAILURE", "2026-01-01T00:00:00Z"),
        run(two, "SUCCESS", "2026-01-02T00:00:00Z"),
    ]
    checks, _seen, _chosen = gh_pr._collapse(board)
    assert sorted(row.bucket for row in checks) == ["failing", "passing"]
    assert len({row.name for row in checks}) == 1, "the label itself says nothing of the key"
    # A re-run of one of them is still that lane.
    again, _seen, _chosen = gh_pr._collapse([*board, run(one, "SUCCESS", "2026-01-03T00:00:00Z")])
    assert [row.bucket for row in again] == ["passing", "passing"]


def test_the_digest_of_a_long_label_does_not_depend_on_its_key() -> None:
    """So no guess at a short key can be checked against it, while the rest of the name can
    still tell two lanes apart."""

    def label(key: str, tail: str) -> str:
        return irq.sanitize_label(f"deploy password={key} " + "step " * 30 + tail)

    assert label("hunter2222", "linux") == label("Zq8Lm3Xv7R", "linux")
    assert label("hunter2222", "linux") != label("hunter2222", "windows")
    assert label("hunter2222", "linux")[-9] == "#"


class TestJudgeTickFallsOpen:
    """Every failure path reaches FALLBACK, which fires the loop."""

    def test_a_partial_scrub_shed_falls_back_rather_than_asking_a_half_question(self) -> None:
        """The surviving summaries are exactly the evidence that answers "nothing to do".

        A scrub that takes one comment body leaves the pinned board and state rows
        standing, so the delta is non-empty and the tick would put its question to a
        judge with the actionable half missing. The judge can then answer QUIET on
        evidence that never included the request.
        """
        trace: dict[str, Any] = {}
        verdict = asyncio.run(
            point.judge_tick(
                "watch",
                evidence=[
                    {
                        "source": "pr:acme/widgets#1",
                        "kind": point.KIND_PR_CHECKS,
                        "age_s": 1.0,
                        "text": "failed 1 (CI / Lint) passed 40",
                    },
                    {
                        "source": "pr:acme/widgets#1",
                        "kind": point.KIND_PR_COMMENT,
                        "age_s": 2.0,
                        "text": "please rotate AKIA" + "D" * 16,
                    },
                ],
                trace=trace,
            )
        )
        assert (
            verdict.outcome is Outcome.FALLBACK
        ), "something got through, so the total-shed branch cannot catch this"
        assert "every evidence item" in verdict.body
        assert trace["evidence_items"] == 1, "and the count reports only what could be sent"

    def test_a_fallback_publishes_the_screened_count(self) -> None:
        """A scrubbed-away tick reports zero items, not the input's length.

        The caller renders the notice and the verdict record from this count, so
        an unfilled trace would leave it reading the list it passed in -- which
        holds the rows the scrub rejected.
        """
        trace: dict[str, Any] = {}
        verdict = asyncio.run(
            point.judge_tick(
                "watch",
                evidence=[
                    {
                        "source": "s",
                        "kind": point.KIND_PR_CHECKS,
                        "age_s": 1.0,
                        "text": "AKIA" + "C" * 16,
                    }
                ],
                trace=trace,
            )
        )
        assert verdict.outcome is Outcome.FALLBACK
        assert "no evidence it could send" in verdict.body
        assert trace["evidence_items"] == 0
        assert trace["answers"] is None

    def test_refused_decision_is_fallback(self) -> None:
        async def refuse(*args: Any, **kwargs: Any) -> None:
            return None

        evidence = [
            {"source": "s", "kind": point.KIND_PR_CHECKS, "age_s": 1.0, "text": "checks pending"}
        ]
        with patch("kiro_crew.decisions.decide", refuse):
            verdict = asyncio.run(point.judge_tick("watch", evidence=evidence))
        assert verdict.outcome is Outcome.FALLBACK

    def test_raising_provider_is_fallback(self) -> None:
        async def boom(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError("provider exploded")

        evidence = [
            {"source": "s", "kind": point.KIND_PR_CHECKS, "age_s": 1.0, "text": "checks pending"}
        ]
        with patch("kiro_crew.decisions.decide", boom):
            verdict = asyncio.run(point.judge_tick("watch", evidence=evidence))
        assert verdict.outcome is Outcome.FALLBACK
