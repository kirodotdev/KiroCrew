"""Workflow steps that decide from git's list of changed files read every name.

``git diff --name-only`` C-quotes a name that holds a control character, a double
quote, a backslash or a non-ASCII byte (``"website/caf\\303\\251.tsx"``), and a
patch's ``+++``/``---`` lines quote it the same way. A step that matches the
list against a folder prefix then misses the file. Each case runs one step's own
script, extracted from its workflow, on a repository whose only change is such a
name, and asserts the step answers as it does for a plain name.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from ai_review_workflows_helpers import _bash, _github_outputs, _step_script, _workflow
from git_maintenance_helpers import git_global_config_text

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="a Windows file name cannot hold a double quote"
)

#: A name per way git quotes it.
QUOTED = ("caf\u00e9", 'say"hi"', "tab\there")


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text(git_global_config_text(), encoding="utf-8")
    env.update(GIT_CONFIG_GLOBAL=str(gitconfig), GIT_CONFIG_NOSYSTEM="1", **extra)
    return env


def _git(repo: Path, env: dict[str, str], *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.strip()


def _repo(tmp_path: Path, env: dict[str, str], changed: str) -> tuple[Path, str]:
    """``(repo, base)``: HEAD adds one file, *changed*, on top of *base*."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, env, "init", "-q", "-b", "main")
    _git(repo, env, "commit", "-q", "--allow-empty", "-m", "base")
    base = _git(repo, env, "rev-parse", "HEAD")
    (repo / changed).parent.mkdir(parents=True, exist_ok=True)
    (repo / changed).write_text("x = 1\n", encoding="utf-8")
    _git(repo, env, "add", "-A")
    _git(repo, env, "commit", "-q", "-m", "head")
    return repo, base


def _run_step(workflow: str, step: str, repo: Path, env: dict[str, str]) -> dict[str, str]:
    bash = _bash()
    if bash is None:
        pytest.skip("the step runs only under Bash")
    output = repo.parent / "github_output"
    output.touch()
    done = subprocess.run(
        [bash, "-c", _step_script(_workflow(workflow), step)],
        cwd=repo,
        env={**env, "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return _github_outputs(output)


@pytest.mark.parametrize("stem", QUOTED)
def test_the_ux_lane_sees_a_quoted_website_file(tmp_path: Path, stem: str) -> None:
    env = _env(tmp_path)
    repo, base = _repo(tmp_path, env, f"website/src/{stem}.tsx")
    outputs = _run_step(
        "ux-review.yml", "Detect UI-relevant changes", repo, {**env, "MERGE_BASE": base}
    )
    assert outputs.get("ui") == "true"


@pytest.mark.parametrize("stem", QUOTED)
def test_the_fork_ux_lane_sees_a_quoted_website_file(tmp_path: Path, stem: str) -> None:
    env = _env(tmp_path)
    repo, base = _repo(tmp_path, env, f"website/src/{stem}.tsx")
    patch = tmp_path / "authentic.patch"
    patch.write_text(_git(repo, env, "diff", base, "HEAD") + "\n", encoding="utf-8")
    outputs = _run_step(
        "fork-ux-review.yml", "Detect UI-relevant changes", repo, {**env, "PATCH": str(patch)}
    )
    assert outputs.get("ui") == "true"


@pytest.mark.parametrize("stem", QUOTED)
@pytest.mark.parametrize(
    "lane", ["first-principles-review.yml", "fork-first-principles-review.yml"]
)
def test_the_first_principles_lanes_see_a_quoted_source_file(
    tmp_path: Path, lane: str, stem: str
) -> None:
    env = _env(tmp_path)
    repo, base = _repo(tmp_path, env, f"src/kiro_crew/{stem}.py")
    head = _git(repo, env, "rev-parse", "HEAD")
    outputs = _run_step(
        lane, "Detect reviewable surface", repo, {**env, "MERGE_BASE": base, "HEAD_SHA": head}
    )
    assert outputs.get("surface") == "true"


@pytest.mark.parametrize("stem", QUOTED)
def test_the_member_benchmark_selects_a_quoted_memory_file(tmp_path: Path, stem: str) -> None:
    env = _env(tmp_path)
    repo, _base = _repo(tmp_path, env, f"src/kiro_crew/memory_{stem}.py")
    outputs = _run_step("ci.yml", "Select optional member recall evidence", repo, env)
    assert outputs.get("selected") == "true"
