"""The measured non-root boundary and the complete Linux migration contract."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml
from test_ci_fleet_routing_expression_parity import (
    _CANONICAL_BENCH_LINUX_SHARD_EXPR,
    _CANONICAL_CONSUMER_EXPR,
    _CANONICAL_CONSUMER_EXPR_LARGE,
)

from conftest import _find_posix_test_shell

_REPO_ROOT = Path(__file__).resolve().parents[1]
_ACTION_REF = "./.github/actions/run-as-runner"
_CI_SHELL = "/usr/local/bin/ci-shell {0}"
_LARGE = _CANONICAL_CONSUMER_EXPR_LARGE
# A hosted lane that stays off the CodeBuild fleet but takes the organization's
# larger-runner group where it can reach one.
_GROUP_LINUX_ELSE_HOSTED = (
    "${{ github.repository == 'kirodotdev/KiroCrew' "
    "&& 'kirocrew-linux-4-core' || 'ubuntu-latest' }}"
)


@pytest.fixture(scope="module")
def jobs():
    return yaml.safe_load((_REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))[
        "jobs"
    ]


@pytest.fixture(scope="module")
def action():
    return yaml.safe_load(
        (_REPO_ROOT / ".github/actions/run-as-runner/action.yml").read_text(encoding="utf-8")
    )["runs"]["steps"]


@pytest.mark.parametrize("name", ["backend-test", "e2e-boot-matrix"])
def test_the_boundary_follows_setup_and_covers_every_test_and_coverage_step(jobs, name):
    steps = jobs[name]["steps"]
    provision = next(i for i, step in enumerate(steps) if step.get("uses") == _ACTION_REF)
    setups = [
        i
        for i, step in enumerate(steps)
        if str(step.get("uses", "")).startswith(("actions/setup-", "astral-sh/setup-"))
    ]
    assert setups and provision > max(setups)
    consumers = [
        (i, step)
        for i, step in enumerate(steps)
        if any(token in step.get("run", "") for token in ("pytest ", "coverage combine"))
    ]
    assert consumers
    for index, step in consumers:
        assert provision < index
        if name == "backend-test":
            assert step["shell"] == _CI_SHELL
        else:
            from test_ci_additional_fleet_routes import _evaluate

            # Only job defaults permit expressions; step shells are literal.
            assert "shell" not in step
            for os_name in ("ubuntu-latest", "windows-latest", "macos-15"):
                assert _evaluate(
                    jobs[name]["defaults"]["run"]["shell"], {"matrix.os": os_name}
                ) == (_CI_SHELL if os_name == "ubuntu-latest" else "bash")
    if name == "e2e-boot-matrix":
        for step in steps[:provision]:
            if "run" in step:
                assert step["shell"] == "bash"
    for job in jobs.values():
        for step in job.get("steps", []):
            assert "${{" not in step.get("shell", ""), "Step shells cannot use expressions"
    # The selector writes GITHUB_OUTPUT and must remain under the runner identity.
    for step in steps:
        if step.get("id") == "scope":
            assert step.get("shell", "bash") == "bash"


def test_fast_gate_static_ratchets_run_behind_the_boundary():
    # The Fast Gate copy of the source-only ratchets runs on the same CodeBuild
    # fleet as backend-test, and its poll tests start sanitized subprocesses
    # that need what the boundary provisions. Same order as backend-test: every
    # setup action, then the boundary, then pytest through ci-shell.
    steps = yaml.safe_load(
        (_REPO_ROOT / ".github/workflows/fast-gate.yml").read_text(encoding="utf-8")
    )["jobs"]["static-ratchets"]["steps"]
    provision = next(i for i, step in enumerate(steps) if step.get("uses") == _ACTION_REF)
    setups = [
        i
        for i, step in enumerate(steps)
        if str(step.get("uses", "")).startswith(("actions/setup-", "astral-sh/setup-"))
    ]
    assert setups and provision > max(setups)
    consumers = [i for i, step in enumerate(steps) if "pytest " in step.get("run", "")]
    assert consumers
    for index in consumers:
        assert provision < index
        assert steps[index]["shell"] == _CI_SHELL


#: Backend Lint's first step decides whether the diff needs the lint, and every
#: later step carries this guard (test_backend_lint_scope.py).
_LINT_SCOPE = "steps.scope.outputs.lint == 'true'"


def test_all_linux_shards_and_memory_heavy_jobs_use_large(jobs):
    # BENCH ONLY: backend-test's size output reads `large` off the bench branch.
    assert jobs["backend-test"]["runs-on"] == _CANONICAL_BENCH_LINUX_SHARD_EXPR
    assert jobs["bundle-size"]["runs-on"] == _LARGE
    # Backend Lint needs no job, so it takes the inline route `changes` runs on,
    # at large compute (test_backend_lint_scope.py holds it to `changes`' own
    # route, event by event).
    inline_large = jobs["changes"]["runs-on"].replace(
        "format('codebuild-kirocrew-gha-linux-{0}-{1}'",
        "format('codebuild-kirocrew-gha-linux-{0}-{1} instance-size:large'",
    )
    assert jobs["backend-lint"]["runs-on"] == inline_large != jobs["changes"]["runs-on"]
    backend = jobs["backend-test"]
    assert backend["strategy"] == {
        "max-parallel": "${{ startsWith(needs.changes.outputs.linux_runner_large, 'codebuild-') && 8 || 4 }}",
        "fail-fast": False,
        "matrix": {"python-version": ["3.12"], "group": list(range(1, 9))},
    }
    assert backend["env"]["SHARD_COUNT"] == 8
    # 65 on CodeBuild (admitted eight-shard runs finish in ~20 min; 5 of the 65
    # are for shard 1's measure step, which runs on the fleet only); 70 on any
    # non-fleet runner, where a run shards four-wide and a single shard needs
    # the longer budget to clear 120 seconds per test plus setup.
    assert backend["timeout-minutes"] == (
        "${{ startsWith(needs.changes.outputs.linux_runner_large, " "'codebuild-') && 65 || 70 }}"
    )
    lint = next(
        s
        for s in jobs["backend-lint"]["steps"]
        if s.get("name") == "Check formatting (black, baselined)"
    )
    assert "BLACK_NUM_WORKERS" not in lint.get("env", {})
    assert lint["run"] == (
        "python3 scripts/ci_black_diagnostics.py scripts/check_black_formatting.py"
    )
    # Its only condition is the job's own scope decision.
    assert lint["if"] == _LINT_SCOPE
    assert "continue-on-error" not in lint
    # flake8 and mypy share one step, where each is the command a script line
    # hands to its `timed` wrapper rather than the whole `run:`.
    for command in ("isort --check-only", "flake8 ", "mypy "):
        assert any(
            any(
                line.strip().removeprefix("timed ").startswith(command)
                for line in s.get("run", "").splitlines()
            )
            and not s.get("continue-on-error")
            for s in jobs["backend-lint"]["steps"]
        )
    assert any(
        "--max-old-space-size=6144" in s.get("run", "") for s in jobs["bundle-size"]["steps"]
    )


def test_privilege_transition_only_goes_down_and_temp_stays_root_owned(action):
    # Preserved from the source boundary tests: executable statements, not prose.
    code = "\n".join(
        line for line in action[0]["run"].splitlines() if not line.lstrip().startswith("#")
    )
    assert "/etc/sudoers" not in code and "NOPASSWD" not in code
    assert all(
        "777" not in line or line.strip() == 'chmod 1777 "$RUNNER_TEMP"'
        for line in code.splitlines()
        if "chmod " in line
    )
    assert [line.strip() for line in code.splitlines() if "chown " in line] == [
        'chown -R runner:runner "$GITHUB_WORKSPACE"'
    ]
    assert 'chmod 1777 "$RUNNER_TEMP"' in code
    assert 'if [ "$(id -u)" != "0" ]' in code
    assert 'exec bash --noprofile --norc -eo pipefail "$1"' in code
    assert "exec runuser -m -u runner -- env --default-signal=INT" in code
    assert "HOME=/home/runner USER=runner LOGNAME=runner KIROCREW_LOCK_TEST_ROOT=/dev/shm" in code
    assert 'test "$(stat -f -c %T /dev/shm)" = tmpfs' in code
    assert "ldconfig" in code and "--no-install-recommends lsof" in code
    assert code.count("sha256sum -c -") == code.count("curl ") == 1
    assert "curl -fsSL --retry 5 --retry-delay 5 --retry-all-errors" in code
    assert action[0]["env"]["JQ_VERSION"] == "1.7.1"
    assert (
        action[0]["env"]["JQ_SHA256"]
        == "5942c9b0934e510ee61eb3e30273f1b3fe2590df93933a93d7c58b81d19c8ff5"
    )
    boundary = action[1]
    assert boundary["shell"] == _CI_SHELL
    assert boundary["if"] == "runner.environment == 'self-hosted'"
    for expected in (
        'test "$(id -u)" -ne 0',
        'test "$(stat -c %U "$RUNNER_TEMP")" = root',
        'test -k "$RUNNER_TEMP"',
        'test ! -w "$(dirname "$GITHUB_ENV")"',
        'test ! -w "$file"',
        "env -u LD_LIBRARY_PATH python",
    ):
        assert expected in boundary["run"]
    for name in ("GITHUB_ENV", "GITHUB_OUTPUT", "GITHUB_PATH", "GITHUB_STEP_SUMMARY"):
        assert f'"${name}"' in boundary["run"]


def test_action_shell_parses_without_running_host_mutations(action, tmp_path):
    shell = _find_posix_test_shell()
    assert shell
    for step in action:
        result = subprocess.run(
            [shell, "-n"],
            input=step["run"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "workflow,name",
    [
        ("ci.yml", "backend-test-sandbox"),
        ("ci.yml", "e2e-private-namespace"),
        ("release.yml", "release-candidate-tests"),
        ("gui-user-test.yml", "gui-user-test"),
        ("ci.yml", "pod-boot-windows"),
    ],
)
def test_unproved_namespace_gui_and_task_scheduler_jobs_stay_hosted(workflow, name):
    job = yaml.safe_load((_REPO_ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8"))[
        "jobs"
    ][name]
    # Rendered, never indexed: a `runs-on` that names a group is a mapping, and
    # `in` on a mapping tests its KEYS -- so an unrendered check passes for every
    # possible group name and stops being a check at all.
    runs_on = str(job["runs-on"])
    assert "codebuild" not in runs_on
    assert "linux_runner" not in runs_on and "windows_runner" not in runs_on


def test_namespace_sandbox_lane_takes_the_larger_runner_group(jobs):
    """The sandbox lane pins WHICH hosted VM it asks for, not just that it is hosted.

    The group serves one Linux image and follows `latest`, so this lane names no
    version. The two verification steps are what make that safe: a kernel that
    stops granting the namespaces fails the job by name, rather than letting
    every `userns_available()`-guarded test skip and the gate go green.
    """
    job = jobs["backend-test-sandbox"]
    assert job["runs-on"] == _GROUP_LINUX_ELSE_HOSTED
    runs = [step.get("run", "") for step in job["steps"]]
    assert "unshare --mount --map-root-user true" in runs
    assert any("userns_available()" in run for run in runs)


def test_private_namespace_lane_is_the_only_e2e_step_left_hosted(jobs):
    """`e2e` runs on the fleet; the hosted lane owns namespace-only setup.

    `e2e-private-namespace` owns the AppArmor sysctl and private-workflow test.
    """
    hosted = jobs["e2e-private-namespace"]
    # An ordinary hosted VM either way: the organization's larger-runner group
    # in this repository, the standard image in a fork, which cannot reach an
    # organization group. The fork branch is pinned too, since dropping it
    # would leave fork runs queued for a label no runner there carries.
    assert hosted["runs-on"] == _GROUP_LINUX_ELSE_HOSTED
    assert "changes" not in hosted["needs"]
    runs = [step.get("run", "") for step in hosted["steps"]]
    assert "sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0" in runs
    assert "unshare --mount --map-root-user true" in runs
    private = next(
        step for step in hosted["steps"] if "test_private_workflow_memory.py" in step.get("run", "")
    )
    assert private["run"].splitlines() == [
        'echo "::remove-matcher owner=python::"',
        "python -m pytest -q -n0 --no-cov --timeout=600 test/e2e/test_private_workflow_memory.py",
    ]
    assert private["env"] == {
        "KIROCREW_E2E": "1",
        "KIROCREW_E2E_REQUIRE": "1",
        "KIROCREW_STRICT_ON_LOOP_PERSIST": "1",
    }
    assert "if" not in private and "continue-on-error" not in private
    e2e_text = "\n".join(str(step) for step in jobs["e2e"]["steps"])
    assert "test_private_workflow_memory" not in e2e_text
    assert "apparmor_restrict_unprivileged_userns" not in e2e_text
    assert "unshare" not in e2e_text


def test_e2e_runs_on_the_fleet_behind_the_boundary(jobs):
    """Setup writes file commands as the runner identity; tests run through ci-shell."""
    job = jobs["e2e"]
    assert job["runs-on"] == _LARGE
    assert "changes" in job["needs"]
    assert job["defaults"]["run"]["shell"] == _CI_SHELL
    assert "env" not in job  # job-level env cannot read runner.temp
    steps = job["steps"]
    version = next(step for step in steps if step.get("id") == "playwright-version")
    assert 'echo "PLAYWRIGHT_BROWSERS_PATH=$RUNNER_TEMP/ms-playwright" >> "$GITHUB_ENV"' in (
        version["run"]
    )
    provision = next(i for i, step in enumerate(steps) if step.get("uses") == _ACTION_REF)
    setups = [
        i
        for i, step in enumerate(steps)
        if str(step.get("uses", "")).startswith(
            ("actions/setup-", "astral-sh/setup-", "actions/cache@")
        )
    ]
    assert setups and provision > max(setups)
    for step in steps[:provision]:
        if "run" in step:
            assert step["shell"] == "bash", step.get("name")
    file_commands = [
        i
        for i, step in enumerate(steps)
        if "$GITHUB_OUTPUT" in step.get("run", "") or "$GITHUB_ENV" in step.get("run", "")
    ]
    assert file_commands and max(file_commands) < provision
    consumers = [
        (i, step)
        for i, step in enumerate(steps)
        if "pytest" in step.get("run", "") or "ci_e2e_parallel" in step.get("run", "")
    ]
    assert consumers
    for index, step in consumers:
        assert provision < index
        assert "shell" not in step


def test_real_adapter_contract_runs_on_the_fleet_behind_the_boundary(jobs):
    job = jobs["real-adapter-contract"]
    assert job["runs-on"] == _CANONICAL_CONSUMER_EXPR
    steps = job["steps"]
    provision = next(i for i, step in enumerate(steps) if step.get("uses") == _ACTION_REF)
    setups = [
        i
        for i, step in enumerate(steps)
        if str(step.get("uses", "")).startswith(("actions/setup-", "astral-sh/setup-"))
    ]
    assert setups and provision > max(setups)
    tests = next(i for i, step in enumerate(steps) if "pytest " in step.get("run", ""))
    assert provision < tests
    assert steps[tests]["shell"] == _CI_SHELL


@pytest.mark.parametrize(
    "line",
    [
        'chmod 777 "$GITHUB_WORKSPACE"',
        'chmod -R 777 "$GITHUB_WORKSPACE"',
        'chmod 2777 "$GITHUB_WORKSPACE"',
        'chmod 1777 "$GITHUB_WORKSPACE"',
        'chmod 1777 "$RUNNER_TEMP" "$GITHUB_WORKSPACE"',
    ],
)
def test_boundary_ratchet_rejects_world_writable_chmod(action, line):
    changed = [dict(step) for step in action]
    changed[0]["run"] += "\n" + line
    with pytest.raises(AssertionError):
        test_privilege_transition_only_goes_down_and_temp_stays_root_owned(changed)


def test_docs_contract_tests_hands_over_the_workspace_last(jobs):
    # run-as-runner chowns the checkout to the unprivileged user, so a later
    # root-shell step that runs git there (resolve-i18n-base.sh in the
    # frontend step) dies on "detected dubious ownership". Every step after
    # the hand-over runs through ci-shell.
    steps = jobs["docs-contract-tests"]["steps"]
    provision = next(i for i, step in enumerate(steps) if step.get("uses") == _ACTION_REF)
    after = [step for step in steps[provision + 1 :] if "run" in step]
    assert after
    for step in after:
        assert step.get("shell") == _CI_SHELL, step.get("name")


def test_after_the_hand_over_only_named_inline_steps_skip_ci_shell(jobs):
    # Once a ci-shell step has run, any file in the checkout may be the tests'
    # user's, so every later `run` step goes through ci-shell too: a step of the
    # runner identity, which holds the job's file commands, would run that file.
    # These run no file at all; a later local action would.
    inline = {("backend-test", "Report peak memory")}
    visited = []
    for name, job in jobs.items():
        steps = job.get("steps") or []
        default = ((job.get("defaults") or {}).get("run") or {}).get("shell", "")
        users = [_CI_SHELL in str(step.get("shell") or default) for step in steps]
        handed = [i for i, step in enumerate(steps) if "run" in step and users[i]]
        if not handed or not any(step.get("uses") == _ACTION_REF for step in steps):
            continue
        visited.append(name)
        for i in range(handed[0] + 1, len(steps)):
            step = steps[i]
            assert not str(step.get("uses", "")).startswith("./"), (name, step.get("uses"))
            if "run" in step and not users[i]:
                assert (name, step.get("name")) in inline, (name, step.get("name"))
    assert {"backend-test", "real-adapter-contract", "e2e"} <= set(visited)
