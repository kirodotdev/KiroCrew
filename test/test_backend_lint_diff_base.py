"""The lint job's bounded fetch judges the same change as a full clone would.

`backend-lint` checks out two commits, then `Give the baselined gates their diff base
(bounded)` fetches enough of the base branch for `scripts/ratchet_scope.py` to see
that HEAD^1 is a base commit. The cases build pull-request, push, and merge-queue
checkouts, run the step's real `run:` body from ci.yml, and compare the resolver's
answer with a full clone's. They also pin which fetches ran: full history took over ten
of the job's 25 minutes, so only a base the bounded fetches miss may cost it.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from test_code_review_history_fetch import _Origin

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parents[1]
STEP = "Give the baselined gates their diff base (bounded)"
#: The first base commit's date; each later one is a minute on.
EPOCH = 1_700_000_000

_SPEC = importlib.util.spec_from_file_location(
    "ratchet_scope", ROOT / "scripts" / "ratchet_scope.py"
)
assert _SPEC and _SPEC.loader
scope = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(scope)

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None or shutil.which("git") is None,
    reason="runs the workflow's bash step against real git; Linux/macOS runners cover it",
)

DEPTH, SINCE, FULL = "--depth=50", "--shallow-since", "--unshallow"
#: Case -> (base branch, event, the fetches the step needs, in order).
CASES = {
    "inside-the-window": ("main", "pull_request", [DEPTH]),
    "past-the-window": ("main", "pull_request", [DEPTH, SINCE]),
    "main-merged-into-the-pr": ("main", "pull_request", [DEPTH, SINCE]),
    "rebased-head": ("main", "pull_request", [DEPTH, SINCE]),
    "release-branch": ("release/1.0", "pull_request", [DEPTH, SINCE]),
    "base-dates-out-of-order": ("skewed", "pull_request", [DEPTH, SINCE, FULL]),
    "second-in-the-merge-queue": ("main", "merge_group", [DEPTH, SINCE, FULL]),
    "base-branch-rewritten": ("rewritten", "pull_request", [DEPTH, SINCE, FULL]),
}
#: Every event of the workflow, with HEAD^1 as the nth commit from main's tip: a push's
#: first run (2), then a late run or a rerun on both sides of the 50-commit window.
NTH = (2, 49, 50, 51, 52)
CASES |= {
    f"{event}-{nth}": ("main", event, [DEPTH] if nth <= 50 else [DEPTH, SINCE])
    for event in ("pull_request", "push", "merge_group")
    for nth in NTH
}
#: The pushed commit is the 50th here: the first fetch ends at it and drops HEAD^1.
CASES["push-51"] = ("main", "push", [DEPTH, FULL])
#: HEAD^1 is not on the base branch, so even a full clone scopes wider than the PR.
OFF_BASE = {"second-in-the-merge-queue", "base-branch-rewritten"}


def _step() -> dict:
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    (step,) = [s for s in ci["jobs"]["backend-lint"]["steps"] if s.get("name") == STEP]
    return step


def _grow(o: _Origin, branch: str, dates: list[int], start: str = "") -> list[str]:
    """Add one commit per date (minutes after EPOCH) to *branch*, each with its own file."""
    stream = ""
    for n, minute in enumerate(dates):
        stream += f"commit refs/heads/{branch}\n"
        stream += f"committer t <t@example.invalid> {EPOCH + 60 * minute} +0000\ndata 1\nc\n"
        stream += f"from {start}\n" if start and n == 0 else ""
        stream += f"M 100644 inline src/{branch}_{n}.py\ndata 6\nx = 1\n\n"
    subprocess.run(
        ["git", "fast-import", "--quiet"],
        cwd=o.path,
        env=o.env,
        input=stream.encode(),
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return o.git("rev-list", "--reverse", "--first-parent", f"-n{len(dates)}", branch).split()


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> tuple[_Origin, dict[str, dict], Path]:
    o = _Origin(tmp_path_factory.mktemp("lint-diff-base"))
    main = _grow(o, "main", list(range(180)))
    release = _grow(o, "release/1.0", list(range(21, 111)), main[20])
    skewed_dates = list(range(60, 140))
    skewed_dates[40] = 0
    _grow(o, "skewed", skewed_dates, main[59])
    dropped = _grow(o, "rewritten", list(range(31, 101)), main[30])
    o.git("branch", "-q", "-D", "rewritten")
    _grow(o, "rewritten", list(range(32, 132)), main[30])
    o.git("checkout", "-q", "--force", "--detach", main[0])

    def head(at: str, name: str) -> str:
        o.branch("pr", at)
        return o.commit({f"src/{name}.py": "y = 1\n"})

    old = head(main[10], "own")
    head(main[10], "before")
    o.git("merge", "-q", "--no-ff", "-m", "Merge main", main[40])
    merged_main = o.commit({"src/after.py": "y = 1\n"})
    queued = o.pull(90, main[-1], head(main[100], "queued_first"))
    made = {
        "inside-the-window": (main[159], old, {"own"}),
        "past-the-window": (main[59], old, {"own"}),
        "main-merged-into-the-pr": (main[59], merged_main, {"before", "after"}),
        "rebased-head": (main[59], head(main[50], "rebased"), {"rebased"}),
        "release-branch": (release[9], head(main[15], "backport"), {"backport"}),
        "base-dates-out-of-order": (main[59], old, {"own"}),
        "second-in-the-merge-queue": (queued, old, {"own"}),
        "base-branch-rewritten": (dropped[-1], head(dropped[59], "own"), {"own"}),
        **{f"pull_request-{nth}": (main[-nth], old, {"own"}) for nth in NTH},
    }
    cases = {}
    for pr, (name, (parent, pr_head, own)) in enumerate(made.items(), start=1):
        merge = o.pull(pr, parent, pr_head)
        cases[name] = {"base": parent, "own": {f"src/{n}.py" for n in own}, "merge": merge}
    for nth in NTH:
        # A pushed commit is on main already, so the gates compare it with itself.
        pushed, squashed = main[1 - nth], head(main[-nth], "squashed")
        o.git("branch", f"queue-{nth}", squashed)
        cases[f"push-{nth}"] = {"base": pushed, "own": set(), "merge": pushed}
        cases[f"merge_group-{nth}"] = {
            "base": main[-nth],
            "own": {"src/squashed.py"},
            "merge": squashed,
        }
    assert cases.keys() == CASES.keys()
    full = o.tmp / "full"
    o.git("clone", "-q", "--no-local", str(o.path), str(full), cwd=o.tmp)
    o.git("fetch", "-q", "origin", "+refs/pull/*:refs/pull/*", cwd=full)
    return o, cases, full


def _run_step(
    o: _Origin, name: str, merge: str, failing: str = ""
) -> tuple[Path, subprocess.CompletedProcess, list[str]]:
    """Run the step on the job's two-commit checkout; also return the fetches it made.

    A `git` first on PATH logs each fetch and fails the one that passes *failing*.
    """
    o.clones += 1
    work, shim = o.tmp / f"work-{o.clones}", o.tmp / f"shim-{o.clones}"
    o.git("init", "-q", str(work), cwd=o.tmp)
    o.git("remote", "add", "origin", o.path.as_uri(), cwd=work)
    o.git("fetch", "-q", "--no-tags", "--depth=2", "origin", merge, cwd=work)
    o.git("checkout", "-q", "--force", "--detach", merge, cwd=work)
    shim.mkdir()
    (shim / "git").write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1" = fetch ]; then\n'
        '  printf "%s\\n" "$*" >> "$FETCHES"\n'
        '  case "$*" in *"${FAILING:-none}"*) echo "fatal: planted" >&2; exit 128 ;; esac\n'
        "fi\n"
        'exec "$REAL_GIT" "$@"\n',
        encoding="utf-8",
    )
    (shim / "git").chmod(0o755)
    env = {
        **o.env,
        "PATH": os.pathsep.join((str(shim), o.env["PATH"])),
        "BASE_BRANCH": CASES[name][0],
        "FETCHES": str(shim / "fetches"),
        "FAILING": failing,
        "REAL_GIT": str(shutil.which("git")),
    }
    res = subprocess.run(
        ["bash", "-e", "-c", _step()["run"]],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return work, res, (shim / "fetches").read_text(encoding="utf-8").splitlines()


def _judged(
    monkeypatch: pytest.MonkeyPatch, repo: Path, base_branch: str, event: str
) -> tuple[set[str] | None, str, str]:
    """What the gates judge in *repo*: the files, how they were found, the base commit."""
    monkeypatch.setattr(scope, "ROOT", repo)
    for name in ("GITHUB_BASE_REF", "GITHUB_EVENT_NAME", "GITHUB_REF_NAME", scope.WHOLE_TREE_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    if event == "pull_request":
        monkeypatch.setenv("GITHUB_BASE_REF", base_branch)
    elif event == "push":
        monkeypatch.setenv("GITHUB_REF_NAME", base_branch)
    paths, label = scope.changed_paths()
    base = scope._git_strict("rev-parse", str(scope.base_ref(label, cwd=repo)))
    return paths, label, base.strip()


def _assert_judged_as_in_a_full_clone(world, monkeypatch, name: str, work: Path) -> None:
    o, cases, full = world
    case, (base_branch, event, _) = cases[name], CASES[name]
    o.git("checkout", "-q", "--force", "--detach", case["merge"], cwd=full)
    paths, label, base = _judged(monkeypatch, work, base_branch, event)
    assert (paths, label, base) == _judged(monkeypatch, full, base_branch, event)
    assert paths is not None
    if name in OFF_BASE:
        assert paths > case["own"]
    else:
        assert (paths, base) == (case["own"], case["base"])


@pytest.mark.parametrize("name", CASES)
def test_the_gates_judge_what_a_full_clone_would(world, monkeypatch, name: str) -> None:
    o, cases, _ = world
    work, res, fetches = _run_step(o, name, cases[name]["merge"])
    assert res.returncode == 0, res.stdout + res.stderr
    base_branch, _, expected = CASES[name]
    assert len(fetches) == len(expected), fetches
    for fetch, option in zip(fetches, expected):
        assert option in fetch and fetch.endswith(f" origin {base_branch}"), fetches
    _assert_judged_as_in_a_full_clone(world, monkeypatch, name, work)


def test_the_fetch_by_date_brings_only_the_missing_commits(world) -> None:
    o, cases, _ = world
    work, res, _ = _run_step(o, "past-the-window", cases["past-the-window"]["merge"])
    assert res.returncode == 0, res.stdout + res.stderr
    # main is 180 commits long and HEAD^1 is its 60th: 120 newer ones, and HEAD^1.
    assert o.git("rev-list", "--count", "refs/remotes/origin/main", cwd=work).strip() == "121"


def test_a_failed_fetch_by_date_still_reaches_the_base(world, monkeypatch) -> None:
    o, cases, _ = world
    name = "past-the-window"
    work, res, fetches = _run_step(o, name, cases[name]["merge"], failing=SINCE)
    assert res.returncode == 0, res.stdout + res.stderr
    assert len(fetches) == 3 and FULL in fetches[-1], fetches
    _assert_judged_as_in_a_full_clone(world, monkeypatch, name, work)


@pytest.mark.parametrize("failing", [DEPTH, FULL])
def test_a_failed_first_or_last_fetch_fails_the_job(world, failing: str) -> None:
    o, cases, _ = world
    name = "second-in-the-merge-queue"
    _, res, fetches = _run_step(o, name, cases[name]["merge"], failing=failing)
    assert failing in fetches[-1], fetches
    assert res.returncode != 0, res.stdout + res.stderr
