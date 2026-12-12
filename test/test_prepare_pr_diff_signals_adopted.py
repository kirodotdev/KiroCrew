"""``diff_signals.py --check-body`` and the adopted-app wheel-copy check (exit 28).

PR Hygiene's "Require an app-repo commit for an adopted app's wheel copy" step runs
``.github/scripts/adopted_wheel_copy_check.py`` from the base ref. ``--check-body``
runs the same script, read from ``origin/<base>``, with the inputs that step gives it,
so a body CI would fail fails locally first. The unit-level rules of the check live in
test_adopted_wheel_copy_check.py.

Each case calls ``diff_signals.main`` in-process, so a test starts no interpreter child
of its own (testing-conventions D8). The one child a case runs is the subject's own run
of the base ref's ``adopted_wheel_copy_check.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Callable

import pytest
from git_maintenance_helpers import git_maintenance_off_entries
from skill_script_helpers import load_skill_script

from kiro_crew.platform.update_governance import _GIT_LOCATION_VARS
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# One worker runs the module, so the CI-script child each case starts runs one at a
# time rather than several cold starts at once on different workers (D8).
pytestmark = pytest.mark.xdist_group(name="prepare_pr_diff_signals_adopted_child")

ROOT = Path(__file__).resolve().parent.parent
PREPARE_PR = ROOT / "src" / "kiro_crew" / "builtin_skills" / "kirocrew-dev" / "kirocrew-prepare-pr"
SCRIPT = PREPARE_PR / "scripts" / "diff_signals.py"
CHECK = ROOT / ".github" / "scripts" / "adopted_wheel_copy_check.py"
WORKFLOW = ROOT / ".github" / "workflows" / "pr-hygiene.yml"
# The paths PR Hygiene's step reads, spelt as .github/workflows/pr-hygiene.yml spells them.
CHECK_PATH = ".github/scripts/adopted_wheel_copy_check.py"
PINS_PATH = "src/kiro_crew/apps/adoption-pins.json"

ds = load_skill_script("prepare_pr_diff_signals_adopted_under_test", SCRIPT)

SLUG = "KiroCrewCaptain/kirocrew-app-papyrus"
PINS = json.dumps(
    {"schemaVersion": 1, "pins": [{"name": "papyrus", "repository": "https://github.com/" + SLUG}]}
)
PAGE = "website/src/apps/papyrus/Page.tsx"
OTHER = "website/src/apps/notes/Page.tsx"
BODY = "## What changed\n\n{} changes.\n"
APP_REPO_LINE = "\nApp repo: {}#13\n".format(SLUG)
CI_MESSAGE = "This PR changes the wheel copy of an adopted app."
PIN_ROW_MESSAGE = "papyrus: this PR adds or changes its pin row"
PASS_MESSAGE = "No adopted app's wheel copy changes without its app-repo commit."


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_VARS}
    env.update(
        {
            "GIT_TEMPLATE_DIR": "",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
        }
    )
    env.update(git_maintenance_off_entries(env))
    return env


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_git_env(),
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout


def _write(repo: Path, path: str, text: str) -> None:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _make_repo(root: Path, *, with_script: bool = True, pinned: bool = True) -> Path:
    repo = root / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _write(repo, PAGE, "export const x = 1;\n")
    _write(repo, OTHER, "export const x = 1;\n")
    if pinned:
        _write(repo, PINS_PATH, PINS)
    if with_script:
        _write(repo, CHECK_PATH, CHECK.read_text(encoding="utf-8"))
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    return repo


def _change(repo: Path, path: str) -> None:
    _write(repo, path, "export const x = 2;\n")
    _git(repo, "commit", "-q", "-am", "feat: change " + path)


def _change_pin_row(repo: Path) -> str:
    """Commit a change to papyrus's pin row; return the merge base's sha."""
    merge_base = _git(repo, "rev-parse", "HEAD").strip()
    pins = json.loads(PINS)
    pins["pins"][0]["version"] = "0.2.4"
    _write(repo, PINS_PATH, json.dumps(pins))
    _git(repo, "commit", "-q", "-am", "feat: pin papyrus 0.2.4")
    return merge_base


def _pinned_no_line(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root)
    _change(repo, PAGE)
    return repo, BODY.format(PAGE)


def _with_line(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root)
    _change(repo, PAGE)
    return repo, BODY.format(PAGE) + APP_REPO_LINE


def _unpinned(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root)
    _change(repo, OTHER)
    return repo, BODY.format(OTHER)


def _weakened(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root)
    _change(repo, PAGE)
    _write(repo, CHECK_PATH, "import sys\nsys.exit(0)\n")
    _git(repo, "commit", "-q", "-am", "weaken")
    return repo, BODY.format(PAGE + " and " + CHECK_PATH)


def _pinned_after_cut(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root, pinned=False)
    fork_point = _git(repo, "rev-parse", "HEAD").strip()
    _write(repo, PINS_PATH, PINS)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "pin papyrus")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "-b", "topic", fork_point)
    _change(repo, PAGE)
    return repo, BODY.format(PAGE)


def _no_script(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root, with_script=False)
    _change(repo, PAGE)
    return repo, BODY.format(PAGE)


def _subdir_relative(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root)
    # diff.relative shortens a subdirectory run's name-status paths unless git reads the root.
    _git(repo, "config", "diff.relative", "true")
    _change(repo, PAGE)
    return repo, BODY.format(PAGE)


def _pin_row_no_base(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root)
    _change_pin_row(repo)
    return repo, BODY.format(PINS_PATH)


def _pin_row_with_base(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root)
    merge_base = _change_pin_row(repo)
    return repo, BODY.format(PINS_PATH) + "\nWheel-copy base: papyrus@{}\n".format(merge_base)


def _first_pin_row_no_base(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root, pinned=False)
    _write(repo, PINS_PATH, PINS)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "feat: pin papyrus")
    return repo, BODY.format(PINS_PATH)


CheckBody = Callable[[Callable[[Path], tuple[Path, str]], Path, str], tuple[int, str]]


@pytest.fixture
def check_body(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> CheckBody:
    """Build a case in ``root``, then run ``--check-body`` from ``start`` within it."""
    for name, value in _git_env().items():
        monkeypatch.setenv(name, value)
    for name in (*_GIT_LOCATION_VARS, "BASE_TIP", "PR_BODY", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)

    def run(build: Callable[[Path], tuple[Path, str]], root: Path, start: str) -> tuple[int, str]:
        repo, body = build(root)
        (repo / ".git" / ds.BODY_FILENAME).write_text(body, encoding="utf-8")
        monkeypatch.chdir(repo / start)
        rc = ds.main(["diff_signals.py", "main", "--check-body"])
        captured = capsys.readouterr()
        return rc, captured.out + captured.err

    return run


def test_the_check_and_pin_paths_are_the_ones_pr_hygiene_reads() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert 'git show "$BASE_TIP:{}"'.format(ds.ADOPTED_CHECK) in workflow
    assert "pins_path={}".format(ds.ADOPTION_PINS) in workflow


def test_pinned_wheel_copy_change_without_app_repo_line_is_exit_28(
    tmp_path: Path, check_body: CheckBody
) -> None:
    rc, out = check_body(_pinned_no_line, tmp_path, ".")
    assert rc == 28, out
    assert "ADOPTED APP: " + CI_MESSAGE in out
    assert "  papyrus: {} -- add 'App repo: {}@<commit>'".format(PAGE, SLUG) in out
    assert "::error::" not in out


def test_app_repo_line_passes(tmp_path: Path, check_body: CheckBody) -> None:
    rc, out = check_body(_with_line, tmp_path, ".")
    assert rc == 0, out
    assert PASS_MESSAGE in out


def test_change_outside_pinned_apps_passes(tmp_path: Path, check_body: CheckBody) -> None:
    rc, out = check_body(_unpinned, tmp_path, ".")
    assert rc == 0, out
    assert PASS_MESSAGE in out
    assert "ADOPTED APP" not in out


def test_branch_cannot_weaken_its_own_copy_of_the_check(
    tmp_path: Path, check_body: CheckBody
) -> None:
    rc, out = check_body(_weakened, tmp_path, ".")
    assert rc == 28, out
    assert "ADOPTED APP: " + CI_MESSAGE in out


def test_pin_that_landed_on_the_base_after_the_branch_was_cut_still_holds(
    tmp_path: Path, check_body: CheckBody
) -> None:
    rc, out = check_body(_pinned_after_cut, tmp_path, ".")
    assert rc == 28, out


def test_base_without_the_check_skips_it(tmp_path: Path, check_body: CheckBody) -> None:
    rc, out = check_body(_no_script, tmp_path, ".")
    assert rc == 0, out
    assert "ADOPTED APP" not in out


def test_a_run_from_a_subdirectory_reads_the_repository_root(
    tmp_path: Path, check_body: CheckBody
) -> None:
    rc, out = check_body(_subdir_relative, tmp_path, "website")
    assert rc == 28, out
    assert "ADOPTED APP: " + CI_MESSAGE in out
    assert "  papyrus: {} -- add".format(PAGE) in out


def test_pin_row_change_without_its_wheel_copy_base_is_exit_28(
    tmp_path: Path, check_body: CheckBody
) -> None:
    rc, out = check_body(_pin_row_no_base, tmp_path, "website")
    assert rc == 28, out
    assert PIN_ROW_MESSAGE in out


def test_pin_row_change_naming_its_wheel_copy_base_passes(
    tmp_path: Path, check_body: CheckBody
) -> None:
    rc, out = check_body(_pin_row_with_base, tmp_path, "website")
    assert rc == 0, out
    assert PASS_MESSAGE in out


def test_first_pin_row_without_its_wheel_copy_base_is_exit_28(
    tmp_path: Path, check_body: CheckBody
) -> None:
    rc, out = check_body(_first_pin_row_no_base, tmp_path, ".")
    assert rc == 28, out
    assert PIN_ROW_MESSAGE in out
