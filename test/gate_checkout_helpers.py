"""A small checkout that holds the local gate's scripts, for the tests that run one of them.

A gate script works on the tree it stands in and reads every test file there, its self-test
nineteen times over. In a checkout of a few hundred one-line tests it follows the same rules
in a second or two, and what it answers does not depend on what every other test file says.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from push_guard_helpers import _fixture_git_env

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parent.parent
#: What the scripts load and read beside the tests they choose from.
GATE_FILES = (
    "scripts/run_scoped_tests.py",
    "scripts/run_scoped_tests_argv.py",
    "scripts/run_scoped_tests_budget.py",
    "scripts/run_scoped_tests_facades.py",
    "scripts/run_scoped_tests_tree_scans.py",
    "scripts/leaf_test_scope.py",
    "scripts/local-gate.py",
    "scripts/local_gate_record.py",
    "scripts/local_gate_failures.txt",
    "scripts/check_website_install.py",
    "scripts/explicit_file_targets.py",
    "scripts/git_names.py",
    "scripts/ci-surface-tests.py",
    "scripts/ci_test_selection_enforce.py",
    "src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/_base_ref.py",
    "test/platform_collect_ignore_helpers.py",
    "test/windows-collect-ignore.txt",
    "test/macos-collect-ignore.txt",
    "setup.cfg",
    "xdist_budget.py",
)
#: Enough tests of each kind for one command line to overflow.
TESTS = 300


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        env=_fixture_git_env(),
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.strip()


def gate_checkout(root: Path, files: dict[str, str], *real: str) -> Path:
    """A repository at *root* whose one commit holds the gate, *files*, the *real* files of
    this checkout, and tests that name none of them."""
    for name in (*GATE_FILES, *real):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, root / name)
    filler = {f"test/test_filler_{number}.py": "def test_x(): pass\n" for number in range(TESTS)}
    filler |= {f"website/src/test/Filler{number}.test.ts": "test('x')\n" for number in range(TESTS)}
    for name, text in {**filler, **files}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    return root
