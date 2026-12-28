"""Contract tests for scripts/ci_test_map_drift.py and its step in test-map.yml.

* COUNT -- between two maps, only links between an untouched `src/` file and an
  untouched test file count, each kept, gained or lost; a gained or lost link is
  explained when a touched file imports the source file and the test ran it.
* NEVER A GATE -- the nightly step compares with the last published bundle
  after the upload, and nothing it does can fail the run a reader trusts.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from scripts import ci_test_map_drift as drift

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "test-map.yml"


def _git(repo: Path, *argv: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        + ["-c", "commit.gpgsign=false", *argv],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.strip()


def _commit(repo: Path, files: dict[str, str]) -> str:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "x")
    return _git(repo, "rev-parse", "HEAD")


def _map(commit: str, files: dict[str, list[str]]) -> dict[str, Any]:
    tests = sorted({test for ran in files.values() for test in ran})
    return {
        "schema": 1,
        "commit": commit,
        "tests": {test: 1 for test in tests},
        "files": {path: [tests.index(test) for test in ran] for path, ran in files.items()},
    }


def _two_nights(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A repo whose second commit edits `c.py` (it imports `b.py`) and `test_w.py`, and the
    map of each commit."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    untouched = {f"src/kiro_crew/{name}.py": "" for name in "abde"}
    tests = {f"test/test_{name}.py": "" for name in "xyz"}
    first = _commit(
        repo,
        {
            **untouched,
            **tests,
            "src/kiro_crew/c.py": "from kiro_crew import b\n",
            "test/test_w.py": "",
        },
    )
    second = _commit(
        repo, {"src/kiro_crew/c.py": "from kiro_crew import b\nb.f()\n", "test/test_w.py": "#\n"}
    )
    a, b, c, d, e = (f"src/kiro_crew/{name}.py" for name in "abcde")
    w, x, y, z = (f"test/test_{name}.py" for name in "wxyz")
    old = _map(first, {a: [x, y], b: [x, w], c: [y], e: [z]})
    # a: x kept, z gained and y lost with nothing in the diff to explain either. b: x
    # kept, y gained through c, which imports b and which y ran; w is touched, so its
    # loss is not counted. c is touched; d is in this map alone; e is unchanged.
    new = _map(second, {a: [x, z], b: [x, y], c: [y], d: [x], e: [z]})
    paths = []
    for name, doc in (("old.json", old), ("new.json", new)):
        (tmp_path / name).write_text(json.dumps(doc), encoding="utf-8")
        paths.append(tmp_path / name)
    return repo, paths[0], paths[1]


def _row(first: str, second: str) -> str:
    return (
        f"| `{first[:12]}`..`{second[:12]}` | 3 (+1 in one map) | 3 | 2 | 1 | 50.00% "
        "| 2 (67%) | 1 / 0 | 33.33% |"
    )


def test_counts_links_between_untouched_files_and_what_the_diff_explains(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, old, new = _two_nights(tmp_path)
    commits = [json.loads(p.read_text(encoding="utf-8"))["commit"] for p in (old, new)]
    assert drift.main(["--root", str(repo), str(old), str(new)]) == 0
    printed = capsys.readouterr().out.splitlines()
    assert printed[-3] == drift.HEADER.splitlines()[0]
    assert printed[-1] == _row(*commits)


def test_last_compares_with_the_published_bundle_or_says_why_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, old, new = _two_nights(tmp_path)
    commits = [json.loads(p.read_text(encoding="utf-8"))["commit"] for p in (old, new)]

    def published(get: object, repo: str, token: str, path: Path, at: object) -> None:
        path.write_bytes(old.read_bytes())

    monkeypatch.setattr(drift.step, "fetch_bundle", published)
    assert drift.main(["--root", str(repo), "--last", str(new)]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == _row(*commits)

    def refused(*args: object) -> None:
        raise drift.step.NoBundle("HTTP 403 from the API")

    monkeypatch.setattr(drift.step, "fetch_bundle", refused)
    assert drift.main(["--root", str(repo), "--last", str(new)]) == 0
    assert capsys.readouterr().out == (
        "Test map drift: no published map to compare with (HTTP 403 from the API).\n"
    )


def test_the_nightly_step_follows_the_upload_and_cannot_fail_the_run() -> None:
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["map"]
    steps = job["steps"]
    upload = next(
        i for i, s in enumerate(steps) if "actions/upload-artifact@" in str(s.get("uses", ""))
    )
    (at,) = [i for i, s in enumerate(steps) if "scripts/ci_test_map_drift.py" in s.get("run", "")]
    assert at > upload
    # A failed or hung comparison must leave the run green: a reader trusts the
    # bundle only from a successful run.
    assert steps[at]["continue-on-error"] is True
    assert steps[at]["timeout-minutes"] < job["timeout-minutes"]
    assert "--last" in steps[at]["run"] and "GITHUB_STEP_SUMMARY" in steps[at]["run"]
