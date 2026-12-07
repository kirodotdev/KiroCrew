"""PR Readiness holds a revision on a red Screenshot Evidence, and only on it.

Screenshot Evidence is one of four policies in the `PR Policy` job
(`pr-policy.yml`). A red run of that job may be red for PR Size, PR Scope or
Cross-Platform Portability alone, and none of those holds readiness. Every
policy step is `continue-on-error`, and the jobs API answers `success` for such
a step whatever it found, so the job ends with a step of its own, "Report
Screenshot Evidence to PR Readiness", whose conclusion is that one policy's.
Readiness reads it through `screenshot_evidence_verdict` in its retry helper,
from the verdict step and again from the publish step's pre-success re-check.

These tests run the workflows' own scripts against the `gh` stubs of
test_pr_readiness_evaluate.py and test_pr_readiness_publish.py.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from test_pr_readiness_evaluate import pytestmark  # noqa: F401 - same POSIX bash + jq skip
from test_pr_readiness_evaluate import Runner, _evaluate_script, _lane_log, _runs_json
from test_pr_readiness_publish import Runner as StepRunner
from test_pr_readiness_publish import _helper_script, _recheck_runner, _step

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
REPORT_STEP = "Report Screenshot Evidence to PR Readiness"
POLICY_JOB_NAME = "PR Policy"
POLICY_RUN_ID = 88100
POLICY_ATTEMPT = 2
JOBS_READ = f"actions/runs/{POLICY_RUN_ID}/attempts/{POLICY_ATTEMPT}/jobs"


def _policy_steps() -> list[dict]:
    doc = yaml.safe_load((WORKFLOWS / "pr-policy.yml").read_text(encoding="utf-8"))
    return doc["jobs"]["pr-policy"]["steps"]


def _jobs(report: str | None, *, job: str = POLICY_JOB_NAME) -> str:
    """One attempt's jobs as the API answers them. The policy step reads
    `success` although its policy failed: that is how a `continue-on-error`
    step reports, and why it cannot be the one readiness reads."""
    steps = [
        {"name": "Require visual evidence in the PR body", "conclusion": "success"},
        {"name": "Fail the job for every red policy", "conclusion": "failure"},
    ]
    if report is not None:
        steps.append({"name": REPORT_STEP, "conclusion": report})
    return json.dumps({"jobs": [{"name": job, "conclusion": "failure", "steps": steps}]})


class TestTheReportStep:
    def test_it_is_the_last_step_and_runs_after_a_red_verdict(self):
        steps = _policy_steps()
        report = steps[-1]
        assert report["name"] == REPORT_STEP
        assert [s.get("name") for s in steps].count(REPORT_STEP) == 1
        assert report["if"] == "${{ !cancelled() }}"
        assert "continue-on-error" not in report
        assert report["env"] == {
            "DETECT": "${{ steps.visual.outcome }}",
            "EVIDENCE": "${{ steps.screenshot-evidence.outcome }}",
        }
        assert "${{" not in report["run"], "outcomes reach the script via env only"

    def test_the_job_name_and_step_name_are_the_ones_readiness_reads(self):
        doc = yaml.safe_load((WORKFLOWS / "pr-policy.yml").read_text(encoding="utf-8"))
        assert doc["name"] == POLICY_JOB_NAME
        assert doc["jobs"]["pr-policy"]["name"] == POLICY_JOB_NAME
        helper = _helper_script()
        assert f'select(.name == "{POLICY_JOB_NAME}")' in helper
        assert f'select(.name == "{REPORT_STEP}")' in helper

    @pytest.mark.parametrize(
        ("detect", "evidence", "code"),
        [
            # Evidence found, or a waiver (the label or the body marker).
            ("success", "success", 0),
            # No user-visible surface changed.
            ("success", "skipped", 0),
            ("success", "failure", 1),
            # The diff could not be computed, so nothing was judged.
            ("failure", "skipped", 1),
            # The job failed before the detector ran.
            ("skipped", "skipped", 1),
        ],
    )
    def test_it_is_green_only_when_the_policy_is(self, detect: str, evidence: str, code: int):
        report = _policy_steps()[-1]
        proc = subprocess.run(
            ["bash", "-c", report["run"]],
            env={**os.environ, "DETECT": detect, "EVIDENCE": evidence},
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert proc.returncode == code, proc.stdout + proc.stderr


class TestTheVerdictStep:
    @pytest.fixture()
    def runner(self, tmp_path: Path) -> Runner:
        runner = Runner(tmp_path)
        # The stub answers every LANE_FILES lane from one shared page, and passes
        # codeql_pr_runs.json through with the paths it carries, so taking PR
        # Policy off the first and onto the second gives it a run of its own.
        runner.env["LANE_FILES"] = " ".join(
            f for f in runner.env["LANE_FILES"].split() if f != "pr-policy.yml"
        )
        return runner

    @staticmethod
    def _policy_run(runner: Runner, conclusion: str) -> None:
        run = {
            "id": POLICY_RUN_ID,
            "run_attempt": POLICY_ATTEMPT,
            "status": "completed",
            "conclusion": conclusion,
        }
        (runner.fixtures / "codeql_pr_runs.json").write_text(_runs_json("pr-policy.yml", [run]))

    @staticmethod
    def _calls(runner: Runner) -> str:
        return (runner.fixtures / "calls").read_text()

    def test_the_lane_is_the_policy_not_the_job(self):
        script = _evaluate_script()
        assert '"pr-policy.yml|Screenshot Evidence"' in script
        assert 'screenshot_evidence_verdict "$REPO" "$run"' in script

    def test_a_green_run_passes_without_reading_its_jobs(self, runner: Runner):
        self._policy_run(runner, "success")
        proc, outputs = runner.evaluate()
        assert proc.returncode == 0, proc.stderr
        assert outputs["status_state"] == "success"
        assert "/jobs" not in self._calls(runner)

    def test_a_run_red_for_another_policy_alone_still_passes(self, runner: Runner):
        # Cross-Platform Portability (say) failed the job; Screenshot Evidence
        # reported green, so readiness is unchanged by the red check.
        self._policy_run(runner, "failure")
        (runner.fixtures / "jobs.json").write_text(_jobs("success"))
        proc, outputs = runner.evaluate()
        assert proc.returncode == 0, proc.stderr
        assert outputs["status_state"] == "success"
        assert outputs["description"] == "Eligible automated validation passed for this revision"
        assert JOBS_READ in self._calls(runner)

    def test_a_red_screenshot_evidence_holds_the_revision(self, runner: Runner):
        self._policy_run(runner, "failure")
        (runner.fixtures / "jobs.json").write_text(_jobs("failure"))
        proc, outputs = runner.evaluate()
        assert proc.returncode == 0, proc.stderr
        assert outputs["status_state"] == "failure"
        assert outputs["label"] == "readiness: action required"
        assert "Screenshot Evidence (failure)" in _lane_log(proc)

    @pytest.mark.parametrize(
        "jobs",
        [
            # The job failed before it reached the report step.
            _jobs(None),
            # The report step was skipped.
            _jobs("skipped"),
            # A green step of that name in some other job answers nothing.
            _jobs("success", job="Not PR Policy"),
            json.dumps({"jobs": []}),
        ],
        ids=["no-report-step", "report-skipped", "another-job", "no-jobs"],
    )
    def test_a_red_run_without_a_green_report_holds_the_revision(self, runner: Runner, jobs: str):
        self._policy_run(runner, "failure")
        (runner.fixtures / "jobs.json").write_text(jobs)
        proc, outputs = runner.evaluate()
        assert proc.returncode == 0, proc.stderr
        assert outputs["status_state"] == "failure"
        assert "Screenshot Evidence (failure)" in _lane_log(proc)

    def test_a_timed_out_run_reads_as_any_lane_does(self, runner: Runner):
        self._policy_run(runner, "timed_out")
        proc, outputs = runner.evaluate()
        assert proc.returncode == 0, proc.stderr
        assert outputs["status_state"] == "failure"
        assert "Screenshot Evidence (timed_out)" in _lane_log(proc)
        assert "/jobs" not in self._calls(runner)

    def test_an_unreadable_jobs_list_is_not_evaluated(self, runner: Runner):
        self._policy_run(runner, "failure")
        (runner.fixtures / "jobs.json").write_text(_jobs("success"))
        proc, outputs = runner.evaluate(flaky_substr="/jobs", flaky_fails=3)
        assert proc.returncode == 0, proc.stderr
        assert outputs["status_state"] == "pending"
        assert "could not be evaluated" in outputs["description"]


class TestThePublishReCheck:
    @pytest.fixture()
    def runner(self, tmp_path: Path) -> StepRunner:
        runner = StepRunner(tmp_path, _step("Publish status and label"))
        return _recheck_runner(runner, "completed")

    @staticmethod
    def _policy_run(runner: StepRunner, *, status: str = "completed", conclusion: str) -> None:
        page = json.loads((runner.fixtures / "runs.json").read_text())
        page["workflow_runs"].append(
            {
                "id": POLICY_RUN_ID,
                "name": POLICY_JOB_NAME,
                "path": ".github/workflows/pr-policy.yml",
                "status": status,
                "conclusion": conclusion if status == "completed" else None,
                "run_attempt": POLICY_ATTEMPT,
                "run_started_at": "2026-08-07T19:00:30Z",
                "head_repository": {"full_name": "kirodotdev/KiroCrew"},
                "head_branch": "feat/x",
            }
        )
        (runner.fixtures / "runs.json").write_text(json.dumps(page))

    def test_the_lane_is_re_checked_through_the_same_function(self):
        publish = _step("Publish status and label")
        assert '--arg policy ".github/workflows/pr-policy.yml"' in publish
        assert 'screenshot_evidence_verdict "$REPO" "$policy_red"' in publish

    def test_a_run_red_for_another_policy_alone_publishes_success(self, runner: StepRunner):
        self._policy_run(runner, conclusion="failure")
        (runner.fixtures / "jobs.json").write_text(_jobs("success"))
        result = runner.run()
        assert result.published is not None
        assert result.published["state"] == "success"
        assert any(JOBS_READ in call for call in result.calls)

    def test_a_red_screenshot_evidence_publishes_failure(self, runner: StepRunner):
        self._policy_run(runner, conclusion="failure")
        (runner.fixtures / "jobs.json").write_text(_jobs("failure"))
        result = runner.run()
        assert result.published is not None
        assert result.published["state"] == "failure"
        assert "Screenshot Evidence" in result.published["description"]
        assert "readiness: action required" in result.added

    def test_an_unreadable_jobs_list_publishes_a_stamped_pending(self, runner: StepRunner):
        self._policy_run(runner, conclusion="failure")
        (runner.fixtures / "fail_jobs").touch()
        result = runner.run()
        assert result.published is not None
        assert result.published["state"] == "pending"
        assert result.published["description"].startswith("[read-failed]")

    def test_a_running_pr_policy_holds_the_success(self, runner: StepRunner):
        self._policy_run(runner, status="in_progress", conclusion="")
        result = runner.run()
        assert result.published is not None
        assert result.published["state"] == "pending"
        assert POLICY_JOB_NAME in result.published["description"]

    def test_a_green_run_publishes_success_without_reading_its_jobs(self, runner: StepRunner):
        self._policy_run(runner, conclusion="success")
        result = runner.run()
        assert result.published is not None
        assert result.published["state"] == "success"
        assert not any("/jobs" in call for call in result.calls)
