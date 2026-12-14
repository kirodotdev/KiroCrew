"""Unit tests for .github/scripts/commit_subject_check.py and its PR Hygiene step."""

from __future__ import annotations

import importlib.util
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "commit_subject_check.py"
WORKFLOW = ROOT / ".github" / "workflows" / "pr-hygiene.yml"
AGENTS = ROOT / "AGENTS.md"


def _load():
    spec = importlib.util.spec_from_file_location("commit_subject_check", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mod = _load()


def test_the_rule_the_script_checks_is_the_one_agents_md_states() -> None:
    assert "<type>: <summary — max 72 chars, imperative, lowercase, no period>" in AGENTS.read_text(
        encoding="utf-8"
    )
    assert mod.MAX_SUMMARY == 72


@pytest.mark.parametrize(
    "subject",
    [
        "fix: keep the lease on retry",
        "feat(cron)!: add a script context",
        "docs: name `ScriptContext` in the cron spec",
        "test: " + "x" * 72,
    ],
)
def test_a_subject_in_the_agents_md_shape_passes(subject: str) -> None:
    assert mod.problems(subject) == []


@pytest.mark.parametrize(
    ("subject", "needle"),
    [
        ("Fix the lease", "does not start with"),
        ("feature: add a thing", "does not start with"),
        ("fix:no space", "does not start with"),
        ("test: " + "x" * 73, "73 chars, max 72"),
        ("fix: Keep the lease", "capital letter"),
        ("fix: keep the lease.", "ends with a period"),
    ],
)
def test_each_broken_part_is_named(subject: str, needle: str) -> None:
    found = mod.problems(subject)
    assert any(needle in p for p in found), found


def test_check_reads_the_title_and_every_log_line() -> None:
    log = "a" * 40 + " fix: keep the lease\n" + "b" * 40 + " fix: Keep the lease.\n\n"
    messages = mod.check(log, "fix: the title.")
    assert len(messages) == 3
    assert messages[0] == "PR title fix: the title.: summary ends with a period"
    assert all(m.startswith("bbbbbbbbbb fix: Keep the lease.:") for m in messages[1:])


def test_a_title_type_is_left_to_the_pr_title_step() -> None:
    assert mod.check("", "") == []
    assert mod.check("", "Fix the title") == []
    assert mod.check("", "fix: Keep it") != []


def test_the_script_and_the_pr_title_step_accept_the_same_types() -> None:
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["pr-hygiene"]["steps"]
    run = next(s for s in steps if s.get("name") == "Validate PR title (conventional commits)")[
        "run"
    ]
    pattern = re.search(r"PATTERN='\^\(([a-z|]+)\)", run)
    assert pattern, run
    assert tuple(pattern.group(1).split("|")) == mod.TYPES


def _git(repo: Path, *args: str) -> str:
    cmd = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    cmd += ["-c", "commit.gpgsign=false", *args]
    return subprocess.run(
        cmd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.strip()


def _commit(repo: Path, subject: str) -> str:
    _git(repo, "commit", "--allow-empty", "-q", "-m", subject)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    """Run the script's main() on the log of base..head, as the workflow step does."""

    def _run(repo: Path, base: str, head: str, title: str) -> tuple[int, str]:
        log_file = tmp_path / "log.txt"
        log = _git(repo, "log", "--no-merges", "--format=%H %s", f"{base}..{head}")
        log_file.write_text(log, encoding="utf-8")
        monkeypatch.setenv("PR_TITLE", title)
        code = mod.main(["commit_subject_check.py", str(log_file)])
        return code, capsys.readouterr().out

    return _run


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q")
    _commit(path, "Old main subject that breaks every part.")
    return path


def test_main_history_that_breaks_the_rule_never_fails_a_pr(repo: Path, run) -> None:
    base = _git(repo, "rev-parse", "HEAD")
    head = _commit(repo, "fix: keep the lease")
    code, out = run(repo, base, head, "fix: keep the lease")
    assert code == 0, out


def test_a_new_commit_that_breaks_the_rule_fails_with_an_annotation(repo: Path, run) -> None:
    base = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "fix: keep the lease")
    head = _commit(repo, "wip")
    code, out = run(repo, base, head, "fix: keep the lease")
    assert code == 1
    assert out.startswith("::error::")
    assert "wip: does not start with" in out


def test_a_title_that_breaks_the_rule_fails(repo: Path, run) -> None:
    base = _git(repo, "rev-parse", "HEAD")
    head = _commit(repo, "fix: keep the lease")
    code, out = run(repo, base, head, "fix: Keep the lease.")
    assert code == 1
    assert "PR title fix: Keep the lease.: summary ends with a period" in out


def test_the_pr_hygiene_step_reads_the_base_copy_over_the_new_commits() -> None:
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["pr-hygiene"]["steps"]
    step = next(s for s in steps if s.get("name") == "Check commit subjects against AGENTS.md")
    assert step["if"] == "github.event.pull_request.user.login != 'dependabot[bot]'"
    assert step["env"]["MERGE_BASE"] == "${{ steps.diffbase.outputs.sha }}"
    assert step["env"]["PR_TITLE"] == "${{ github.event.pull_request.title }}"
    run = step["run"]
    assert 'git show "$BASE_TIP:.github/scripts/commit_subject_check.py"' in run
    assert "git log --no-merges --format='%H %s' \"$MERGE_BASE..$HEAD_SHA\"" in run
    names = [s.get("name") for s in steps]
    assert names.index("Resolve diff base (merge-base)") < names.index(
        "Check commit subjects against AGENTS.md"
    )
