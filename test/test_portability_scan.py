"""``.github/scripts/portability_scan.py``: PR Policy's added-line POSIX scan.

One script serves CI and the run before a push, so what it flags is tested here once.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from git_maintenance_helpers import git_maintenance_off_entries
from skill_script_helpers import load_skill_script

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / ".github" / "scripts" / "portability_scan.py"

scan = load_skill_script("portability_scan_under_test", SCRIPT)


def _rules_hit(text: str) -> list[str]:
    return [message for message, _ in scan.findings([("src/kiro_crew/x.py", 1, text)])]


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        ('subprocess.run(["bash", "-c", cmd])', "Hardcoded shell"),
        ("subprocess.run(cmd, shell=True)", "Hardcoded shell"),
        ("os.system(cmd)", "Hardcoded shell"),
        ('PATH = "/usr/bin/env"', "Absolute POSIX path"),
        ("os.kill(pid, 0)", "POSIX-only process"),
        ("signal.SIGKILL", "POSIX-only process"),
        ('name.split("/")', "Manual '/'"),
        ('root + "/" + name', "Manual '/'"),
        ('"/" + name', "Manual '/'"),
        ("import fcntl", "Module-level import"),
        ("from termios import tcgetattr", "Module-level import"),
    ],
)
def test_a_line_that_assumes_posix_is_reported(text, rule) -> None:
    hits = _rules_hit(text)
    assert len(hits) == 1 and hits[0].startswith(rule), hits


@pytest.mark.parametrize(
    "text",
    [
        "# os.kill(pid, 0) terminates the target on Windows",
        '"""Never ``shell=True``: it needs a shell."""',
        "    import fcntl",  # guarded: the guard is on a line above it
        "import ptyprocess",
        "platform_compat.kill_process(pid)",
        'path = Path(base) / "tmp"',
        'open(path, "w")',  # a line cannot show an encoding= given on the next one
    ],
)
def test_prose_a_guarded_import_and_portable_code_pass(text) -> None:
    assert _rules_hit(text) == []


def test_a_finding_names_the_file_and_the_line_of_the_added_text() -> None:
    patch = "\n".join(
        [
            "diff --git a/src/kiro_crew/a.py b/src/kiro_crew/a.py",
            "--- a/src/kiro_crew/a.py",
            "+++ b/src/kiro_crew/a.py",
            "@@ -3,0 +4,2 @@ def f():",
            "+++ b/not/a/header",
            "+    os.fork()",
            "@@ -9 +11 @@",
            "-    os.fork()",
            "+    os.getuid()",
        ]
    )
    lines = scan.added_lines(patch)
    assert lines == [
        ("src/kiro_crew/a.py", 4, "++ b/not/a/header"),
        ("src/kiro_crew/a.py", 5, "    os.fork()"),
        ("src/kiro_crew/a.py", 11, "    os.getuid()"),
    ]
    ((_, where),) = scan.findings(lines)
    assert where == ["src/kiro_crew/a.py:5: os.fork()", "src/kiro_crew/a.py:11: os.getuid()"]


@pytest.mark.parametrize(
    ("exempt", "code", "mark"), [("false", 1, "::error::"), ("true", 0, "::warning::")]
)
def test_the_label_reports_and_passes(monkeypatch, tmp_path, capsys, exempt, code, mark) -> None:
    monkeypatch.setattr(scan, "_patch", lambda revisions: PATCH)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("EXEMPT", exempt)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    assert scan.main(["portability_scan.py", "HEAD^1", "HEAD"]) == code
    assert mark + "POSIX-only process" in capsys.readouterr().out
    assert "src/kiro_crew/a.py:1: os.fork()" in (tmp_path / "summary.md").read_text()


PATCH = "+++ b/src/kiro_crew/a.py\n@@ -0,0 +1 @@\n+os.fork()\n"


def test_a_change_that_cannot_be_read_is_not_a_pass() -> None:
    for args in (["no-such-revision"], [""], ["--output=x"], []):
        done = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=ROOT,
            capture_output=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        assert done.returncode == 2, args


def test_a_file_marked_binary_for_diffs_is_still_read(tmp_path, monkeypatch) -> None:
    """`-diff` in .gitattributes prints "Binary files differ" where the lines should be."""
    repo = tmp_path / "repo"
    source = repo / "src/kiro_crew/x.py"
    source.parent.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    env.update(git_maintenance_off_entries(env))

    def git(*args: str) -> None:
        name = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run(
            ["git", *name, *args], cwd=repo, env=env, check=True, timeout=FALLBACK_TIMEOUT_SECS
        )

    git("init", "-q", "-b", "main")
    (repo / ".gitattributes").write_text("*.py -diff\n", encoding="utf-8")
    source.write_text("x = 1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "base")
    source.write_text("x = 1\nos.kill(pid, 0)\n", encoding="utf-8")
    monkeypatch.chdir(repo)
    assert "+os.kill(pid, 0)" in scan._patch(["HEAD"])
