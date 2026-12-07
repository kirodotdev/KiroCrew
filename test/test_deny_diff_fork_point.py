"""The deny comparison's "before" side is the head's fork point, not `base.sha`.

Three lanes classify the deny composite at a base and at the head and charge every
difference to the pull request: `denial-differential.yml` and the adjudication legs
of both scope lanes. The pull request's `base.sha` can sit before or after the
commit the head forked from, and the head carries no base commit after its fork
point. Classifying at `base.sha` therefore charges the base commits in between to
the change: a rule the base tightened after a stale `base.sha` reads as this pull
request's regression. These cases run each lane's REAL step body against a local
clone, with `scripts/deny_diff.py` replaced by a recorder, and pin the ref the
comparison starts at and, for the denial differential, the commit its corpus is
read from.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import pytest
import yaml
from git_maintenance_helpers import git_maintenance_off_entries

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
CORPUS = "src/kiro_crew/builtin_skills/security-conductor/golden-paths.json"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None or shutil.which("git") is None,
    reason="runs the lanes' bash steps against real git; Linux/macOS runners cover it",
)

#: Stands in for `scripts/deny_diff.py`, run by bash: records its argv one per
#: line and a copy of the corpus it was handed, and answers with an empty report.
RECORDER = """\
set -eu
printf '%s\\n' "$@" > "$RECORD"
prev='' json=''
for a in "$@"; do
  if [ "$prev" = --corpus ]; then cp "$a" "$RECORD.corpus"; fi
  if [ "$a" = --json ]; then json=1; fi
  prev=$a
done
if [ -n "$json" ]; then echo '{}'; else echo 'no rows'; fi
"""


class Lane(NamedTuple):
    workflow: str
    job: str
    step: str
    #: Where the leg's workspace is checked out: "head", "base" (the base.sha it
    #: is handed) or "tip" (the default branch).
    checkout: str
    #: The corpus file the step reads from its workspace, if any.
    corpus_file: str | None


LANES = (
    Lane(
        "denial-differential.yml",
        "denial-differential",
        "Run the denial differential",
        "head",
        None,
    ),
    Lane(
        "security-scope-review.yml",
        "adjudicate",
        "Classify the candidates at both refs",
        "base",
        "normalized.json",
    ),
    Lane(
        "fork-security-scope-review.yml",
        "adjudicate",
        "Run the differential",
        "tip",
        "scope-corpus/normalized.json",
    ),
)


def _git(repo: Path, env: dict[str, str], *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.strip()


class Clone(NamedTuple):
    work: Path
    env: dict[str, str]
    stale: str
    fork_point: str
    tip: str
    head: str


@pytest.fixture
def clone(tmp_path: Path) -> Clone:
    """A clone of a base branch that moved on both sides of a head's fork point.

    `stale` -> `fork_point` (tightens a rule) -> `tip` on `main`; the head is one
    commit on `topic`, cut from `fork_point`. Each commit carries its own corpus.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_GLOBAL=str(tmp_path / "gitconfig"),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.invalid",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.invalid",
    )
    env.update(git_maintenance_off_entries(env))
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, env, "init", "-q", "-b", "main")
    _git(origin, env, "config", "commit.gpgsign", "false")

    def commit(files: dict[str, str]) -> str:
        for rel, text in files.items():
            p = origin / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
            _git(origin, env, "add", rel)
        _git(origin, env, "commit", "-q", "-m", "c")
        return _git(origin, env, "rev-parse", "HEAD")

    stale = commit(
        {
            "scripts/deny_diff.py": RECORDER,
            "scripts/scope_redact.py": ":\n",
            CORPUS: "corpus at stale\n",
            "src/kiro_crew/security/rule.py": "rule = 'loose'\n",
        }
    )
    fork_point = commit(
        {CORPUS: "corpus at fork point\n", "src/kiro_crew/security/rule.py": "rule = 'tight'\n"}
    )
    _git(origin, env, "switch", "-q", "-c", "topic")
    head = commit({"docs/change.md": "the pull request\n"})
    _git(origin, env, "switch", "-q", "main")
    tip = commit({CORPUS: "corpus at tip\n"})
    # The runner's checkout: every branch fetched as `refs/remotes/origin/*`.
    work = tmp_path / "work"
    _git(tmp_path, env, "clone", "-q", str(origin), str(work))
    # `python` runs its script with bash, ahead of any version-manager shim: the
    # planted scripts are bash, so no case starts an interpreter.
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "python").write_text('#!/bin/sh\nexec bash "$@"\n', encoding="utf-8")
    (shim / "python").chmod(0o755)
    env["PATH"] = f"{shim}{os.pathsep}{env['PATH']}"
    return Clone(work, env, stale, fork_point, tip, head)


def _run(lane: Lane, clone: Clone, base_sha: str, base_ref: str) -> dict[str, object]:
    doc = yaml.safe_load((WORKFLOWS / lane.workflow).read_text(encoding="utf-8"))
    (step,) = [s for s in doc["jobs"][lane.job]["steps"] if s.get("name") == lane.step]
    where = {"head": clone.head, "base": base_sha, "tip": clone.tip}[lane.checkout]
    _git(clone.work, clone.env, "checkout", "-q", "--detach", where)
    if lane.corpus_file:
        corpus = clone.work / lane.corpus_file
        corpus.parent.mkdir(parents=True, exist_ok=True)
        corpus.write_text('{"golden_paths": []}\n', encoding="utf-8")
    scratch = clone.work.parent
    record = scratch / "record"
    env = dict(clone.env)
    env.update(
        BASE_SHA=base_sha,
        BASE_REF=base_ref,
        HEAD_SHA=clone.head,
        LEG="ubuntu-latest",
        RECORD=str(record),
        GITHUB_OUTPUT=str(scratch / "github-output"),
        GITHUB_STEP_SUMMARY=str(scratch / "summary"),
        RUNNER_TEMP=str(scratch / "runner-temp"),
    )
    # Each step declares `shell: bash`, which GitHub runs as `bash -eo pipefail`.
    res = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", str(step["run"])],
        cwd=clone.work,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert res.returncode == 0, (lane.workflow, res.stdout, res.stderr)
    argv = record.read_text(encoding="utf-8").splitlines()
    return {
        "base": argv[argv.index("--base") + 1],
        "head": argv[argv.index("--head") + 1],
        "corpus": Path(f"{record}.corpus").read_text(encoding="utf-8"),
    }


@pytest.mark.parametrize("lane", LANES, ids=lambda lane: lane.workflow)
@pytest.mark.parametrize("base_sha", ("stale", "tip"))
def test_the_comparison_starts_at_the_heads_fork_point(
    clone: Clone, lane: Lane, base_sha: str
) -> None:
    """Whether `base.sha` predates the fork point or postdates it, `before` is the fork point.

    A stale `base.sha` lacks the rule the fork point tightened, so classifying at it
    would report that tightening as this change's; one past the fork point carries
    base commits the head does not.
    """
    seen = _run(lane, clone, getattr(clone, base_sha), "main")
    assert seen["base"] == clone.fork_point, (base_sha, seen)
    assert seen["head"] == clone.head
    if lane.corpus_file is None:
        assert seen["corpus"] == "corpus at tip\n", seen


@pytest.mark.parametrize("lane", LANES, ids=lambda lane: lane.workflow)
def test_without_the_base_branch_the_comparison_keeps_base_sha(clone: Clone, lane: Lane) -> None:
    seen = _run(lane, clone, clone.stale, "no-such-branch")
    assert seen["base"] == clone.stale, seen
    if lane.corpus_file is None:
        assert seen["corpus"] == "corpus at stale\n", seen


def test_the_fork_legs_read_the_base_branch_the_pulls_api_names() -> None:
    doc = yaml.safe_load((WORKFLOWS / "fork-security-scope-review.yml").read_text(encoding="utf-8"))
    assert doc["jobs"]["generate"]["outputs"].get("base_ref") == "${{ steps.pr.outputs.base_ref }}"
    (step,) = [
        s for s in doc["jobs"]["adjudicate"]["steps"] if s.get("name") == "Run the differential"
    ]
    assert step["env"].get("BASE_REF") == "${{ needs.generate.outputs.base_ref }}"
