"""Tests for `scripts/local_gate_record.py`: what CI's record says about the working tree.

Pinned:

* THE WORKING TREE -- uncommitted and untracked edits count, and the clone gets no branch,
  no ref and no other HEAD.
* ONE SOURCE -- the record comes from a finished recording of main alone; it is looked up
  again after hours and downloaded once.
* NO GUESS -- without a record that can answer there is a `NoAnswer` that says why.
"""

from __future__ import annotations

import errno
import importlib
import json
import os
import shutil
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest
from ci_test_deps_project import SHAPES, SIZES, Small, edit

from scripts import ci_test_selection_step as step
from scripts import local_gate_record as local

pytestmark = pytest.mark.skipif(
    sys.version_info < (3, 10) or sys.platform == "darwin",
    reason="the record needs Python 3.10, and says nothing about macOS",
)

NEW_TEST = "test/test_new.py"
SHAPES_TESTS, PACK_TESTS = "test/test_shapes.py", "test/test_pack.py"


class Clone(Small):
    """The small repository as a clone, and CI, which recorded the commit it is on."""

    def __init__(self, folder: Path) -> None:
        super().__init__(folder)
        self.root = self.project.root
        self.folder = self.root / ".git" / "test-selection"
        self.record_file = folder / "record.zip"
        self.runs = [self.run(7)]
        self.asked: list[str] = []
        self.broken = ""

    def run(self, number: int, **changed: Any) -> dict[str, Any]:
        side = {"full_name": local.REPOSITORY}
        return {
            "id": number,
            "path": f".github/workflows/{step.WORKFLOW}",
            "head_branch": step.BRANCH,
            "status": "completed",
            "conclusion": "success",
            "event": "schedule",
            "head_sha": self.base,
            "repository": side,
            "head_repository": side,
            **changed,
        }

    def gh(self, arguments: list[str]) -> str:
        self.asked.append(arguments[0])
        if self.broken:
            raise local.NoAnswer(self.broken)
        if arguments[0] == "api":
            return json.dumps({"workflow_runs": self.runs})
        to = Path(arguments[-1])
        shutil.copyfile(self.record_file, to / step.MEMBER)
        with zipfile.ZipFile(to / step.FACTS, "w") as facts:
            facts.writestr(f"guard-{arguments[2]}.json", "{}")
        return ""

    def refresh(self) -> list[str]:
        """What one look-up asks of GitHub."""
        self.asked.clear()
        local.refresh(self.root, self.folder, self.gh)
        return list(self.asked)

    def later(self, seconds: float) -> None:
        then = time.time() - seconds
        os.utime(self.folder / "looked", (then, then))

    def ask(self, files: dict[str, str | None], named: tuple[str, ...] = ()) -> local.Answer:
        """The answer once *files* are written, none of them committed."""
        for name, text in files.items():
            (self.root / name).write_text(text or "", encoding="utf-8", newline="\n")
        self.project.git("add", "-A")
        tree = self.project.git("write-tree")
        return local.ask(self.root, self.folder, self.base, tree, named=lambda: named, gh=self.gh)


@pytest.fixture
def clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Clone:
    monkeypatch.setattr(local, "SYSTEM", "linux")
    return Clone(tmp_path)


def test_edits_that_no_commit_has_select_the_tests_they_reach(clone: Clone) -> None:
    before = clone.project.git("for-each-ref"), clone.project.git("rev-parse", "HEAD")

    answer = clone.ask({**edit(SIZES, "size / 2", "size / 3"), NEW_TEST: "def test_a(): pass\n"})

    assert {SHAPES_TESTS, NEW_TEST} <= set(answer.files)
    assert "test/test_clock.py" not in answer.files
    left = answer.parts[SHAPES_TESTS]
    assert "test_half" not in left["skip"] and "test_area" in left["skip"]
    assert answer.shares[SHAPES_TESTS] == left["share"] < 1
    assert (clone.project.git("for-each-ref"), clone.project.git("rev-parse", "HEAD")) == before


def test_a_test_that_ci_skipped_runs_here_when_its_file_names_the_change(clone: Clone) -> None:
    change = edit(SIZES, "size / 2", "size / 3")
    assert PACK_TESTS not in clone.ask(change).files

    answer = clone.ask(change, named=(PACK_TESTS, "test/test_clock.py"))

    # The record knows all there is to know of the other tests of both files.
    assert PACK_TESTS in answer.files and "test/test_clock.py" not in answer.files
    assert answer.parts[PACK_TESTS] == {"share": 0.5, "skip": ["test_deep"]}
    assert SHAPES_TESTS in answer.parts


def test_windows_is_answered_for_itself(clone: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local, "SYSTEM", "windows")
    answer = clone.ask(edit(SIZES, "size / 2", "size / 3"))
    # It takes another way there.
    assert "test_edge" not in answer.parts[SHAPES_TESTS]["skip"]
    with pytest.raises(local.NoAnswer, match="CI runs every test on Windows for this diff"):
        clone.ask({"src/kiro_crew/clock.py": "def now():\n    return 1\n"})
    (clone.root / ".github/workflows/ci.yml").write_text("on: push\n", encoding="utf-8")
    with pytest.raises(local.NoAnswer, match="ci.yml does not say"):
        clone.ask(edit(SHAPES, "return AREA", "return 4"))


def test_what_windows_tests_in_full_is_read_from_the_workflow() -> None:
    full = local._windows_in_full(Path(__file__).resolve().parents[1]).fullmatch
    for path in (
        "conftest.py",
        "test/conftest.py",
        "test/conftest_tree_scan.py",
        "test/test_a_windows_b.py",
        "src/kiro_crew/platform_compat_kill.py",
        ".github/actions/setup-windows-tests/probe.py",
        "scripts/ci_fork_runner.py",
        "install.ps1",
    ):
        assert full(path), path
    for path in ("src/kiro_crew/gateway.py", "scripts/ci/one.py", "windows/readme.md"):
        assert not full(path), path


def test_the_newest_recording_is_looked_up_after_hours_and_downloaded_once(clone: Clone) -> None:
    assert clone.refresh() == ["api", "run"]
    assert clone.refresh() == []
    for ahead in (-0.5, -local.FRESH_SECONDS - 60):
        clone.later(ahead)
        assert clone.refresh() == ([] if ahead == -0.5 else ["api"])
    clone.later(local.FRESH_SECONDS + 1)
    assert clone.refresh() == ["api"]

    answers = clone.folder / "file-facts"
    (answers / "guard-of-this-clone.json").write_text("{}", encoding="utf-8")
    (answers / "being-written.part").write_text("{", encoding="utf-8")
    clone.runs += [clone.run(9), clone.run(8)]
    clone.later(local.FRESH_SECONDS + 1)
    assert clone.refresh() == ["api", "run"]
    # Not one set more with every day.
    assert {file.name for file in answers.iterdir()} == {"guard-9.json", "being-written.part"}


@pytest.mark.parametrize(
    "changed",
    [
        {"event": "pull_request"},
        {"head_branch": "feature"},
        {"conclusion": "failure"},
        {"path": ".github/workflows/ci.yml"},
        {"head_repository": {"full_name": "fork/KiroCrew"}},
    ],
)
def test_any_other_run_is_no_source(clone: Clone, changed: dict[str, Any]) -> None:
    clone.runs = [clone.run(7, **changed)]
    with pytest.raises(local.NoAnswer, match="CI has no finished record"):
        clone.refresh()
    assert clone.asked == ["api"]


def test_a_look_up_that_fails_keeps_the_record_and_waits(clone: Clone) -> None:
    clone.refresh()
    clone.later(local.FRESH_SECONDS + 1)
    clone.broken = "HTTP 403: rate limit"
    for asked in (["api"], []):
        clone.asked.clear()
        assert SHAPES_TESTS in clone.ask(edit(SIZES, "size / 2", "size / 3")).files
        assert clone.asked == asked

    clone.later(local.RETRY_SECONDS + 1)
    clone.broken = ""
    assert clone.refresh() == ["api"]


def test_a_recorded_commit_the_clone_lacks_is_fetched(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone.project.git("clone", "-q", "--no-local", str(clone.root), str(tmp_path / "other"))
    newer = clone.project.commit({"docs/guide.md": "more\n"})
    clone.runs = [clone.run(7, head_sha=newer)]
    monkeypatch.setattr(local, "SOURCE", str(clone.root))
    other = tmp_path / "other"
    assert local._git(other, "cat-file", "-e", newer) is None

    local.refresh(other, clone.folder, clone.gh)

    assert local._git(other, "cat-file", "-e", newer) is not None
    assert not (other / ".git" / "FETCH_HEAD").exists()


def _no_record(clone: Clone, _monkeypatch: pytest.MonkeyPatch) -> None:
    clone.broken = "gh auth login"


def _old_record(_clone: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    # The gate runs as a script, so its modules are not those of the package `scripts`.
    used = importlib.import_module("ci_test_selection_step")
    monkeypatch.setattr(used, "MAX_BUNDLE_AGE_DAYS", -1)


def _broken_record(clone: Clone, _monkeypatch: pytest.MonkeyPatch) -> None:
    clone.record_file.write_bytes(b"cut short")


def _other_runner(clone: Clone, _monkeypatch: pytest.MonkeyPatch) -> None:
    (clone.root / "setup.cfg").write_text("[tool:pytest]\n", encoding="utf-8")


def _old_python(_clone: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "version_info", (3, 9, 0))


def _on_a_mac(_clone: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")


@pytest.mark.parametrize(
    ("spoil", "reason"),
    [
        (_no_record, r"there is no record of the suite here \(gh auth login\)"),
        (_old_record, "too old"),
        (_broken_record, "cannot be read"),
        (_other_runner, "does not answer for this diff: .*setup.cfg"),
        (_old_python, "needs Python 3.10"),
        (_on_a_mac, "does not say what a test uses on macOS"),
    ],
)
def test_no_answer_says_why(
    clone: Clone, monkeypatch: pytest.MonkeyPatch, spoil: Any, reason: str
) -> None:
    spoil(clone, monkeypatch)
    with pytest.raises(local.NoAnswer, match=reason):
        clone.ask(edit(SIZES, "size / 2", "size / 3"))


def _option(argv: list[str], name: str) -> str:
    return next(word.partition("=")[2] for word in argv if word.startswith(f"{name}="))


def test_the_fork_runner_is_used_only_where_the_kernel_allows_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened = os.open(os.devnull, os.O_RDONLY)
    monkeypatch.setattr(os, "pidfd_open", lambda _pid: opened, raising=False)
    assert local.can_fork()
    with pytest.raises(OSError):
        os.fstat(opened)  # it was closed again

    def refuse(_pid: int) -> int:
        raise OSError(errno.ENOSYS, "a sandbox does not know the call")

    monkeypatch.setattr(os, "pidfd_open", refuse)
    assert not local.can_fork()
    monkeypatch.delattr(os, "pidfd_open")
    assert not local.can_fork()


@pytest.mark.parametrize("forks", [True, False])
def test_the_command_names_the_tests_in_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, forks: bool
) -> None:
    monkeypatch.setattr(local, "can_fork", lambda: forks)
    old = tmp_path / "old.targets"
    old.write_text("", encoding="utf-8")
    os.utime(old, (0, 0))
    parts = {"test/test_a.py": {"share": 0.5, "skip": ["test_b"]}, "test/test_z.py": {}}
    others = ["-n", "auto", "--dist", "loadgroup"]

    def command(*files: str) -> list[str]:
        return local.pytest_argv(files, parts, tmp_path, 6, others)

    argv = command("test/test_b.py", "test/test_a.py")
    assert argv == command("test/test_a.py", "test/test_b.py")
    assert argv != command("test/test_a.py")
    targets = Path(_option(argv, "--file-shard-targets")).read_text("utf-8")
    assert targets == "test/test_a.py\ntest/test_b.py\n"
    skips = json.loads(Path(_option(argv, "--file-shard-skips")).read_text("utf-8"))
    assert skips == {"test/test_a.py": parts["test/test_a.py"]}
    assert ("--fork-workers=6" in argv) == forks
    assert (others == argv[5:9]) != forks
    assert not old.exists()
    # Nothing half-written is left for another gate to read.
    assert {path.suffix for path in tmp_path.iterdir()} == {".targets", ".skips"}
