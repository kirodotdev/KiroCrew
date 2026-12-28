"""The PR Size approval handler and the Sensitive Change Review comment
workflow read an empty `head_sha` run listing through the head's check-runs
before they conclude that the run they re-run does not exist, and the comment
workflow names the next step when that run is still running."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from ai_review_workflows_helpers import (
    _bash,
    _fork_child_env,
    _proc_log,
    _script_file,
    _step_script,
    _workflow,
    _write_stub,
)

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

HEAD = "1234567890abcdef1234567890abcdef12345678"
AGENT_SIGNOFF_PATH = (
    Path(__file__).resolve().parents[1] / ".github" / "scripts" / "agent_signoff.py"
)
REPO = "example/repo"


HEAD_REF = "feature/sensitive"


def _run_step(tmp_path: Path, workflow: str, step: str, runs: dict, **env: str):
    """Run `step` of `workflow` against a stub gh whose run listings answer no
    runs while the head's check-runs name every run in `runs`. A run whose
    payload is None is named but cannot be read."""
    bash = _bash()
    if bash is None or os.name == "nt":
        pytest.skip("executes a workflow step; needs a POSIX bash")
    data, calls, stub_dir = tmp_path / "data", tmp_path / "calls", tmp_path / "bin"
    for d in (data, calls, stub_dir):
        d.mkdir()
    rows = [
        {"details_url": f"https://github.com/{REPO}/actions/runs/{run_id}/job/{run_id + 1}"}
        for run_id in runs
    ]
    (data / "checkruns.json").write_text(json.dumps({"check_runs": rows}))
    for run_id, payload in runs.items():
        if payload is not None:
            (data / f"run-{run_id}.json").write_text(json.dumps(payload))
    pull = {
        "head": {"sha": HEAD, "ref": HEAD_REF, "repo": {"full_name": REPO}},
        "base": {"ref": "main"},
    }
    (data / "pull.json").write_text(json.dumps(pull))
    _write_stub(
        stub_dir / "gh",
        'args="$*"\n'
        'case "$args" in\n'
        f'  *"/rerun"*) printf \'%s\\n\' "$args" >> "{calls}/rerun.txt"; exit "${{RERUN_RC:-0}}" ;;\n'
        f'  *"/issues/"*"/comments"*) cat >> "{calls}/notice.txt"; exit 0 ;;\n'
        '  *"/actions/workflows/"*"/runs"*)\n'
        '    printf \'{"total_count": 0, "workflow_runs": []}\'; exit 0 ;;\n'
        f'  *"/check-runs?"*filter=all*) cat "{data}/checkruns.json"; exit 0 ;;\n'
        '  *"/actions/runs/"*)\n'
        '    id="${args##*actions/runs/}"; id="${id%% *}"\n'
        f'    if [ -f "{data}/run-$id.json" ]; then cat "{data}/run-$id.json"; exit 0; fi\n'
        '    echo "gh: Server Error (HTTP 502)" >&2; exit 1 ;;\n'
        f'  *"/pulls/"*) cat "{data}/pull.json"; exit 0 ;;\n'
        "esac\n"
        'echo "unexpected gh call: $args" >&2\n'
        "exit 9\n",
    )
    _write_stub(stub_dir / "sleep", "exit 0\n")
    result = subprocess.run(
        [bash, _script_file(tmp_path, _step_script(_workflow(workflow), step))],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=tmp_path,
        env=_fork_child_env(tmp_path, stub_dir, REPO=REPO, **env),
        timeout=FALLBACK_TIMEOUT_SECS,
    )

    def read(name: str) -> str:
        f = calls / name
        return f.read_text(encoding="utf-8") if f.exists() else ""

    return result, read


def _run(
    run_id: int,
    workflow: str,
    event: str,
    head_sha: str = HEAD,
    pull_requests: list | None = None,
    head_branch: str = HEAD_REF,
    created_at: str = "2026-12-20T00:00:00Z",
) -> dict:
    return {
        "id": run_id,
        "created_at": created_at,
        "path": f".github/workflows/{workflow}",
        "event": event,
        "head_sha": head_sha,
        "head_branch": head_branch,
        "status": "completed",
        "pull_requests": [{"number": 7}] if pull_requests is None else pull_requests,
    }


class TestPrSizeOverride:
    def _rerun(self, tmp_path: Path, runs: dict):
        return _run_step(
            tmp_path, "pr-size-override.yml", "Re-run PR Size", runs, PR="7", HEAD=HEAD
        )

    def test_an_empty_listing_re_runs_the_pr_policy_run_the_check_runs_name(
        self, tmp_path: Path
    ) -> None:
        # The newest named run is another workflow's, and one PR Policy run
        # ran for another head: only this head's newest PR Policy run is re-run.
        runs = {
            300: _run(300, "pr-policy.yml", "pull_request"),
            310: _run(310, "pr-policy.yml", "pull_request"),
            320: _run(320, "pr-policy.yml", "pull_request", head_sha="f" * 40),
            330: _run(330, "ci.yml", "pull_request"),
        }
        result, read = self._rerun(tmp_path, runs)
        assert result.returncode == 0, _proc_log(result)
        assert read("rerun.txt").split() == [
            "api",
            "--method",
            "POST",
            f"repos/{REPO}/actions/runs/310/rerun",
        ], _proc_log(result)
        assert "has not run" not in result.stdout

    def test_a_named_run_that_cannot_be_read_is_a_read_failure(self, tmp_path: Path) -> None:
        result, read = self._rerun(tmp_path, {310: None})
        assert result.returncode == 0, _proc_log(result)
        assert read("rerun.txt") == ""
        assert "could not be read" in read("notice.txt"), _proc_log(result)
        assert "has not run" not in result.stdout


class TestSensitiveChangeReviewComment:
    def _rerun(
        self,
        tmp_path: Path,
        runs: dict,
        body: str = "## Sensitive change review",
        event: str = "issue_comment",
    ):
        event_file = tmp_path / "event.json"
        event_file.write_text(json.dumps({"comment": {"body": body}}), encoding="utf-8")
        return _run_step(
            tmp_path,
            "sensitive-change-review-comment.yml",
            "Re-run the check for the current head",
            runs,
            PR="7",
            EVENT_NAME=event,
            GITHUB_EVENT_PATH=str(event_file),
            AUTHOR="owner",
            DEFAULT_BRANCH="main",
            AGENT_SIGNOFF=str(AGENT_SIGNOFF_PATH),
        )

    AGENT_BODY = (
        "## Sensitive change review\n"
        "<!-- agent-signoff on_behalf_of=owner grant=https://github.com/example/repo/blob/main/"
        "docs/decisions/2026-12-18-agents-may-sign-off-for-owner.md -->\n"
        "Agent sign-off on behalf of @owner.\n"
        "Human permission: yes, sign the Sensitive Change record for me\n"
    )

    @pytest.mark.parametrize("created_at", ["2026-12-19T11:18:40Z", "", "not a time"])
    def test_an_agent_sign_off_on_an_old_run_re_runs_and_fails_naming_the_fix(
        self, tmp_path: Path, created_at: str
    ) -> None:
        # The old run's checkout has no grant entries, so its re-run refuses a valid grant
        # for the wrong reason; it still runs, so the check reflects the comment as it now
        # reads, and the job names the fix. A created_at that cannot be read is old.
        run = _run(400, "sensitive-change-review.yml", "pull_request_target", created_at=created_at)
        result, read = self._rerun(tmp_path, {400: run}, body=self.AGENT_BODY)
        assert result.returncode == 1, _proc_log(result)
        assert f"repos/{REPO}/actions/runs/400/rerun" in read("rerun.txt"), _proc_log(result)
        assert "started before agent sign-off was supported" in result.stdout, _proc_log(result)
        assert "Edit the PR title or body" in result.stdout

    def test_a_malformed_marker_on_an_old_run_gets_no_fresh_run_guidance(
        self, tmp_path: Path
    ) -> None:
        # The fresh run would name the malformed marker, so a fresh run is not the fix.
        body = self.AGENT_BODY.replace("on_behalf_of=owner", "on_behalf_of=someone")
        run = _run(400, "sensitive-change-review.yml", "pull_request_target", created_at="")
        result, read = self._rerun(tmp_path, {400: run}, body=body)
        assert result.returncode == 0, _proc_log(result)
        assert f"repos/{REPO}/actions/runs/400/rerun" in read("rerun.txt"), _proc_log(result)
        assert "started before agent sign-off was supported" not in result.stdout

    def test_a_body_too_large_for_the_environment_still_reaches_the_re_run(
        self, tmp_path: Path
    ) -> None:
        # About 150 KB of UTF-8: more than one environment entry may hold on Linux.
        body = self.AGENT_BODY + "\u6587" * 50_000
        run = _run(400, "sensitive-change-review.yml", "pull_request_target", created_at="")
        result, read = self._rerun(tmp_path, {400: run}, body=body)
        assert result.returncode == 1, _proc_log(result)
        assert f"repos/{REPO}/actions/runs/400/rerun" in read("rerun.txt"), _proc_log(result)
        assert "started before agent sign-off was supported" in result.stdout

    def test_a_failed_re_run_of_an_old_run_still_names_the_fix(self, tmp_path: Path) -> None:
        # A run past GitHub's re-run window refuses the re-run; the author still learns
        # that a fresh run is what judges an agent sign-off.
        run = _run(400, "sensitive-change-review.yml", "pull_request_target", created_at="")
        result, read = _run_step(
            tmp_path,
            "sensitive-change-review-comment.yml",
            "Re-run the check for the current head",
            {400: run},
            PR="7",
            EVENT_NAME="issue_comment",
            GITHUB_EVENT_PATH=str(self._event(tmp_path, self.AGENT_BODY)),
            AUTHOR="owner",
            DEFAULT_BRANCH="main",
            AGENT_SIGNOFF=str(AGENT_SIGNOFF_PATH),
            RERUN_RC="1",
        )
        assert result.returncode == 1, _proc_log(result)
        assert "could not be re-run" in result.stdout, _proc_log(result)
        assert "started before agent sign-off was supported" in result.stdout

    def test_a_module_that_did_not_load_never_stops_the_re_run(self, tmp_path: Path) -> None:
        run = _run(400, "sensitive-change-review.yml", "pull_request_target", created_at="")
        result, read = _run_step(
            tmp_path,
            "sensitive-change-review-comment.yml",
            "Re-run the check for the current head",
            {400: run},
            PR="7",
            EVENT_NAME="issue_comment",
            GITHUB_EVENT_PATH=str(self._event(tmp_path, self.AGENT_BODY)),
            AUTHOR="owner",
            DEFAULT_BRANCH="main",
            AGENT_SIGNOFF=str(tmp_path / "missing.py"),
        )
        # The module is only read after the re-run, and its failed load only drops the
        # guidance.
        assert result.returncode == 0, _proc_log(result)
        assert f"repos/{REPO}/actions/runs/400/rerun" in read("rerun.txt"), _proc_log(result)
        assert "re-run without the old-run guidance" in result.stdout, _proc_log(result)

    @staticmethod
    def _event(tmp_path: Path, body: str) -> Path:
        event_file = tmp_path / "event.json"
        event_file.write_text(json.dumps({"comment": {"body": body}}), encoding="utf-8")
        return event_file

    def test_a_review_always_re_runs(self, tmp_path: Path) -> None:
        # A review that withdraws an approval must reach the check whatever its body
        # says, or the check keeps passing on an approval that was withdrawn.
        run = _run(400, "sensitive-change-review.yml", "pull_request_target", created_at="")
        result, read = self._rerun(
            tmp_path, {400: run}, body=self.AGENT_BODY, event="pull_request_review"
        )
        assert result.returncode == 0, _proc_log(result)
        assert f"repos/{REPO}/actions/runs/400/rerun" in read("rerun.txt"), _proc_log(result)

    @pytest.mark.parametrize(
        ("body", "created_at"),
        [
            (AGENT_BODY, "2026-12-19T11:18:41Z"),
            # A person's record re-runs an old run exactly as before.
            ("## Sensitive change review", "2026-12-01T00:00:00Z"),
            # So does one that only quotes the marker in code.
            ("## Sensitive change review\n\n```\n" + AGENT_BODY + "```\n", "2026-12-01T00:00:00Z"),
        ],
    )
    def test_a_current_run_or_a_persons_record_re_runs(
        self, tmp_path: Path, body: str, created_at: str
    ) -> None:
        run = _run(400, "sensitive-change-review.yml", "pull_request_target", created_at=created_at)
        result, read = self._rerun(tmp_path, {400: run}, body=body)
        assert result.returncode == 0, _proc_log(result)
        assert f"repos/{REPO}/actions/runs/400/rerun" in read("rerun.txt"), _proc_log(result)

    def test_an_empty_listing_re_runs_the_run_the_check_runs_name(self, tmp_path: Path) -> None:
        # The newer named run is another pull_request_target workflow's on the
        # same head and PR: only the Sensitive Change Review run is re-run.
        runs = {
            400: _run(400, "sensitive-change-review.yml", "pull_request_target"),
            410: _run(410, "pr-readiness.yml", "pull_request_target"),
        }
        result, read = self._rerun(tmp_path, runs)
        assert result.returncode == 0, _proc_log(result)
        assert f"repos/{REPO}/actions/runs/400/rerun" in read("rerun.txt"), _proc_log(result)
        assert "No Sensitive Change Review run found" not in result.stdout

    def test_a_run_with_empty_pull_requests_is_found_by_head_sha_and_branch(
        self, tmp_path: Path
    ) -> None:
        # GitHub leaves `pull_requests` empty on pull_request_target runs. The
        # same-repo PR head ref still names this PR's run; another branch's run
        # at the same sha and a run of another workflow do not.
        runs = {
            400: _run(400, "sensitive-change-review.yml", "pull_request_target", pull_requests=[]),
            410: _run(
                410,
                "sensitive-change-review.yml",
                "pull_request_target",
                pull_requests=[],
                head_branch="other",
            ),
            420: _run(420, "pr-readiness.yml", "pull_request_target", pull_requests=[]),
        }
        result, read = self._rerun(tmp_path, runs)
        assert result.returncode == 0, _proc_log(result)
        assert f"repos/{REPO}/actions/runs/400/rerun" in read("rerun.txt"), _proc_log(result)

    def test_an_empty_pull_requests_run_on_another_branch_is_not_found(
        self, tmp_path: Path
    ) -> None:
        runs = {
            410: _run(
                410,
                "sensitive-change-review.yml",
                "pull_request_target",
                pull_requests=[],
                head_branch="other",
            ),
        }
        result, read = self._rerun(tmp_path, runs)
        assert result.returncode != 0, _proc_log(result)
        assert read("rerun.txt") == ""

    def test_a_run_still_running_after_the_wait_names_the_job_re_run(self, tmp_path: Path) -> None:
        # The run never reads back completed, so every poll is spent.
        run = _run(400, "sensitive-change-review.yml", "pull_request_target")
        run["status"] = "in_progress"
        result, read = self._rerun(tmp_path, {400: run})
        assert result.returncode == 1, _proc_log(result)
        assert read("rerun.txt") == ""
        assert (
            "run 400 is still running; once it completes, re-run this job." in result.stdout
        ), _proc_log(result)

    def test_a_named_run_that_cannot_be_read_is_a_read_failure(self, tmp_path: Path) -> None:
        result, read = self._rerun(tmp_path, {400: None})
        assert result.returncode != 0, _proc_log(result)
        assert read("rerun.txt") == ""
        assert "HTTP 502" in result.stderr, _proc_log(result)
        assert "No Sensitive Change Review run found" not in result.stdout
