"""The Git tab notices a repository a shell call enters in a subshell or after git's options.

``git_repo_touches`` reads a shell call's command for the directories it works
in: a ``cd <dir>`` / ``pushd <dir>`` that starts a command, and ``git -C <dir>``.
An agent told to keep its working directory runs ``(cd <repo> && make)``, and
``git --no-pager -C <repo> log`` is the same ``git -C`` with a global option
first. The executed-call cases run through the runner's seam
(``note_tool_call`` then a successful ``finish_tool_call``) in a real
repository; the table pins what each nearby spelling yields.
"""

from __future__ import annotations

import os
import subprocess

import pytest
from git_maintenance_helpers import git_maintenance_off_entries

from kiro_crew.dashboard import git_repo_touches as touches
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until


@pytest.fixture(autouse=True)
def ceiling_at_tmp_path(tmp_path, _floor_monkeypatch) -> None:
    """Keep every upward walk inside the test's tree."""
    _floor_monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


def _init_repo(root) -> str:
    root.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    env.update(git_maintenance_off_entries(env))
    subprocess.run(
        ["git", "init", "-q"],
        cwd=root,
        check=True,
        capture_output=True,
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return os.path.realpath(root)


async def _executed(command: str) -> _ChatSlot:
    slot = _ChatSlot("command-forms")
    slot.project = ""
    touches.note_tool_call(slot, {"command": command}, tool_call_id="call-1", is_shell=True)
    touches.finish_tool_call(slot, "call-1", executed=True)
    task = slot._git_repo_walk_task
    if task is not None:
        await await_until(task, what="the slot's repo walker draining")
    return slot


@pytest.mark.parametrize(
    "command",
    [
        "(cd '{repo}' && git commit -am wip)",
        "{{ cd '{repo}' && make test; }}",
        "x=$(cd '{repo}' && pwd)",
        "git --no-pager -C '{repo}' log --oneline -5",
        "git -c color.ui=never -C '{repo}' status",
        # Controls main already notices, so the forms above are compared with
        # what the module means to catch.
        "cd '{repo}' && git commit -am wip",
        "git -C '{repo}' log --oneline -5",
    ],
)
@pytest.mark.asyncio
async def test_an_executed_shell_call_records_the_repository_it_worked_in(tmp_path, command):
    repo = _init_repo(tmp_path / "work" / "repo")
    slot = await _executed(command.format(repo=repo))
    assert slot._git_repos == [repo]
    assert slot._git_repos_incomplete is False


@pytest.mark.asyncio
async def test_a_subshell_cd_into_a_sensitive_path_is_still_not_listed(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path / "work" / "secret")
    monkeypatch.setattr(touches, "is_sensitive_canonical_path", lambda p: p == repo)
    slot = await _executed(f"(cd '{repo}' && git status)")
    assert slot._git_repos == []


@pytest.mark.parametrize(
    ("command", "dirs"),
    [
        # Forms this change adds.
        ("(cd /r/a && make)", ["/r/a"]),
        ("{ cd /r/a && make; }", ["/r/a"]),
        ("x=$(cd /r/a && pwd)", ["/r/a"]),
        ("git --no-pager -C /r/a log", ["/r/a"]),
        ("git -c core.pager=cat -C /r/a log", ["/r/a"]),
        ("git --git-dir=/x -C /r/a status", ["/r/a"]),
        ("git -P -C /r/a log", ["/r/a"]),
        # Forms main notices, unchanged.
        ("cd /r/a && make", ["/r/a"]),
        ("sudo -u x git -C /r/a status", ["/r/a"]),
        ("git -C /r/a -C sub status", ["/r/a"]),
        ('cd "/r/my repo" && ls', ["/r/my repo"]),
        ("cd '/r/a' && ls", ["/r/a"]),
        ("pushd /r/a", ["/r/a"]),
        ("cd /r/a 2>/dev/null && ls", ["/r/a"]),
        # Text that only names a path, and words that only end in ``cd``.
        ("echo cd /r/no", []),
        ("git log -C /r/no", []),
        ("git commit -m x -C /r/no", []),
        ("git --no-pager log -C /r/no", []),
        ("abcd /x", []),
        ("x;abcd /x", []),
        ("(abcd /x)", []),
        ("{cd /x", []),
        ('echo "(cd /r/no)"', []),
        ("a=(cd /r/no)", []),
        ("echo '{ cd /r/no; }'", []),
        # Rarer forms left as they are. A bare ``-c <key>`` is valid git, but
        # an ``=``-less value would make the option run quadratic to match.
        ("git -c core.bare -C /r/no status", []),
        ("cd -- /r/a", []),
        ("cd -P /r/a", []),
        ("if cd /r/a; then ls; fi", []),
        ("time cd /r/a", []),
        ("env FOO=1 cd /r/a", []),
        # Only absolute or ``~`` paths count.
        ("cd $HOME/r", []),
        ("(cd src && ls)", []),
    ],
)
def test_command_forms_yield_the_directories_they_enter(command, dirs):
    assert touches.touch_candidates({"command": command}, is_shell=True) == dirs


@pytest.mark.parametrize(
    "command",
    [
        "git " + "--no-pager " * 5900,
        "git -c x " * 7000,
        "(" * 60000,
        "{ " * 30000,
        "git " * 15000,
        "git -c " * 9000,
        "(cd (" * 12000,
    ],
    ids=["long-options", "config-pairs", "parens", "braces", "gits", "bare-config", "nested-cd"],
)
def test_adversarial_runs_inside_the_command_bound_find_nothing(command):
    """Inputs built to make the wider patterns backtrack still answer, and
    answer nothing. The cost of each was measured, not timed here."""
    assert len(command) <= touches._MAX_COMMAND_CHARS
    assert touches._command_dirs(command) == []
