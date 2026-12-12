"""A path in a command Kiro Crew shows a person, or hands an agent to run, stays one word.

Each command below is pasted as written. Unquoted, a folder named ``my (copy)`` is a
bash syntax error and a space splits the path in two, so every path in such a command
goes through :func:`kiro_crew.shell_quoting.shell_quoted`.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from pathlib import Path, PurePosixPath

import pytest
from test_dev_fleet_release_worktree import _FakeGit, _install, _set_agent_tier

from kiro_crew import constants, platform_compat
from kiro_crew.apps.builtins.auto_improvement.profiles.github_repo import profile
from kiro_crew.apps.builtins.dev_fleet import release_worktree, repository
from kiro_crew.platform import bootstrap
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout

#: A folder name holding each character a shell reads as syntax or a word break here.
_AWKWARD = "my (copy) $HOME's +x"

posix_shell = pytest.mark.skipif(sys.platform == "win32", reason="bash parses the command")


def _shell_quoted(path: str | os.PathLike[str]) -> str:
    from kiro_crew.shell_quoting import shell_quoted

    return shell_quoted(path)


def _backticked(text: str, holding: str) -> str:
    """The one backticked command in *text* that holds *holding*."""
    (command,) = [span for span in re.findall(r"`([^`]*)`", text) if holding in span]
    return command


def _assert_one_word(command: str, path: str) -> None:
    try:
        words = shlex.split(command)
    except ValueError as unparsed:
        pytest.fail(f"{command!r} does not split into words: {unparsed}")
    assert path in words, command
    parsed = subprocess.run(
        ["bash", "-n", "-c", command],
        capture_output=True,
        timeout=default_timeout(),
        stdin=subprocess.DEVNULL,
        **UTF8_TEXT,
    )
    assert parsed.returncode == 0, parsed.stderr


@pytest.fixture(autouse=True)
def _default_agent_tier(_floor_monkeypatch):
    _set_agent_tier(_floor_monkeypatch, "standard")


@pytest.fixture
def awkward_repo(tmp_path: Path, monkeypatch) -> str:
    checkout = tmp_path / _AWKWARD / "checkout"
    checkout.mkdir(parents=True)
    monkeypatch.setattr(repository, "_repo", lambda: str(checkout))

    async def _remote() -> str:
        return "origin"

    monkeypatch.setattr(repository, "_upstream_remote", _remote)
    return str(checkout)


@pytest.mark.parametrize("path", [_AWKWARD, f"/x/{_AWKWARD}/y", "/plain/path"])
def test_a_quoted_path_reads_back_as_one_word_on_posix(monkeypatch, path: str) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert shlex.split(_shell_quoted(path)) == [path]


def test_a_plain_path_is_left_bare_whether_it_is_a_str_or_a_path(monkeypatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    plain = "/plain/path"
    assert _shell_quoted(plain) == _shell_quoted(PurePosixPath(plain)) == plain


def test_a_quoted_path_takes_windows_quoting_on_windows(monkeypatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert _shell_quoted("C:\\Program Files\\kiro-cli.exe") == '"C:\\Program Files\\kiro-cli.exe"'
    assert _shell_quoted("C:\\tools\\kiro-cli.exe") == "C:\\tools\\kiro-cli.exe"
    assert _shell_quoted("C:\\a(1)\\repo") == "C:\\a(1)\\repo"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("C:\\Users\\a\u3000b\\ops.json", '"C:\\Users\\a\u3000b\\ops.json"'),
        ("C:\\Users\\a\u00a0b\\ops.json", '"C:\\Users\\a\u00a0b\\ops.json"'),
        ("C:\\Users\\a\u3000b\\", '"C:\\Users\\a\u3000b\\\\"'),
    ],
    ids=["ideographic-space", "no-break-space", "closing-backslash"],
)
def test_a_windows_path_holding_a_non_ascii_space_is_quoted_too(
    monkeypatch, path: str, expected: str
) -> None:
    """PowerShell ends a bare word at any Unicode space, not only the two list2cmdline sees."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert _shell_quoted(path) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("C:\\R&D\\repo", '"C:\\R&D\\repo"'),
        ("C:\\x;y\\repo", '"C:\\x;y\\repo"'),
        ("C:\\O'Brien\\repo", '"C:\\O\'Brien\\repo"'),
        ("C:\\O\u2019Brien\\repo", '"C:\\O\u2019Brien\\repo"'),
        ("C:\\O\u2018Brien\\repo", '"C:\\O\u2018Brien\\repo"'),
        ("C:\\R&D\\", '"C:\\R&D\\\\"'),
    ],
    ids=[
        "ampersand",
        "semicolon",
        "apostrophe",
        "right-single-quote",
        "left-single-quote",
        "closing-backslash",
    ],
)
def test_a_windows_path_holding_a_shell_operator_is_quoted_too(
    monkeypatch, path: str, expected: str
) -> None:
    """cmd or PowerShell reads a bare ``&``, ``;`` or ``'`` (or a typographic ``'``) as syntax."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert _shell_quoted(path) == expected


@posix_shell
def test_the_agent_test_hint_runs_from_a_worktree_with_awkward_folder_names(tmp_path) -> None:
    worktree = tmp_path / _AWKWARD / "repo"
    worktree.mkdir(parents=True)
    hint = profile.PytestBugRunner().agent_test_hint(worktree)
    command = hint.replace("<test_path>", "tests/test_x.py")
    _assert_one_word(command, str(worktree))
    assert sys.executable in shlex.split(command)


@posix_shell
def test_the_left_tree_note_names_the_tree_as_one_word(tmp_path) -> None:
    dest = str(tmp_path / _AWKWARD / "release-channel-stable")
    note = release_worktree._left_note(dest)
    _assert_one_word(_backticked(note, "git worktree remove"), dest)


@posix_shell
@pytest.mark.asyncio
async def test_the_timeout_remedy_names_the_tree_as_one_word(awkward_repo, monkeypatch) -> None:
    fake = _FakeGit(
        add_exc=subprocess.TimeoutExpired(cmd="git worktree add", timeout=FALLBACK_TIMEOUT_SECS)
    )
    _install(monkeypatch, fake)
    got = await release_worktree.create_release_worktree()
    dest = release_worktree.worktree_path(awkward_repo)
    assert got["code"] == "git_failed"
    _assert_one_word(_backticked(got["error"], "git worktree remove"), dest)


@posix_shell
@pytest.mark.asyncio
async def test_the_unlock_remedy_names_a_locked_record_as_one_word(
    awkward_repo, monkeypatch
) -> None:
    dest = release_worktree.worktree_path(awkward_repo)
    _install(monkeypatch, _FakeGit(worktrees=(dest,), locked=(dest,)))
    got = await release_worktree.create_release_worktree()
    assert got["code"] == "name_taken"
    _assert_one_word(_backticked(got["error"], "git worktree unlock"), dest)


@posix_shell
def test_the_old_glibc_note_names_the_node_script_as_one_word(tmp_path, monkeypatch) -> None:
    script = tmp_path / _AWKWARD / "ensure-node.sh"
    monkeypatch.setattr(constants, "_host_glibc_version", lambda: (2, 17))
    monkeypatch.setattr(constants.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr("kiro_crew.env._ensure_node_script", lambda: script)
    message = constants.node_too_old_message((17, 9, 1))
    _assert_one_word(_backticked(message, "bash "), str(script))


@posix_shell
@pytest.mark.parametrize("start", [False, True])
def test_a_probe_reason_names_kiro_cli_as_one_word(tmp_path, monkeypatch, start: bool) -> None:
    binary = str(tmp_path / _AWKWARD / "kiro-cli")
    monkeypatch.setattr("kiro_crew.agent_sdk.drivers.acp.kiro_cli_spawn_binary", lambda: binary)
    reasons = [bootstrap._unknown_verdict_reason(start=start), bootstrap._gap_reason("no v3")]
    for reason in reasons:
        _assert_one_word(_backticked(reason, " acp "), binary)
