"""resolve_profile.py refuses a bundled Kiro Crew profile that is not the base ref's.

The Kiro Crew markers select ``profiles/kirocrew.json`` beside the running script,
which is usually the installed skill rather than the repository's own file. A copy
that resolves to anything but the base ref's profile, an earlier version above all,
would gate a change with the wrong list and still read all-pass. Each test here builds
a Kiro Crew-shaped repository with a history of that file and points the resolver at
a copy of the profile: outside the repository, the way an installed skill sits
outside the checkout, or the checkout's own.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from git_maintenance_helpers import git_maintenance_off_entries
from skill_script_helpers import load_skill_script

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_REL = "src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr"
PROFILE_REL = SKILL_REL + "/profiles/kirocrew.json"
SCRIPTS_DIR = REPO_ROOT / SKILL_REL / "scripts"
MARKERS = (
    "AUTOSDE.yaml",
    ".github/workflows/codex-review.yml",
    ".github/workflows/claude-review.yml",
)
REFUSED = "the kirocrew-prepare-pr profile beside this script is not the base ref's: "

resolve_profile = load_skill_script("_pp_stale_resolve_profile", SCRIPTS_DIR / "resolve_profile.py")
local_review = load_skill_script("_pp_stale_local_review", SCRIPTS_DIR / "local_review.py")


def _profile(*gates: str, setup: tuple[str, ...] = ("setup-a",), reviewers: tuple = ()) -> str:
    raw = {
        "base_branch": "main",
        "single_commit": True,
        "setup": list(setup),
        "gates": list(gates),
        "reviewers": list(reviewers),
    }
    return json.dumps(raw, indent=2) + "\n"


# The file's history on the base ref, oldest first. The tip is the base ref's copy.
FIRST = _profile("gate-a", "gate-b")
SECOND = _profile("gate-a", "gate-b", "gate-c")
THIRD = _profile("gate-a", "gate-b", "gate-c2", setup=())
TIP = _profile("gate-a", "gate-b", "gate-c2")


@pytest.fixture
def git_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Keep the operator's git settings out of the fixture's git and the script's own."""
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TEMPLATE_DIR", "")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    env = dict(os.environ)
    env.update(git_maintenance_off_entries(env))
    return env


@pytest.fixture(autouse=True)
def refusal_temp_dir(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Path:
    """A refusal creates its detached worktree's directory; keep it inside tmp_path."""
    temp = tmp_path / "temp"
    temp.mkdir()
    _floor_monkeypatch.setattr(tempfile, "tempdir", str(temp))
    return temp


def _git(cwd: Path, env: dict[str, str], *args: str) -> str:
    done = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return done.stdout.strip()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _repo(root: Path, env: dict[str, str], *versions: str) -> Path:
    """A Kiro Crew-shaped repository on ``main`` whose profile held ``versions`` in turn."""
    repo = root / "repo"
    repo.mkdir()
    _git(repo, env, "init", "-q", "-b", "main")
    _git(repo, env, "config", "user.email", "test@example.invalid")
    _git(repo, env, "config", "user.name", "Test")
    for marker in MARKERS:
        _write(repo / marker, "name: marker\n")
    _git(repo, env, "add", "-A")
    _git(repo, env, "commit", "-q", "-m", "markers")
    for version in versions:
        _write(repo / PROFILE_REL, version)
        _git(repo, env, "add", "-A")
        _git(repo, env, "commit", "-q", "-m", "profile")
    return repo


@pytest.fixture
def repo(tmp_path: Path, git_env: dict[str, str]) -> Path:
    return _repo(tmp_path, git_env, FIRST, SECOND, THIRD, TIP)


def _run_with(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> Path:
    """Make ``text`` the profile beside the running script, in a copy outside the repo."""
    profiles = tmp_path / "installed" / "kirocrew-prepare-pr" / "profiles"
    _write(profiles / "kirocrew.json", text)
    monkeypatch.setattr(resolve_profile, "PROFILES_DIR", str(profiles))
    return profiles / "kirocrew.json"


def _run_the_checkouts_copy(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(resolve_profile, "PROFILES_DIR", str((repo / PROFILE_REL).parent))


def _refusal(repo: Path, base_ref: str = "main") -> str:
    with pytest.raises(RuntimeError) as refused:
        resolve_profile.resolve(str(repo), base_ref=base_ref)
    return str(refused.value)


def _printed_commands(text: str) -> list[list[str]]:
    """The first four printed commands as words. On Windows they are PowerShell's, each
    word single-quoted after the ``&`` call operator, which shlex splits the same way."""
    lines = [line[4:].removeprefix("& ") for line in text.splitlines() if line.startswith("    ")]
    return [shlex.split(line) for line in lines[:4]]


def test_a_copy_identical_to_the_base_refs_resolves(repo, tmp_path, monkeypatch):
    _run_with(tmp_path, monkeypatch, TIP)

    resolved = resolve_profile.resolve(str(repo), base_ref="main")

    assert resolved["source"] == "kirocrew"
    assert resolved["gates"] == ["gate-a", "gate-b", "gate-c2"]
    assert resolved["setup"] == ["setup-a"]


def test_an_earlier_version_with_fewer_gates_is_refused(repo, tmp_path, monkeypatch):
    running = _run_with(tmp_path, monkeypatch, FIRST)

    message = _refusal(repo)

    assert message.startswith(REFUSED + "it differs in gates.\n")
    assert "{} (2 gates)".format(running) in message
    assert "main:{} (3 gates)".format(PROFILE_REL) in message


def test_an_earlier_version_with_as_many_gates_is_refused(repo, tmp_path, monkeypatch):
    _run_with(tmp_path, monkeypatch, SECOND)

    assert _refusal(repo).startswith(REFUSED + "it differs in gates.\n")


def test_an_earlier_version_that_differs_only_in_setup_names_setup(repo, tmp_path, monkeypatch):
    running = _run_with(tmp_path, monkeypatch, THIRD)

    message = _refusal(repo)

    assert message.startswith(REFUSED + "it differs in setup.\n")
    assert "{} (3 gates)".format(running) in message


def test_a_copy_no_commit_held_with_fewer_gates_is_refused(repo, tmp_path, monkeypatch):
    _run_with(tmp_path, monkeypatch, _profile("gate-a"))

    assert _refusal(repo).startswith(REFUSED + "it differs in gates.\n")


def test_a_copy_no_commit_held_one_gate_short_is_refused(repo, tmp_path, monkeypatch):
    running = _run_with(tmp_path, monkeypatch, _profile("gate-a", "gate-c2"))

    message = _refusal(repo)

    assert message.startswith(REFUSED + "it differs in gates.\n")
    assert "{} (2 gates)".format(running) in message


def test_a_copy_no_commit_held_with_as_many_gates_is_refused(repo, tmp_path, monkeypatch):
    _run_with(tmp_path, monkeypatch, _profile("gate-a", "gate-b", "gate-x"))

    assert _refusal(repo).startswith(REFUSED + "it differs in gates.\n")


def test_a_copy_no_commit_held_with_other_reviewers_names_reviewers(repo, tmp_path, monkeypatch):
    lane = {"name": "lane", "contract": ".github/workflows/lane.yml"}
    _run_with(tmp_path, monkeypatch, _profile("gate-a", "gate-b", "gate-c2", reviewers=(lane,)))

    assert _refusal(repo).startswith(REFUSED + "it differs in reviewers.\n")


def test_a_copy_no_commit_held_with_more_gates_is_refused(repo, tmp_path, monkeypatch):
    _run_with(tmp_path, monkeypatch, _profile("gate-a", "gate-b", "gate-c2", "gate-d"))

    assert _refusal(repo).startswith(REFUSED + "it differs in gates.\n")


def test_the_worktrees_own_copy_at_the_base_resolves(repo, monkeypatch):
    _run_the_checkouts_copy(repo, monkeypatch)

    resolved = resolve_profile.resolve(str(repo), base_ref="main")

    assert resolved["gates"] == ["gate-a", "gate-b", "gate-c2"]


def test_a_worktree_not_rebased_is_told_to_rebase(tmp_path, git_env, monkeypatch):
    repo = _repo(tmp_path, git_env, FIRST, SECOND, THIRD)
    _git(repo, git_env, "branch", "feature")
    _write(repo / PROFILE_REL, TIP)
    _git(repo, git_env, "commit", "-q", "-am", "profile")
    _git(repo, git_env, "checkout", "-q", "feature")
    _run_the_checkouts_copy(repo, monkeypatch)

    message = _refusal(repo)

    assert message.startswith(REFUSED + "it differs in setup.\n")
    assert "\nRebase onto main first if this branch is behind it, then run" in message


@pytest.mark.parametrize("committed", [False, True], ids=["uncommitted", "committed"])
def test_a_branch_edit_of_the_worktrees_own_copy_is_refused(repo, git_env, monkeypatch, committed):
    _git(repo, git_env, "checkout", "-q", "-b", "feature")
    _write(repo / PROFILE_REL, _profile("gate-a", "gate-b", "gate-c2", "gate-d"))
    if committed:
        _git(repo, git_env, "commit", "-q", "-am", "the branch adds a gate")
    _run_the_checkouts_copy(repo, monkeypatch)

    assert _refusal(repo).startswith(REFUSED + "it differs in gates.\n")


def test_a_crlf_copy_of_the_base_refs_resolves(repo, tmp_path, monkeypatch):
    running = _run_with(tmp_path, monkeypatch, TIP)
    running.write_bytes(TIP.replace("\n", "\r\n").encode("utf-8"))

    resolved = resolve_profile.resolve(str(repo), base_ref="main")

    assert resolved["gates"] == ["gate-a", "gate-b", "gate-c2"]


def test_a_crlf_copy_of_an_earlier_version_is_refused(repo, tmp_path, monkeypatch):
    running = _run_with(tmp_path, monkeypatch, SECOND)
    running.write_bytes(SECOND.replace("\n", "\r\n").encode("utf-8"))

    assert _refusal(repo).startswith(REFUSED + "it differs in gates.\n")


def test_a_shallow_clone_still_refuses_an_earlier_version(repo, tmp_path, git_env, monkeypatch):
    clone = tmp_path / "shallow"
    _git(tmp_path, git_env, "clone", "-q", "--depth", "1", repo.as_uri(), str(clone))
    assert _git(clone, git_env, "rev-parse", "--is-shallow-repository") == "true"
    _run_with(tmp_path, monkeypatch, SECOND)

    message = _refusal(clone, base_ref="refs/remotes/origin/main")

    assert message.startswith(REFUSED + "it differs in gates.\n")


def _failing_git(monkeypatch: pytest.MonkeyPatch, fails) -> None:
    real_git = resolve_profile._git

    def git(root, *args, **kwargs):
        if fails(args):
            return 128, "", "fatal: the object could not be read"
        return real_git(root, *args, **kwargs)

    monkeypatch.setattr(resolve_profile, "_git", git)


def test_an_unreadable_base_copy_is_refused(repo, tmp_path, monkeypatch):
    _run_with(tmp_path, monkeypatch, _profile("gate-a"))
    # Any read of the profile blob fails: `git show <ref>:<path>` and `git cat-file blob`.
    _failing_git(
        monkeypatch, lambda args: args[:1] == ("show",) or args[:2] == ("cat-file", "blob")
    )

    message = _refusal(repo)

    assert message == "cannot read main:{} to compare the profile with it".format(PROFILE_REL)


def test_a_base_listing_that_fails_is_refused(repo, tmp_path, monkeypatch):
    _run_with(tmp_path, monkeypatch, _profile("gate-a"))
    pinned = "main:" + PROFILE_REL
    # Any lookup of the profile's entry fails: `git ls-tree` (after its `-c` output pins)
    # and `git rev-parse <ref>:<path>`.
    _failing_git(monkeypatch, lambda args: "ls-tree" in args or args[-1:] == (pinned,))

    message = _refusal(repo)

    assert message == "cannot list {} to compare the profile with it".format(pinned)


def test_a_base_ref_without_the_profile_resolves(tmp_path, git_env, monkeypatch):
    bare = _repo(tmp_path, git_env)
    _run_with(tmp_path, monkeypatch, FIRST)

    resolved = resolve_profile.resolve(str(bare), base_ref="main")

    assert resolved["gates"] == ["gate-a", "gate-b"]


def test_the_cli_exits_2_with_the_refusal(repo, tmp_path, monkeypatch, capsys):
    running = _run_with(tmp_path, monkeypatch, FIRST)

    assert resolve_profile.main(["resolve_profile.py", str(repo), "main"]) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("ERROR: " + REFUSED + "it differs in gates.\n")
    assert str(running) in captured.err
    assert "main:{}".format(PROFILE_REL) in captured.err


def test_the_refusal_names_the_base_commits_copy(
    repo, tmp_path, git_env, monkeypatch, refusal_temp_dir
):
    _run_with(tmp_path, monkeypatch, FIRST)
    base_sha = _git(repo, git_env, "rev-parse", "main")

    message = _refusal(repo)

    add, run, unlock, remove = _printed_commands(message)
    detached = add[-2]
    assert add == [
        "git",
        "-C",
        str(repo),
        "worktree",
        "add",
        "--lock",
        "--detach",
        detached,
        base_sha,
    ]
    script = os.path.join(detached, *SKILL_REL.split("/"), "scripts", "resolve_profile.py")
    assert run == [sys.executable, script, str(repo), "main"]
    assert unlock == ["git", "-C", str(repo), "worktree", "unlock", detached]
    assert remove == ["git", "-C", str(repo), "worktree", "remove", detached]
    # Created empty and private, in the temp dir, for `git worktree add` to fill.
    assert Path(detached).parent == refusal_temp_dir
    assert list(Path(detached).iterdir()) == []
    assert str(repo / SKILL_REL) not in message


def test_the_windows_refusal_leads_with_powershell_lines(repo, tmp_path, monkeypatch):
    _run_with(tmp_path, monkeypatch, FIRST)
    # os.name is process-wide, so it is restored before pytest reports anything.
    with monkeypatch.context() as windows:
        windows.setattr(resolve_profile.os, "name", "nt")
        # The faked os.name would make the runner look up git.EXE and friends,
        # which this host does not have; git is still the host's own.
        windows.setattr(resolve_profile._tool_argv, "which", lambda name: shutil.which(name))
        windows.setattr(resolve_profile.sys, "executable", r"C:\Py 3\python.exe")
        lines = _refusal(repo).splitlines()

    assert lines[4] == "In PowerShell:"
    assert lines[6].startswith(r"    & 'C:\Py 3\python.exe' "), lines[6]
    assert "In cmd.exe:" in lines[7:]


@pytest.mark.parametrize(
    "models",
    [
        ["--served-models", "unused"],
        ["--model-inherited"],
        ["--served-models", "unused", "--lane-model", "gpt=a-weaker-model"],
    ],
    ids=["served", "inherited", "lane"],
)
def test_local_review_refuses_the_same_copy(repo, tmp_path, monkeypatch, capsys, models):
    _run_with(tmp_path, monkeypatch, FIRST)
    real_sibling = local_review._load_sibling

    def sibling(module_name, filename):
        if filename == "resolve_profile.py":
            return resolve_profile
        return real_sibling(module_name, filename)

    monkeypatch.setattr(local_review, "_load_sibling", sibling)
    out_dir, stage_dir = str(tmp_path / "out"), str(tmp_path / "stage")
    argv = ["--worktree", str(repo), "--base", "main", *models, "--json"]
    argv += ["--out-dir", out_dir, "--stage-dir", stage_dir]

    assert local_review.main(argv) == local_review.EXIT_ENV

    err = capsys.readouterr().err
    assert REFUSED + "it differs in gates.\n" in err
    run = _printed_commands(err)[1]
    assert run[1].endswith(os.path.join("scripts", "local_review.py")), run
    # The rerun repeats every option this run was given: a dropped model choice would
    # send it back to kiro-cli's model list or a lane's pin, a dropped --json or
    # directory to other output.
    assert run[2:] == [
        "--worktree",
        str(repo),
        "--base",
        "main",
        "--out-dir",
        out_dir,
        "--stage-dir",
        stage_dir,
        "--json",
        *models,
    ]
    assert not (tmp_path / "out").exists()
