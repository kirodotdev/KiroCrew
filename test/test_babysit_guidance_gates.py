"""The guidance an agent copies must demonstrate a form that actually gates.

Every place that teaches an agent to arm a babysit loop must show the subject
as a full PR URL. Inference refuses a bare number, so a loop armed
from the example stayed on the plain timer and every interval spent a turn -- the
saving read as zero while the mechanism worked perfectly. Measured on a live
gateway: of six loops that asked to be gated, five had written a bare number and
only the one that wrote a URL was gated.

These tests assert the shipped text against the real inference function rather
than against a spelling, so they fail if an example is ever reworded back into a
form that cannot select a subject -- including the ``<owner>/<repo>`` placeholder
style, which reads fine to a human and does not infer.
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

from skill_script_helpers import load_skill_script

from kiro_crew.autonudge_authz import authorize_and_add_nudge
from kiro_crew.mcp_tools.control_parts.schemas import schemas
from kiro_crew.monitoring import github_pull_request
from kiro_crew.monitoring.github_pull_request import _normalize_checks
from kiro_crew.probes.targets import infer

ROOT = Path(__file__).resolve().parents[1]
PROMPT = ROOT / "src" / "kiro_crew" / "config" / "prompt.md"
BABYSIT_SKILL = (
    ROOT / "src" / "kiro_crew" / "builtin_skills" / "kirocrew-dev" / "babysit" / "SKILL.md"
)
SPEC = ROOT / "docs" / "system-specs" / "modules" / "babysit-pr-watch.md"
MONITOR_SPEC = ROOT / "docs" / "system-specs" / "modules" / "monitor-architecture.md"
PR_STATUS_SCRIPT = (
    ROOT
    / "src"
    / "kiro_crew"
    / "builtin_skills"
    / "kirocrew-dev"
    / "kirocrew-prepare-pr"
    / "scripts"
    / "pr_status.py"
)

_URL = re.compile(r"https://github\.com/\S+?/pull/\d+")


def _gating_urls(text: str) -> list[str]:
    """Every pull-request URL in ``text`` that inference actually accepts."""
    return [url for url in _URL.findall(text) if infer("Check %s now." % url) is not None]


def test_the_prompt_teaches_no_monitor_start_example_of_its_own() -> None:
    """The skill's worked example, pinned below, is the only one an agent copies."""
    body = PROMPT.read_text(encoding="utf-8")
    assert "monitor_start(" not in body
    assert "`kirocrew-dev/babysit`" in body


def test_the_babysit_example_message_names_its_subject_by_url() -> None:
    body = BABYSIT_SKILL.read_text(encoding="utf-8")
    # Anchor on the Example section: ``monitor_start(`` also appears far above it
    # as the tool's signature in the Overview, which carries no subject at all.
    example = body.index("## Example")
    start = body.index("monitor_start(", example)
    message = body[start : start + 400]
    assert _gating_urls(message), (
        "the babysit skill's worked example must name the pull request by a URL "
        "inference accepts, since the armed message is what agents copy"
    )


def test_a_bare_number_is_still_refused_so_the_ratchet_means_something() -> None:
    # Guards the guard: if inference ever started accepting a bare reference, the
    # two tests above would pass on the old wording and stop protecting anything.
    assert infer("Babysit PR #8184 (kirodotdev/KiroCrew), branch fix/x") is None
    assert infer("Check https://github.com/<owner>/<repo>/pull/123 now.") is None


def test_the_monitor_spec_names_the_function_that_enforces_the_collapse() -> None:
    """A rule whose named enforcer does not exist is a rule enforced nowhere.

    That section's own framing is that each rule is code, so it names the
    function carrying it on each side: a rename leaves the sentence pointing at
    nothing while still reading as an enforced guarantee. Both sides are named
    because the skill's status tool collapses the same rollup; a spec declaring
    them divergent would send an agent to reconcile by hand what the two
    implementations settle identically.
    """
    spec = " ".join(MONITOR_SPEC.read_text(encoding="utf-8").split())

    assert "_mark_superseded_rows" in spec
    assert callable(github_pull_request._mark_superseded_rows)
    assert "applies the same rule in `collapse_superseded`" in spec, (
        "the spec has to name the status tool's enforcer and say it is the same rule; "
        "a reader told only that the tool collapses cannot tell a label-keyed collapse "
        "from this one"
    )
    assert callable(_status_tool().collapse_superseded)
    assert "diverge on both halves of the rule" not in spec, (
        "a divergence note that outlives the divergence sends an agent to reconcile "
        "two implementations that already agree"
    )
    skill = " ".join(BABYSIT_SKILL.read_text(encoding="utf-8").split())
    assert "The bundled `pr_status.py` applies this rule" in skill, (
        "an agent reading the bundled tool's output has to know it keeps the live "
        "failures the typed provider keeps"
    )
    assert "does NOT yet follow this rule" not in skill
    assert "workflow DEFINITION plus the check name" in spec, (
        "the spec has to name the identity the engine keys on; a reader told only "
        "that it collapses cannot tell a label-keyed collapse from this one"
    )


def _status_tool():
    return load_skill_script("babysit_gates_pr_status", PR_STATUS_SCRIPT)


def test_the_skill_states_the_collapse_rule_the_typed_provider_implements() -> None:
    """The collapse rule and the provider must not disagree in silence.

    A hand-read rollup collapses re-run attempts to the newest per identity, and
    the structured provider does the same, keyed on the workflow RUN rather than on
    the display label: a label cannot prove two rows are one dispatch retried, but
    two different run ids can. Guidance saying the typed provider skips the collapse
    sends an agent chasing a row the provider already dropped, so the skill's
    sentence and the engine have to state one rule. This asserts both halves of it
    against the real normalization rather than against a spelling.
    """
    superseded = {
        "__typename": "CheckRun",
        "name": "test",
        "workflowName": "CI",
        "workflowDefinitionId": 7,
        "workflowRunEvent": "pull_request",
        "workflowRunId": 100,
        "workflowRunConclusion": "CANCELLED",
        "status": "COMPLETED",
        "conclusion": "CANCELLED",
        "workflowRunCreatedAt": "2026-08-21T00:00:00Z",
    }
    replacement = {
        **superseded,
        "workflowRunId": 200,
        "workflowRunConclusion": "SUCCESS",
        "conclusion": "SUCCESS",
        "workflowRunCreatedAt": "2026-08-22T00:00:00Z",
    }
    same_run_publisher = {
        **superseded,
        "conclusion": "SUCCESS",
        "workflowRunCreatedAt": "2026-08-21T00:00:02Z",
    }
    live_run_cancelled_row = {
        **superseded,
        "workflowRunConclusion": "FAILURE",
    }

    across_runs = _normalize_checks([superseded, replacement])
    within_one_run = _normalize_checks([superseded, same_run_publisher])
    live_run = _normalize_checks([live_run_cancelled_row, replacement])

    assert sorted(check.state for check in across_runs) == ["passed", "superseded"], (
        "a newer run displaces the CANCELLED attempt it replaced, so that row must "
        "carry no verdict and never wake the session; it is retained under the "
        "terminal superseded state rather than deleted, and a row that reached a "
        "verdict is kept live"
    )
    assert sorted(check.state for check in within_one_run) == ["failed", "passed"], (
        "two rows of ONE run are concurrent, so collapsing them by start time "
        "would erase a live failure the job actually reported"
    )
    assert sorted(check.state for check in live_run) == ["failed", "passed"], (
        "the row's own cancellation is not displacement: its RUN concluded FAILURE, "
        "so the row is live and dropping it would report a failed run as ready"
    )
    # The skill's status tool reads the same flat rows and must reach the same
    # three answers, by removal: the displaced attempt gone, both rows of one run
    # kept, a cancelled row of a live run kept. One rule, two enforcers.
    collapse = _status_tool().collapse_superseded
    assert collapse([superseded, replacement]) == [replacement]
    assert collapse([superseded, same_run_publisher]) == [superseded, same_run_publisher]
    assert collapse([live_run_cancelled_row, replacement]) == [live_run_cancelled_row, replacement]
    body = BABYSIT_SKILL.read_text(encoding="utf-8")
    collapsed = " ".join(body.split())
    assert "keyed on the workflow DEFINITION's id plus the check name" in collapsed
    assert "Two rows of ONE run are not a retry and both stay" in collapsed
    assert "any completed row of a replaced round still reads as live" in collapsed
    assert "its own RUN concluded CANCELLED" in collapsed, (
        "displacement is the RUN's cancellation, so the skill must not tell an agent "
        "to read the row's own conclusion as proof a newer run replaced it"
    )


def test_the_spec_states_the_arming_gate_default_the_chokepoint_implements() -> None:
    """The ungated default is the one a new caller inherits by writing nothing.

    Only the two ``monitor_start`` surfaces ask for the gate. Every other caller
    reaches ``authorize_and_add_nudge`` without naming a value and inherits its
    parameter default, so the spec has to say which way that resolves: gating is
    the state that can silently stop work, so an unnamed value spends a turn per
    interval instead of arming a watch that deactivates itself.
    """
    default = inspect.signature(authorize_and_add_nudge).parameters["gate"].default

    assert default is False, (
        "the shared arming chokepoint defaults ungated; flipping it silently "
        "changes what every non-monitor_start caller arms"
    )
    spec = " ".join(SPEC.read_text(encoding="utf-8").split())
    assert "defaults every other caller UNGATED" in spec
    assert "gating is the state that can silently stop work" in spec.lower()


def test_the_skill_answers_the_irreproducible_verdict_it_warns_about() -> None:
    """A named hazard with no response is half a rule.

    The skill tells a reader that identical trees may receive different verdicts,
    which makes a finding's third raise ambiguous: either the rebuttal missed it,
    or the lane is not reproducible. Re-running that lane on the unchanged head is
    the only thing that separates those, so the hazard and its response have to
    ship together.
    """
    body = " ".join(BABYSIT_SKILL.read_text(encoding="utf-8").split())

    assert "identical trees may receive different verdicts" in body, (
        "the hazard this response exists for is gone; drop the response too, or "
        "restore the hazard"
    )
    assert "re-run that lane on the unchanged head" in body


def test_a_check_at_a_set_time_goes_to_the_tool_a_message_cannot_end() -> None:
    """A queued message ends a ``wait``, so a check that rests on one is lost. The skill and
    the tool's own description both name ``schedule``: an agent often takes ``wait`` without
    reading the skill."""
    body = " ".join(BABYSIT_SKILL.read_text(encoding="utf-8").split())
    row = next(line for line in body.split("| ") if line.startswith("A check the user wants"))
    assert "in 3 minutes" in row
    assert "end the turn once it says the check is set" in body
    assert "If it refuses or you do not have it, use the next row" in body
    assert "a check they want at a set time goes to `schedule`" in body

    wait = next(tool for tool in schemas() if tool["name"] == "wait")["description"]
    assert "at a time or after a delay" in wait
    assert "use `schedule` if you have it" in wait
