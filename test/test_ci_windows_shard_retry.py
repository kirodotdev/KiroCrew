"""The shard retry is loaded by the Windows backend shards, and by no other job.

``scripts/ci_shard_retry.py`` retries a shard's few failed tests once. These tests
read ``.github/workflows/ci.yml`` and pin how the ``backend-test-windows`` job
turns it on: the step's variables, the list of changed files, which pytest
invocations load the plugin, the summary step and the record's upload. The plugin's own rules are pinned by
``test/test_ci_shard_retry.py``.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from ai_review_workflows_helpers import _bash

from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_REPO_ROOT = Path(__file__).resolve().parents[1]
_WORKFLOW = _REPO_ROOT / ".github/workflows/ci.yml"
_PLUGIN = "-p scripts.ci_shard_retry"
_RECORD = "${{ runner.temp }}/ci-shard-retry.jsonl"
_CHANGED = "${{ runner.temp }}/ci-shard-retry-changed.txt"


def _retry_module():
    spec = importlib.util.spec_from_file_location(
        "ci_shard_retry_for_wiring", _REPO_ROOT / "scripts/ci_shard_retry.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def jobs() -> dict:
    return yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))["jobs"]


@pytest.fixture(scope="module")
def steps(jobs) -> list[dict]:
    return jobs["backend-test-windows"]["steps"]


@pytest.fixture(scope="module")
def run_tests(steps) -> dict:
    return next(s for s in steps if s.get("name", "").startswith("Run tests (Windows shard"))


def _step(steps: list[dict], name: str) -> dict:
    return next(s for s in steps if s.get("name") == name)


def test_the_step_sets_the_variables_the_plugin_reads(run_tests) -> None:
    retry = _retry_module()
    env = run_tests["env"]
    assert env[retry.ENV_ON] == "1"
    # The plugin retries on `pull_request` alone, so the event name is what
    # keeps push and merge-queue runs showing every failure.
    assert env[retry.ENV_EVENT] == "${{ github.event_name }}"
    assert env[retry.ENV_RECORD] == _RECORD
    assert env[retry.ENV_SHARD] == "windows-${{ matrix.group }}"
    assert env[retry.ENV_HEAD_SHA] == "${{ github.event.pull_request.head.sha }}"
    assert env[retry.ENV_CHANGED] == _CHANGED
    assert retry.enabled({retry.ENV_ON: env[retry.ENV_ON], retry.ENV_EVENT: "pull_request"})
    for event in ("push", "merge_group", "schedule", "workflow_dispatch"):
        assert not retry.enabled({retry.ENV_ON: env[retry.ENV_ON], retry.ENV_EVENT: event})


def _invocations(run_tests: dict) -> list[str]:
    script = run_tests["run"].replace("\\\n", " ")
    return [line for line in script.splitlines() if "python -m pytest" in line]


def _loads_the_retry(line: str) -> bool:
    return _PLUGIN in line or '"${RETRY[@]}"' in line


def _is_changed_files_loop(line: str) -> bool:
    return "${CHANGED[@]" in line


def test_the_corpus_gates_the_reduced_run_and_the_full_suite_load_the_plugin(run_tests) -> None:
    assert f"RETRY=({_PLUGIN})" in run_tests["run"]
    others = [line for line in _invocations(run_tests) if not _is_changed_files_loop(line)]
    assert others
    for line in others:
        assert _loads_the_retry(line), line
    # Each of the three kinds of run is among them.
    for marks in ("--file-shard-pins", "$REDUCED_SHA256", "$LEAF_GATES_SHA256"):
        assert any(marks in line for line in others), marks


def test_the_leaf_changed_files_loop_does_not_load_the_plugin(run_tests) -> None:
    # On a test-only pull request this loop, run on every shard, is the flake
    # check for the changed tests: a retry there would turn a test that fails
    # on some shards green.
    loops = [line for line in _invocations(run_tests) if _is_changed_files_loop(line)]
    assert loops
    for line in loops:
        assert not _loads_the_retry(line), line
    # The array every invocation shares never carries the plugin.
    shared = [line for line in run_tests["run"].splitlines() if "PROGRESS" in line and "=(" in line]
    assert shared
    assert not any("ci_shard_retry" in line for line in shared)


def test_the_changed_files_are_listed_before_the_tests_on_a_pull_request(steps, run_tests) -> None:
    names = [s.get("name", "") for s in steps]
    listed = names.index("List the files this pull request changed")
    ran = next(i for i, n in enumerate(names) if n.startswith("Run tests (Windows shard"))
    prewarm = next(i for i, n in enumerate(names) if n.startswith("Prewarm assertion rewrites"))
    # Before the prewarm, which stays the step right before the tests: nothing
    # may run between warming the cache and using it.
    assert listed < prewarm == ran - 1
    step = steps[listed]
    assert step["if"] == "${{ github.event_name == 'pull_request' }}"
    assert step["shell"] == "bash"
    # The step writes the very file the tests' step hands to the plugin.
    assert step["env"]["CHANGED_FILE"] == run_tests["env"][_retry_module().ENV_CHANGED]
    command = step["run"]
    # The pull request's own change: the merge commit against its first parent.
    retry = _retry_module()
    assert (
        f'{{ echo "{retry.CHANGED_MARKER}"; git -c core.quotepath=off diff --no-renames '
        '--name-only HEAD^1 HEAD; } > "$CHANGED_FILE"'
    ) in command
    # A deleted path is listed, and a renamed file under both names: a deleted or
    # moved conftest.py still makes the tests below it the pull request's own.
    assert "--no-renames" in command
    assert "--diff-filter" not in command
    # A path outside ASCII is written as it is, not quoted and escaped.
    assert "-c core.quotepath=off" in command
    # A list that could not be written leaves no file, and no file means no retry.
    assert 'rm -f "$CHANGED_FILE"' in command


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
        **UTF8_TEXT,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def test_the_listing_names_deleted_files_and_both_names_of_a_move(steps, tmp_path) -> None:
    # The job runs the step in Git Bash; on Windows the first `bash` on PATH can be
    # the WSL launcher, which runs nothing.
    bash = _bash()
    if bash is None:
        pytest.skip("the listing step needs Bash (Git Bash on Windows)")
    # A pull_request run checks out the merge commit, whose first parent is the
    # base branch's tip; the listing must name only what the pull request changed.
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    for rel in (
        "test/sub/conftest.py",
        "test/test_gone.py",
        "test/test_kept.py",
        "src/base_only.py",
    ):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "pr")
    _git(repo, "rm", "-q", "test/test_gone.py")
    (repo / "test/other").mkdir()
    _git(repo, "mv", "test/sub/conftest.py", "test/other/conftest.py")
    (repo / "test/test_kept.py").write_text("x = 2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "the pull request")
    _git(repo, "checkout", "-q", "main")
    (repo / "src/base_only.py").write_text("x = 3\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "the base moves on")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "pr")

    listed = tmp_path / "changed.txt"
    step = _step(steps, "List the files this pull request changed")
    subprocess.run(
        [bash, "-c", step["run"]],
        cwd=repo,
        env={**os.environ, "CHANGED_FILE": listed.as_posix()},
        check=True,
        capture_output=True,
        **UTF8_TEXT,
    )
    retry = _retry_module()
    changed = retry.changed_files({retry.ENV_CHANGED: str(listed)})
    assert changed == {
        "test/sub/conftest.py",
        "test/other/conftest.py",
        "test/test_gone.py",
        "test/test_kept.py",
    }
    # The conftest.py moved away still makes the tests in its old folder the pull
    # request's own.
    assert retry.changed_for("test/sub/test_a.py", changed) == "test/sub/conftest.py"


def test_the_summary_runs_on_a_red_shard_too(steps, run_tests) -> None:
    step = _step(steps, "Summarize the shard retry")
    assert step["if"] == "${{ always() }}"
    assert step["shell"] == "bash"
    assert step["run"] == "python scripts/ci_shard_retry.py summary"
    # It reads the record the tests' step wrote.
    record = _retry_module().ENV_RECORD
    assert step["env"][record] == run_tests["env"][record]


def test_the_record_is_uploaded_per_shard_from_a_red_shard_too(steps, run_tests) -> None:
    step = _step(steps, "Upload the shard retry record")
    assert step["if"] == "${{ always() }}"
    assert step["uses"].startswith("actions/upload-artifact@")
    assert step["with"]["name"] == "windows-shard-retry-${{ matrix.group }}"
    # It uploads the record the tests' step wrote.
    assert step["with"]["path"] == run_tests["env"][_retry_module().ENV_RECORD]
    # A shard that retried nothing wrote no record; that is not a failure.
    assert step["with"]["if-no-files-found"] == "ignore"


def test_the_summary_and_the_upload_come_after_the_tests(steps) -> None:
    names = [s.get("name", "") for s in steps]
    ran = next(i for i, name in enumerate(names) if name.startswith("Run tests (Windows shard"))
    assert (
        ran
        < names.index("Summarize the shard retry")
        < names.index("Upload the shard retry record")
    )


def _loading_steps(jobs: dict) -> list[tuple[str, dict]]:
    """``(job name, step)`` for every step of the workflow whose script loads the plugin."""
    return [
        (name, step)
        for name, job in jobs.items()
        for step in job["steps"]
        if "scripts.ci_shard_retry" in str(step.get("run", ""))
        and "python -m pytest" in str(step.get("run", ""))
    ]


def test_every_step_that_loads_the_plugin_is_given_the_changed_files(jobs) -> None:
    retry = _retry_module()
    loading = _loading_steps(jobs)
    assert loading
    for name, step in loading:
        # Without the list the plugin retries nothing; with it, never a pull
        # request's own test.
        assert (step.get("env") or {}).get(retry.ENV_CHANGED), name
        assert (step.get("env") or {}).get(retry.ENV_ON) == "1", name


def test_no_invocation_that_measures_coverage_loads_the_plugin(jobs) -> None:
    # A shard that feeds the coverage gate does not load the plugin: wiring one
    # to it is a workflow change this pin holds back until it is made on purpose.
    loading = _loading_steps(jobs)
    assert loading
    for name, step in loading:
        script = step["run"].replace("\\\n", " ")
        lines = [line for line in script.splitlines() if "python -m pytest" in line]
        assert lines, name
        for line in lines:
            if _PLUGIN in line or '"${RETRY[@]}"' in line:
                assert "--no-cov" in line, (name, line)
