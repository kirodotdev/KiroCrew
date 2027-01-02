"""``scripts/run_workflow_step.py``: CI's inline greps, run before the push."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from git_maintenance_helpers import git_maintenance_off_entries
from skill_script_helpers import load_skill_script

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ".github/workflows/code-review.yml"
ADDED_LINES = ".github/scripts/added-text-lines.sh"
FRONTEND = "Check frontend blocking rules"
BACKEND = "Check backend security rules"
FLOOR = {  # what the backend step looks for in the tree itself
    "src/kiro_crew/security/paths.py": 'LEAVES = ("denied_commands.json",)\n',
    "src/kiro_crew/platform/governance.py": 'BOOT = (".kiro/crew/denied_commands.json",)\n',
    "website/src/App.tsx": "export const a = 1\n",
}

runner = load_skill_script("run_workflow_step_under_test", ROOT / "scripts/run_workflow_step.py")


def _has_pcre_grep() -> bool:
    if not (shutil.which("grep") and shutil.which("bash")):
        return False
    done = subprocess.run(["grep", "-qP", "^x$"], input=b"x\n", timeout=FALLBACK_TIMEOUT_SECS)
    return done.returncode == 0


# The gate map starts this script on Linux only. On Windows the bare `bash` is the WSL launcher.
needs_pcre_grep = pytest.mark.skipif(
    sys.platform == "win32" or not _has_pcre_grep(), reason="the steps use GNU grep -P"
)


def _git(repo: Path, *args: str) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    env.update(git_maintenance_off_entries(env))
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def _commit(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "x")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _commit(root, {WORKFLOW: (ROOT / WORKFLOW).read_text(encoding="utf-8"), **FLOOR})
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.setattr(runner, "ROOT", root)
    return root


def _main() -> int:
    return runner.main(["code-review.yml", "autosde-rules", FRONTEND, BACKEND])


@needs_pcre_grep
def test_a_diff_that_breaks_no_rule_passes(repo: Path, capsys) -> None:
    _commit(repo, {"website/src/App.tsx": "export const a = 2\n"})
    assert _main() == 0
    assert "2 step(s) of code-review.yml found nothing." in capsys.readouterr().out


@needs_pcre_grep
@pytest.mark.parametrize(
    ("name", "text", "message"),
    [
        (
            "website/src/App.tsx",
            "export const a = <div onClick={go}>x</div>\n",
            "Use <Clickable> component",
        ),
        ("src/kiro_crew/pick.py", 'MODEL = "gpt-5"\n', "Do not hardcode a model id"),
        ("src/kiro_crew/platform/governance.py", "BOOT = ()\n", "governance boot-integrity"),
    ],
)
def test_each_steps_own_greps_find_a_planted_line(repo, capsys, name, text, message) -> None:
    _commit(repo, {name: text})
    assert _main() == 1
    assert message in capsys.readouterr().out


@pytest.mark.parametrize(
    ("job", "name", "why"),
    [
        ("autosde-rules", "Get changed files", "needs more than BASE and HEAD"),
        ("autosde-rules", "No such step", "has no one step"),
        ("no-such-job", FRONTEND, "has no one step"),
    ],
)
def test_a_step_it_cannot_stand_in_for_is_refused(capsys, job, name, why) -> None:
    assert runner.main(["code-review.yml", job, name]) == 2
    assert why in capsys.readouterr().err


def test_a_grep_without_perl_patterns_is_refused_not_passed(monkeypatch, capsys) -> None:
    """BSD grep fails on -P; inside the step's `if` that failure reads as nothing found."""

    def no_perl(argv, **_kwargs):
        return subprocess.CompletedProcess(argv, 2, "", "")

    monkeypatch.setattr(runner.subprocess, "run", no_perl)
    assert _main() == 2
    assert "this grep has no -P" in capsys.readouterr().err


# A workflow of our own: a step that installs, and two that use what it installed.
_TOOL = """
jobs:
  lint:
    steps:
      - name: Install it
        env:
          TOOL_VERSION: "1.2"
        run: |
          mkdir "$RUNNER_TEMP/bin"
          printf '#!/bin/sh\\necho tool %s; exit %s\\n' "$TOOL_VERSION" "$TOOL_EXIT" \\
            > "$RUNNER_TEMP/bin/kc-tool"
          chmod +x "$RUNNER_TEMP/bin/kc-tool"
          echo "$RUNNER_TEMP/bin" >> "$GITHUB_PATH"
      - name: Use it
        run: |
          echo "$RUNNER_TEMP"
          kc-tool
      - name: Broken install
        run: echo no route to host; exit 6
      - name: A secret
        env:
          TOKEN: ${{ secrets.TOKEN }}
        run: kc-tool
"""


@pytest.fixture
def tool_repo(repo: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (repo / ".github/workflows/tool.yml").write_text(_TOOL, encoding="utf-8")
    monkeypatch.setenv("TOOL_EXIT", "0")
    return repo


def _tool(*steps: str, setup: str = "Install it") -> int:
    return runner.main(["--setup", setup, "tool.yml", "lint", *steps])


@needs_pcre_grep
def test_what_a_setup_step_installs_is_on_the_path_and_removed_after(
    tool_repo, monkeypatch, capsys
) -> None:
    (tool_repo.parent / "with space").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tool_repo.parent / "with space"))
    monkeypatch.setenv("TOOL_EXIT", "1")
    assert _tool("Use it") == 1
    out = capsys.readouterr().out
    title, folder, said = out.strip().splitlines()
    assert (title, said) == ("Use it:", "tool 1.2")
    assert "workflow-step-" in folder and not Path(folder).exists()
    monkeypatch.setenv("TOOL_EXIT", "0")
    assert _tool("Use it") == 0


@needs_pcre_grep
def test_a_setup_step_that_fails_is_not_a_finding(tool_repo, capsys) -> None:
    """With no network nothing was checked, so the answer is 2 and not 1."""
    assert _tool("Use it", setup="Broken install") == 2
    err = capsys.readouterr().err
    assert "Broken install failed" in err and "no route to host" in err


def test_an_env_value_only_a_runner_has_is_refused(tool_repo, capsys) -> None:
    assert _tool("A secret") == 2
    assert "needs more than BASE and HEAD" in capsys.readouterr().err


@needs_pcre_grep
def test_the_language_scan_reads_the_added_lines_only(repo, tmp_path, monkeypatch, capsys) -> None:
    """The step as it is in the workflow, with a stand-in for the tool it downloads."""
    fake = tmp_path / "bin" / "woke"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\nsed -n 's/planted-word/& (error)/p'\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([str(fake.parent), os.environ["PATH"]]))
    argv = ["code-review.yml", "inclusive-language", "Scan only changed lines"]
    _commit(repo, {ADDED_LINES: (ROOT / ADDED_LINES).read_text(encoding="utf-8")})
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _commit(repo, {"docs/a.md": "fine\n"})
    assert runner.main(argv) == 0
    _commit(repo, {"docs/a.md": "fine\nplanted-word\n"})
    assert runner.main(argv) == 1
    assert "planted-word" in capsys.readouterr().out
