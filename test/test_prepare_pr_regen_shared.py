"""``regen_shared.py``: rebuild shared generated files last, on a fresh rebase.

The generator table is data, so the engine is tested with stub generators in a
throwaway git repository, and the real table is checked against this checkout:
every file and tool it names exists, and the files it does not cover have no
generator.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import git_repo_templates
import pytest
from git_maintenance_helpers import git_maintenance_off_entries
from printed_command_helpers import HOST_SHELLS, run_printed, shell_blocks
from skill_script_helpers import load_skill_script, skill_text

from kiro_crew import platform_compat
from kiro_crew.platform.update_governance import _GIT_LOCATION_VARS
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parent.parent
PREPARE_PR = ROOT / "src" / "kiro_crew" / "builtin_skills" / "kirocrew-dev" / "kirocrew-prepare-pr"
SCRIPT = PREPARE_PR / "scripts" / "regen_shared.py"
SKILL = PREPARE_PR / "SKILL.md"
REFERENCE = PREPARE_PR / "references" / "split-and-regen.md"

rs = load_skill_script("prepare_pr_regen_shared_under_test", SCRIPT)

repo_templates = git_repo_templates.repo_templates  # the fixture, bound for this module


def _env() -> dict[str, str]:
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
    # Pointing GIT_CONFIG_GLOBAL away drops the suite's global file, so the
    # maintenance entries go on the env this helper built.
    env.update(git_maintenance_off_entries(env))
    return env


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        env=_env(),
        timeout=FALLBACK_TIMEOUT_SECS,
    )


@pytest.fixture(autouse=True)
def _git_identity(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The script shells out to git with the ambient environment."""
    for key, value in _env().items():
        _floor_monkeypatch.setenv(key, value)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _entry(
    files: list[str],
    code: str,
    *,
    requires: list[str] | None = None,
    inputs: list[str] | None = None,
    name: str = "stub",
) -> dict:
    return {
        "name": name,
        "files": files,
        "requires": requires or [],
        "inputs": inputs or [],
        "argv": [sys.executable, "-c", code],
        "note": "test stub",
    }


@pytest.fixture
def repo(tmp_path: Path, repo_templates) -> Path:
    """``origin/main`` is one commit; HEAD adds a commit that edits nothing shared."""
    return repo_templates.copy(_build_repo, tmp_path / "repo")


def _build_repo(root: Path) -> None:
    _git(root, "init", "-q", "-b", "main")
    _write(root / "gen" / "out.txt", "stale\n")
    _write(root / "src.txt", "1\n")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    _write(root / "src.txt", "2\n")
    _git(root, "commit", "-q", "-am", "mine")


REWRITE = "open('gen/out.txt','w').write('fresh\\n')"
NOOP = "pass"


def _touch_generated(repo: Path) -> None:
    _write(repo / "gen" / "out.txt", "branch edit\n")
    _git(repo, "commit", "-q", "-am", "touch generated file")


def test_nothing_stale_runs_no_generator_and_exits_zero(repo: Path) -> None:
    marker = repo / "ran"
    code, lines = rs.regen(
        str(repo), "main", [_entry(["gen/out.txt"], f"open({str(marker)!r},'w').write('x')")]
    )
    assert code == 0
    assert not marker.exists()
    assert "nothing to do" in lines[-1]


def test_a_stale_file_is_regenerated_and_exit_is_twenty(repo: Path) -> None:
    _touch_generated(repo)
    code, lines = rs.regen(str(repo), "main", [_entry(["gen/out.txt"], REWRITE)])
    assert code == 20
    assert (repo / "gen" / "out.txt").read_text(encoding="utf-8") == "fresh\n"
    assert "  rewrote: gen/out.txt" in lines
    hint = _amend_hint(lines)
    if platform_compat.IS_WINDOWS:
        words = [
            w.replace("''", "'") for w in re.findall("'((?:[^']|'')*)'", hint["powershell"][0])
        ]
    else:
        words = shlex.split(hint["sh"][0])
    assert words[0] == sys.executable
    assert words[2:] == ["--amend", "--", "gen/out.txt"]
    # Run from the repository root, the script must be reachable by the printed path.
    assert os.path.isabs(words[1])
    assert Path(words[1]).is_file()
    assert Path(words[1]) == PREPARE_PR / "scripts" / "push_guard.py"


def _amend_hint(lines: list[str]) -> dict[str, list[str]]:
    return shell_blocks(lines[lines.index("amend what changed:") + 1 :])


_ARGV_DUMP = """import json, os, sys
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "argv.json"), "w", encoding="utf-8") as out:
    json.dump(sys.argv[1:], out)
"""


@pytest.mark.parametrize(
    "folder",
    [
        "my skill",
        "O'Brien",
        pytest.param(
            'say "hi"',
            marks=pytest.mark.skipif(platform_compat.IS_WINDOWS, reason='no " in a name'),
        ),
        "100% sure",
        "Hey!",
        "R^D",
        "R&D",
        "Grüße 文档",
    ],
)
def test_the_amend_hint_runs_as_pasted_in_each_shell(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    """Every line the hint prints runs in its own shell and passes the words it shows.

    cmd.exe gets no line for a path holding %, ! or a ", which it would expand or end
    the quoting on; PowerShell and sh get one for every path."""
    stand_in = tmp_path / folder / "push_guard.py"
    stand_in.parent.mkdir()
    stand_in.write_text(_ARGV_DUMP, encoding="utf-8")
    monkeypatch.setattr(rs, "PUSH_GUARD", str(stand_in))
    _touch_generated(repo)
    _, lines = rs.regen(str(repo), "main", [_entry(["gen/out.txt"], REWRITE)])
    hint = _amend_hint(lines)
    expected = [s for s in HOST_SHELLS if not (s == "cmd" and any(c in folder for c in '%!"'))]
    assert sorted(hint) == sorted(expected), lines
    for shell, commands in hint.items():
        (stand_in.parent / "argv.json").unlink(missing_ok=True)
        assert len(commands) == 1, lines
        ran = run_printed(shell, commands[0], repo, tmp_path)
        assert ran.returncode == 0, (shell, commands[0], ran.stderr)
        argv = json.loads((stand_in.parent / "argv.json").read_text(encoding="utf-8"))
        assert argv == ["--amend", "--", "gen/out.txt"], (shell, commands[0])


def test_the_amend_hint_on_windows_has_a_line_per_shell(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PowerShell's line puts the call operator before the quoted interpreter, and
    cmd.exe's double-quotes every word."""
    entry = _entry(["gen/out.txt"], REWRITE)  # before sys.executable is replaced below
    shell_lines = rs._quoting.shell_lines
    monkeypatch.setattr(
        rs._quoting, "shell_lines", lambda commands, windows: shell_lines(commands, True)
    )
    monkeypatch.setattr(rs, "PUSH_GUARD", r"C:\O'Brien\R&D\push_guard.py")
    monkeypatch.setattr(rs.sys, "executable", r"C:\Py 3\python.exe")
    _touch_generated(repo)
    _, lines = rs.regen(str(repo), "main", [entry])
    assert lines[lines.index("amend what changed:") :] == [
        "amend what changed:",
        "In PowerShell:",
        r"    & 'C:\Py 3\python.exe' 'C:\O''Brien\R&D\push_guard.py' '--amend' '--' 'gen/out.txt'",
        "In cmd.exe:",
        r'    "C:\Py 3\python.exe" "C:\O'
        + "'"
        + r'Brien\R&D\push_guard.py" "--amend" "--" "gen/out.txt"',
    ]


def test_a_generator_that_changes_nothing_is_exit_zero(repo: Path) -> None:
    _touch_generated(repo)
    code, lines = rs.regen(str(repo), "main", [_entry(["gen/out.txt"], NOOP)])
    assert code == 0
    assert "  already current" in lines


def test_a_file_the_base_moved_also_counts(repo: Path) -> None:
    """The branch has not touched the file, but the base did since the merge base."""
    _git(repo, "checkout", "-q", "-b", "upstream", "origin/main")
    _write(repo / "gen" / "out.txt", "base moved\n")
    _git(repo, "commit", "-q", "-am", "base edits generated file")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "main")
    code, _ = rs.regen(str(repo), "main", [_entry(["gen/out.txt"], REWRITE)])
    assert code == 20


def test_the_default_base_is_the_remote_default_branch_beside_a_local_namesake(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no base argument, the base comes from ``refs/remotes/origin/HEAD``.
    Beside a local branch named ``origin/trunk``, git's ``--short`` record of it turns
    into ``remotes/origin/trunk``; read in full, it still names ``trunk``."""
    _git(repo, "update-ref", "refs/remotes/origin/trunk", "refs/remotes/origin/main")
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    _git(repo, "branch", "origin/trunk", "HEAD")
    monkeypatch.setattr(rs, "REGEN", [])
    monkeypatch.chdir(repo)

    assert rs.main(["regen_shared.py"]) == 0


def test_a_local_branch_named_like_the_remote_base_does_not_hide_its_move(repo: Path) -> None:
    """The base is read as ``refs/remotes/origin/main``. A short ``origin/main``
    resolves a local branch of that name first, and one left at the old base would
    hide the base's edit to the generated file."""
    _git(repo, "branch", "origin/main", "refs/remotes/origin/main")
    _git(repo, "checkout", "-q", "-b", "upstream", "refs/remotes/origin/main")
    _write(repo / "gen" / "out.txt", "base moved\n")
    _git(repo, "commit", "-q", "-am", "base edits generated file")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "main")
    code, _ = rs.regen(str(repo), "main", [_entry(["gen/out.txt"], REWRITE)])
    assert code == 20


def test_an_uncommitted_edit_counts_as_the_branchs_own(repo: Path) -> None:
    _write(repo / "gen" / "out.txt", "edited, not committed\n")
    code, _ = rs.regen(str(repo), "main", [_entry(["gen/out.txt"], REWRITE)])
    assert code == 20


def test_a_changed_generator_input_makes_the_output_stale(repo: Path) -> None:
    """``src.txt`` changed on the branch; the generated file itself did not."""
    entry = _entry(["gen/out.txt"], REWRITE, inputs=["src.*"])
    code, lines = rs.regen(str(repo), "main", [entry])
    assert code == 20
    assert "  rewrote: gen/out.txt" in lines


def test_a_changed_input_with_a_non_ascii_name_makes_the_output_stale(repo: Path) -> None:
    """Line output C-quotes ``site/src/fé.ts`` with a leading double quote, which
    matches no ``site/src/*`` pattern, so reading it that way leaves the output stale."""
    _write(repo / "site" / "src" / "fé.ts", "export const x = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "a non-ASCII generator input")
    entry = _entry(["gen/out.txt"], REWRITE, inputs=["site/src/*"])
    code, lines = rs.regen(str(repo), "main", [entry])
    assert code == 20
    assert "  rewrote: gen/out.txt" in lines


def test_an_input_pattern_crosses_directories_and_misses_unrelated_paths(repo: Path) -> None:
    entries = [_entry(["gen/out.txt"], REWRITE, inputs=["site/src/*"])]
    assert rs.stale_entries(entries, ["site/src/a/b/c.ts"], []) == entries
    assert rs.stale_entries(entries, ["site/other.ts", "src.txt"], []) == []
    assert rs.stale_entries(entries, [], ["site/src/x.ts"]) == entries


def test_taking_the_base_side_of_a_conflicted_output_is_still_stale(tmp_path: Path) -> None:
    """The recipe in split-and-regen.md: ``git checkout --ours`` on the generated file.

    Both sides edit the generated file and the branch also edits an input. After the
    base side wins, the output equals base and is absent from the branch's diff, so
    only the input says it is stale.
    """
    root = tmp_path / "conflict"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _write(root / "gen" / "out.txt", "generated from 1\n")
    _write(root / "src.txt", "1\n")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    _git(root, "checkout", "-q", "-b", "feature")
    _write(root / "src.txt", "2\n")
    _write(root / "gen" / "out.txt", "generated from 2\n")
    _git(root, "commit", "-q", "-am", "branch edits input and output")
    _git(root, "checkout", "-q", "main")
    _write(root / "gen" / "out.txt", "generated from 1, plus an upstream row\n")
    _git(root, "commit", "-q", "-am", "upstream edits the output")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(root, "checkout", "-q", "feature")

    stopped = subprocess.run(
        ["git", "rebase", "refs/remotes/origin/main"],
        cwd=root,
        capture_output=True,
        env=_env(),
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert stopped.returncode != 0, "the rebase must stop on the generated file"
    _git(root, "checkout", "--ours", "--", "gen/out.txt")
    _git(root, "add", "gen/out.txt")
    subprocess.run(
        ["git", "rebase", "--continue"],
        cwd=root,
        check=True,
        capture_output=True,
        env={**_env(), "GIT_EDITOR": "true"},
        timeout=FALLBACK_TIMEOUT_SECS,
    )

    changed = subprocess.run(
        ["git", "diff", "--name-only", "refs/remotes/origin/main...HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_env(),
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.split()
    assert changed == ["src.txt"], "the output now equals the base side"

    outputs_only = _entry(["gen/out.txt"], REWRITE)
    code, lines = rs.regen(str(root), "main", [outputs_only])
    assert code == 0, "an outputs-only trigger reads this as nothing to do"
    assert "nothing to do" in lines[-1]

    with_inputs = _entry(["gen/out.txt"], REWRITE, inputs=["src.txt"])
    code, lines = rs.regen(str(root), "main", [with_inputs])
    assert code == 20
    assert (root / "gen" / "out.txt").read_text(encoding="utf-8") == "fresh\n"
    assert "  rewrote: gen/out.txt" in lines


def test_a_generator_that_touches_another_file_is_an_error(repo: Path) -> None:
    _touch_generated(repo)
    code, lines = rs.regen(
        str(repo),
        "main",
        [_entry(["gen/out.txt"], REWRITE + ";open('src.txt','w').write('oops\\n')")],
    )
    assert code == 2
    assert "outside its list: src.txt" in lines[-1]


def test_a_failing_generator_is_an_environment_error_with_its_tail(repo: Path) -> None:
    _touch_generated(repo)
    code, lines = rs.regen(
        str(repo),
        "main",
        [_entry(["gen/out.txt"], "import sys; print('boom'); sys.exit(3)")],
    )
    assert code == 2
    assert "exited 3" in lines[-1]
    assert "boom" in lines[-1]


def test_a_missing_tool_is_an_environment_error(repo: Path) -> None:
    _touch_generated(repo)
    entry = _entry(["gen/out.txt"], NOOP)
    entry["argv"] = ["definitely-not-a-tool-xyz", "run"]
    code, lines = rs.regen(str(repo), "main", [entry])
    assert code == 2
    assert "tool `definitely-not-a-tool-xyz` not found" in lines[-1]


def test_the_generator_is_launched_by_the_path_which_found(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no shell, Windows only starts `npm` through the full `npm.cmd` path."""
    _touch_generated(repo)
    found = str(repo / "bin" / "npm.CMD")
    launched: list[list[str]] = []
    real_run = subprocess.run
    real_which = rs._tool_argv.which

    def fake_run(args, *rest, **kwargs):
        if args and args[0] == found:
            launched.append(list(args))
            return subprocess.CompletedProcess(args, 0, "", "")
        return real_run(args, *rest, **kwargs)

    monkeypatch.setattr(
        rs._tool_argv, "which", lambda name: found if name == "npm" else real_which(name)
    )
    monkeypatch.setattr(rs.subprocess, "run", fake_run)
    entry = _entry(["gen/out.txt"], NOOP)
    entry["argv"] = ["npm", "--prefix", "website", "run", "gen:ui"]
    code, lines = rs.regen(str(repo), "main", [entry])
    assert code == 0, lines
    assert launched == [[found, "--prefix", "website", "run", "gen:ui"]]


def test_a_generator_in_the_current_directory_is_not_launched(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A same-named file where the script runs must not stand in for PATH's tool.

    Windows searches the current directory for a bare name; POSIX does through a
    relative PATH entry, so ``.`` is put on PATH to reach the same lookup here.
    """
    name = "kc-regen-planted-tool"
    planted = repo / (name + (".exe" if os.name == "nt" else ""))
    planted.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    planted.chmod(0o755)
    real_run = subprocess.run
    launched: list[str] = []

    def fake_run(args, *rest, **kwargs):
        if args and Path(args[0]).name.startswith(name):
            launched.append(str(args[0]))
            return subprocess.CompletedProcess(args, 0, "", "")
        return real_run(args, *rest, **kwargs)

    monkeypatch.setattr(rs.subprocess, "run", fake_run)
    monkeypatch.chdir(repo)
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(empty), os.environ.get("PATH", "")]))
    entry = _entry(["gen/out.txt"], NOOP)
    entry["argv"] = [name, "run"]
    error, changed = rs.run_entry(str(repo), entry)
    assert launched == []
    assert error == f"stub: tool `{name}` not found on PATH"
    assert changed == []


def test_an_entry_whose_generator_is_absent_is_skipped(repo: Path) -> None:
    _touch_generated(repo)
    entry = _entry(["gen/out.txt"], REWRITE, requires=["scripts/not_here.py"])
    code, lines = rs.regen(str(repo), "main", [entry])
    assert code == 0
    assert lines[0] == "skip stub: scripts/not_here.py not in this repository"
    assert (repo / "gen" / "out.txt").read_text(encoding="utf-8") == "branch edit\n"


def test_a_touched_hand_edited_file_prints_a_reminder_and_changes_nothing(repo: Path) -> None:
    _write(repo / "docs" / "feature-map" / "README.md", "row\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "map row")
    code, lines = rs.regen(str(repo), "main", [])
    assert code == 0
    assert any(
        line.startswith("HAND: docs/feature-map/README.md has no generator") for line in lines
    )


def test_missing_base_and_non_repo_are_environment_errors(tmp_path: Path, repo: Path) -> None:
    assert rs.regen(str(repo), "nope", [])[0] == 2
    plain = tmp_path / "plain"
    plain.mkdir()
    assert rs.regen(str(plain), "main", [])[0] == 2


def test_a_remote_ref_as_the_base_names_the_branch_to_pass(repo: Path) -> None:
    """``upstream/main`` from a fork clone: the fetch hint cannot work, the branch name does."""
    _git(repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
    code, lines = rs.regen(str(repo), "upstream/main", [])
    assert code == 2
    assert "pass the branch name instead: main" in lines[0]
    assert "git fetch origin upstream/main" not in lines[0]
    assert "run: git fetch origin release/1" in rs.regen(str(repo), "release/1", [])[1][0]


def _cli(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPT), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_env(),
    )


def test_cli_list_prints_the_table_and_the_uncovered_files(repo: Path) -> None:
    out = _cli(repo, "--list")
    assert out.returncode == 0
    assert "file-length baseline" in out.stdout
    assert "Not covered (no generator; edit by hand):" in out.stdout
    assert "docs/feature-map/README.md" in out.stdout


def test_cli_rejects_an_unknown_flag(repo: Path) -> None:
    assert _cli(repo, "--rewrite-everything").returncode == 2


def test_cli_on_a_repo_without_the_real_generators_does_nothing(repo: Path) -> None:
    out = _cli(repo)
    assert out.returncode == 0
    assert out.stdout.count("skip ") == len(rs.REGEN)


# ------------------------------------------------- the real table, this checkout


@pytest.mark.parametrize("entry", rs.REGEN, ids=lambda e: e["name"])
def test_every_real_entry_names_files_and_a_generator_that_exist(entry: dict) -> None:
    for path in entry["files"] + entry["requires"]:
        assert (ROOT / path).exists(), path
    assert entry["argv"][0] in {"python3", "npm"}


def test_every_real_entry_reruns_on_the_changes_its_generator_reads(tmp_path: Path) -> None:
    by_name = {e["name"]: e for e in rs.REGEN}
    ui = by_name["find_ui index"]
    for path in ("website/src/uiLocations/areas/x.ts", "website/scripts/lib/ui-index.mjs"):
        assert rs.stale_entries([ui], [path], [], str(ROOT)) == [ui]
    assert rs.stale_entries([ui], ["src/kiro_crew/chat.py"], [], str(ROOT)) == []
    # The file-length baseline only shrinks, and it is empty once every file is under the
    # cap, so its row check reads a one-row copy at the same path, in the shape the real
    # file has while a file is still over.
    capped = tmp_path / by_name["file-length baseline"]["files"][0]
    capped.parent.mkdir(parents=True)
    capped.write_text("2001 src/kiro_crew/over_the_cap.py\n", encoding="utf-8")
    for name, root in (("file-length baseline", tmp_path), ("black baseline", ROOT)):
        entry = by_name[name]
        assert entry["listed_in_output"] is True
        listed = sorted(rs.baseline_paths(str(root), entry["files"][0]))
        assert listed, name
        assert rs.stale_entries([entry], [listed[0]], [], str(root)) == [entry]
        assert (
            rs.stale_entries([entry], ["src/kiro_crew/not_in_a_baseline.py"], [], str(root)) == []
        )


def test_a_baseline_entry_is_stale_when_a_changed_path_is_one_of_its_rows(repo: Path) -> None:
    _write(repo / "gen" / "base.txt", "# rows\n12 old/path.py\nold/other.py\n")
    entry = _entry(["gen/base.txt"], NOOP)
    entry["listed_in_output"] = True
    assert rs.stale_entries([entry], ["old/path.py"], [], str(repo)) == [entry]
    assert rs.stale_entries([entry], ["old/other.py"], [], str(repo)) == [entry]
    assert rs.stale_entries([entry], ["new/path.py", "# rows"], [], str(repo)) == []


def test_a_rename_reports_both_paths_so_a_row_for_the_old_one_is_found(repo: Path) -> None:
    _git(repo, "mv", "src.txt", "moved.txt")
    _git(repo, "commit", "-q", "-m", "rename")
    _write(repo / "gen" / "base.txt", "src.txt\n")
    entry = _entry(["gen/base.txt"], "open('gen/base.txt','w').write('pruned\\n')")
    entry["listed_in_output"] = True
    code, _ = rs.regen(str(repo), "main", [entry])
    assert code == 20


def test_the_baseline_generators_accept_the_flag_the_table_passes() -> None:
    for entry in rs.REGEN:
        if entry["argv"][0] != "python3":
            continue
        assert entry["argv"][2] == "--update-baseline"
        assert "--update-baseline" in (ROOT / entry["argv"][1]).read_text(encoding="utf-8")


def test_the_ui_index_generator_is_the_npm_script_that_writes_its_three_files() -> None:
    package = (ROOT / "website" / "package.json").read_text(encoding="utf-8")
    assert '"gen:ui": "node scripts/gen-ui-index.mjs"' in package
    entry = next(e for e in rs.REGEN if e["argv"][-1] == "gen:ui")
    assert entry["argv"] == ["npm", "--prefix", "website", "run", "gen:ui"]
    assert len(entry["files"]) == 3


def test_no_covered_file_is_also_listed_as_uncovered() -> None:
    covered = {f for e in rs.REGEN for f in e["files"]}
    assert not covered & set(rs.NOT_COVERED)


def test_every_uncovered_file_exists_so_the_reminder_names_a_real_path() -> None:
    for path in rs.NOT_COVERED:
        assert (ROOT / path).is_file(), path


def test_the_skill_names_the_script_and_the_reference_it_points_to_exists() -> None:
    skill = skill_text(SKILL)
    assert "`regen_shared.py [base]`" in skill
    assert "references/split-and-regen.md" in skill
    reference = REFERENCE.read_text(encoding="utf-8")
    for entry in rs.REGEN:
        for path in entry["files"]:
            assert path in reference, path
    for path in rs.NOT_COVERED:
        assert path in reference, path
