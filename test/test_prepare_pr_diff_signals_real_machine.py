"""``diff_signals.py --check-body`` and the Real-machine verification rule (exit 27).

`kirocrew-prepare-pr` makes a filled ``## Real-machine verification`` section part
of review-ready, and the PR template carries it, but nothing checked what the
section said: a body whose section read "Not run" passed. ``--check-body`` now
refuses a section that is missing, empty, or neither of the two forms
``docs/system-specs/common/testing-conventions.md`` defines. The check runs only
when the base's PR template carries the heading.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from git_maintenance_helpers import git_maintenance_off_entries
from skill_script_helpers import load_skill_script

from kiro_crew.platform.update_governance import _GIT_LOCATION_VARS
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parent.parent
PREPARE_PR = ROOT / "src" / "kiro_crew" / "builtin_skills" / "kirocrew-dev" / "kirocrew-prepare-pr"
SCRIPT = PREPARE_PR / "scripts" / "diff_signals.py"
TEMPLATE = ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md"

ds = load_skill_script("prepare_pr_diff_signals_real_machine_under_test", SCRIPT)

# A complete section in the template's own form.
FILLED = (
    "## Real-machine verification\n\n"
    "Machine: own computer, macOS 26.7.3, arm64, 12 CPU / 36 GiB\n"
    "Before (main ab12cd34ef56): `python repro.py` -> AssertionError\n"
    "After (head 99887766aabb): `python repro.py` -> ok\n"
    "Cleanup: own computer, no gateway started\n"
)


# --- real_machine_problem: the pure judgement -------------------------------


def test_the_labels_match_the_pr_template() -> None:
    # The four labels the check requires are the ones the template's comment shows,
    # so the check and the template cannot drift apart.
    text = TEMPLATE.read_text(encoding="utf-8")
    assert ds.RMV_HEADING in text
    for label in ds.RMV_LABELS:
        assert f"{label}:" in text or f"{label} (" in text, label


def test_a_filled_section_passes() -> None:
    assert ds.real_machine_problem(FILLED) is None


@pytest.mark.parametrize(
    "line",
    [
        "N/A -- the diff only moves a pinned table and runs no new code.",
        "N/A \u2014 docs only.",  # em dash
        "n/a -- comment-only change",  # case-insensitive
    ],
)
def test_a_genuine_na_passes(line: str) -> None:
    assert ds.real_machine_problem(f"## Real-machine verification\n\n{line}\n") is None


def test_a_missing_section_is_a_problem() -> None:
    assert (
        ds.real_machine_problem("## What changed\n\nx\n")
        == "no '## Real-machine verification' section"
    )


def test_an_empty_section_is_a_problem() -> None:
    body = "## Real-machine verification\n\n## Screenshots / video\n\nx\n"
    assert ds.real_machine_problem(body) == "the section is empty"


@pytest.mark.parametrize(
    "note",
    [
        "Not run: no machine was set up for this draft.",
        "Not yet run. Planned: one relay Crew whose host is stopped.",
        "No real machine was set up, and I had no host to reproduce on.",
    ],
)
def test_a_not_run_note_is_a_problem(note: str) -> None:
    problem = ds.real_machine_problem(f"## Real-machine verification\n\n{note}\n")
    assert problem is not None and "line" in problem


def test_the_commented_template_example_does_not_count() -> None:
    # The template ships the section with its guidance in an HTML comment; left as
    # is, that comment is not a filled record.
    body = (
        "## Real-machine verification\n\n"
        "<!-- Machine: <type>\n"
        "     Before (main <sha12>): `<command>` -> <failing output>\n"
        "     After (head <sha12>): `<command>` -> <passing output>\n"
        "     Cleanup: <terminated | own computer> -->\n"
    )
    assert ds.real_machine_problem(body) is not None


def test_a_fenced_example_does_not_count() -> None:
    body = (
        "## Real-machine verification\n\n"
        "```\nMachine: x\nBefore (main a): y\nAfter (head b): z\nCleanup: w\n```\n"
    )
    assert ds.real_machine_problem(body) is not None


def test_a_bold_list_item_form_passes() -> None:
    body = (
        "## Real-machine verification\n\n"
        "- **Machine:** own computer\n"
        "- **Before (main ab12):** `cmd` -> red\n"
        "- **After (head cd34):** `cmd` -> green\n"
        "- **Cleanup:** own computer\n"
    )
    assert ds.real_machine_problem(body) is None


def test_a_partial_section_names_the_missing_labels() -> None:
    body = (
        "## Real-machine verification\n\n"
        "Machine: own computer\nBefore (main ab12): `cmd` -> red\n"
    )
    problem = ds.real_machine_problem(body)
    assert problem == "no After:, Cleanup: line"


def test_the_next_heading_bounds_the_section() -> None:
    # A filled Before/After under a LATER heading must not satisfy the empty section.
    body = (
        "## Real-machine verification\n\n"
        "## Tests\n\nBefore (main a): x\nAfter (head b): y\nMachine: z\nCleanup: w\n"
    )
    assert ds.real_machine_problem(body) == "the section is empty"


@pytest.mark.parametrize(
    "value",
    ["", "   ", "<!-- fill me in -->", "<EC2 type or your computer>, <OS + version>"],
    ids=["empty", "blank", "comment-only", "placeholder-only"],
)
def test_a_label_with_no_value_is_a_problem(value: str) -> None:
    body = FILLED.replace("Cleanup: own computer, no gateway started", "Cleanup: " + value)
    assert ds.real_machine_problem(body) == "nothing after Cleanup:"


def test_all_four_labels_with_empty_values_are_a_problem() -> None:
    body = "## Real-machine verification\n\nMachine:\nBefore:\nAfter:\nCleanup:\n"
    assert ds.real_machine_problem(body) == "nothing after Machine:, Before:, After:, Cleanup:"


def test_the_template_example_uncommented_but_unfilled_is_a_problem() -> None:
    lines = TEMPLATE.read_text(encoding="utf-8").split(ds.RMV_HEADING, 1)[1].split("## ", 1)[0]
    example = "\n".join(
        line.strip().removesuffix("-->").strip()
        for line in lines.splitlines()
        if line.strip().startswith(ds.RMV_LABELS)
    )
    problem = ds.real_machine_problem(ds.RMV_HEADING + "\n\n" + example + "\n")
    assert problem == "nothing after Machine:, Before:, After:, Cleanup:"


def test_a_value_on_the_lines_below_the_label_passes() -> None:
    body = (
        "## Real-machine verification\n\n"
        "Machine: own computer\n"
        "Before (main ab12):\n    $ python repro.py\n    AssertionError\n"
        "After (head cd34):\n    $ python repro.py\n    ok\n"
        "Cleanup: own computer\n"
    )
    assert ds.real_machine_problem(body) is None


def test_fenced_output_below_its_label_passes() -> None:
    body = (
        "## Real-machine verification\n\n"
        "Machine: own computer\n"
        "Before (main ab12):\n```\n$ python repro.py\nAssertionError\n```\n"
        "After (head cd34):\n```\n$ python repro.py\nok\n```\n"
        "Cleanup: own computer\n"
    )
    assert ds.real_machine_problem(body) is None


def test_an_empty_fence_below_a_label_is_no_value() -> None:
    body = FILLED.replace("Cleanup: own computer, no gateway started", "Cleanup:\n```\n\n```")
    assert ds.real_machine_problem(body) == "nothing after Cleanup:"


def test_an_na_line_with_no_reason_is_a_problem() -> None:
    body = "## Real-machine verification\n\nN/A -- <what in the diff runs nothing>\n"
    assert ds.real_machine_problem(body) == "the N/A line gives no reason"


def test_an_unclosed_fenced_example_does_not_count() -> None:
    # An unclosed fence renders as code to the end of the body, so its lines are no record.
    body = (
        "## Real-machine verification\n\n"
        "```\nMachine: x\nBefore (main a): y\nAfter (head b): z\nCleanup: w\n"
    )
    assert ds.real_machine_problem(body) is not None


# --- real_machine_check: the base-template gate and exit 27 -----------------
#
# These run ``main`` in process, so no case starts an interpreter of its own; the only
# children are git, each bounded by the suite's ``FALLBACK_TIMEOUT_SECS``.


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_VARS}
    env.update(
        GIT_TEMPLATE_DIR="",
        GIT_AUTHOR_NAME="Test",
        GIT_AUTHOR_EMAIL="test@example.invalid",
        GIT_COMMITTER_NAME="Test",
        GIT_COMMITTER_EMAIL="test@example.invalid",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
    )
    env.update(git_maintenance_off_entries(env))
    return env


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        env=_git_env(),
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def _make_repo(tmp_path: Path, *, with_template: bool) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    if with_template:
        (repo / ".github").mkdir()
        (repo / ".github" / "PULL_REQUEST_TEMPLATE.md").write_text(
            "## What changed\n\n## Real-machine verification\n\n<!-- example -->\n",
            encoding="utf-8",
        )
    (repo / "README.md").write_text("hi\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    (repo / "mod.py").write_text("x = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "change")
    return repo


CheckBody = Callable[[Path, str], tuple[int, str]]


@pytest.fixture
def check_body(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> CheckBody:
    for name, value in _git_env().items():
        monkeypatch.setenv(name, value)
    for name in _GIT_LOCATION_VARS:
        monkeypatch.delenv(name, raising=False)

    def run(repo: Path, body: str) -> tuple[int, str]:
        (repo / ".git" / ds.BODY_FILENAME).write_text(body, encoding="utf-8")
        monkeypatch.chdir(repo)
        rc = ds.main(["diff_signals.py", "main", "--check-body"])
        captured = capsys.readouterr()
        return rc, captured.out + captured.err

    return run


_ACCOUNTED = "## What changed\n\nmod.py sets x.\n\n"


def test_the_script_exits_27_on_a_not_run_section(tmp_path: Path, check_body: CheckBody) -> None:
    repo = _make_repo(tmp_path, with_template=True)
    rc, out = check_body(
        repo, _ACCOUNTED + "## Real-machine verification\n\nNot run: no machine.\n"
    )
    assert rc == 27, out
    assert "REAL-MACHINE VERIFICATION:" in out


def test_the_script_exits_27_on_empty_values(tmp_path: Path, check_body: CheckBody) -> None:
    repo = _make_repo(tmp_path, with_template=True)
    body = "## Real-machine verification\n\nMachine:\nBefore:\nAfter:\nCleanup:\n"
    rc, out = check_body(repo, _ACCOUNTED + body)
    assert rc == 27, out


def test_the_script_accepts_a_filled_section(tmp_path: Path, check_body: CheckBody) -> None:
    repo = _make_repo(tmp_path, with_template=True)
    rc, out = check_body(repo, _ACCOUNTED + FILLED)
    assert rc == 0, out
    assert "REAL-MACHINE VERIFICATION" not in out


def test_the_script_accepts_a_genuine_na(tmp_path: Path, check_body: CheckBody) -> None:
    repo = _make_repo(tmp_path, with_template=True)
    rc, out = check_body(repo, _ACCOUNTED + "## Real-machine verification\n\nN/A -- docs only.\n")
    assert rc == 0, out


def test_a_base_without_the_template_section_skips_the_check(
    tmp_path: Path, check_body: CheckBody
) -> None:
    # Another repo, or one whose template has no such section: silent skip, exit 0.
    repo = _make_repo(tmp_path, with_template=False)
    rc, out = check_body(repo, _ACCOUNTED + "## Real-machine verification\n\nNot run.\n")
    assert rc == 0, out
    assert "REAL-MACHINE VERIFICATION" not in out
