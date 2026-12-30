"""No command or script text may hold the reading past its timeout.

The text is the model's. Each case is the worst input found for one pattern or loop,
at the longest length that is still read.
"""

from __future__ import annotations

import time

import pytest

from kiro_crew.approval_reading import analyzer, bounds
from kiro_crew.approval_reading.analyzer import Script, analyze
from kiro_crew.approval_reading.gateway import TIMEOUT_SECS

N = bounds.MAX_SHELL - 100
#: A script file is bounded by its bytes, not by the command's bounds.
SCRIPT_N = 31_900


def fill(head: str, unit: str, tail: str = "", size: int = N) -> str:
    return head + unit * ((size - len(head) - len(tail)) // len(unit)) + tail


CASES = {
    "varpath_quoted": fill('rm "$', "a", '!"'),
    "varpath_short": 'rm "$' + "a" * 101 + '!"',
    "varpath_redirect": 'echo x > "$' + "a" * 101 + '!"',
    "stdin_flag": fill("sudo -", "S", "! bash <<E\nx\nE"),
    "sudo_shell_flag": fill("sudo -", "s", "!"),
    "git_force_flag": fill("git push -", "f", "!"),
    "dry_run": fill("git push -", "n", "!"),
    "valueless": fill("git push --force-with-lease=", "a"),
    "assign": fill("", "a", "! x"),
    "shell_flags": fill("bash -", "e", "! x.sh"),
    "python_flags": fill("python -", "I", "! x.py"),
    "file_name": fill("git checkout a", ".a", "!"),
    "backticks": fill("echo a", "` "),
    "backtick_pairs": fill("echo ", "`a` "),
    "zeros": fill("cat ", "0", "<<E\nx\nE"),
    "wrapper_env": fill("env -", "S", "! x"),
    "plain_redirect": fill("cat >>", "a", "! <<E\nx\nE"),
    "home": fill("cat $HOME/", "a", "!"),
    "tilde": fill("cat ~", "a"),
    "path_flags": fill("rm -", "r", "! x"),
    "words": fill("rm", " a"),
    "steps": fill("ls", ";ls"),
    "steps_cloud": fill("aws s3 ls", ";aws s3 ls"),
    "steps_300_long": ";".join(["aws s3 ls " + "a" * 90] * 29),
    "dollars": fill('rm "', "$a", '!"'),
    "braces": fill('rm "', "${a}", '!"'),
    "subst": fill("echo ", "$(", ""),
    "nested": fill("echo ", "$(echo ", ""),
    "quotes": fill("echo ", "'a' "),
    "backslashes": fill("echo ", "\\", ""),
    "heredocs": fill("cat <<E\n", "a\n", "E\n"),
    "many_heredocs": fill("", "cat <<E\nE\n"),
    "comments": fill("ls\n", "# x\n"),
    "pycode_coding": fill("python - <<E\n", "coding ", "\nE"),
    "pycode_coding2": fill("python - <<E\n#", " ", "coding=!\nE"),
    "pycode_lines": fill("python - <<E\n", "x=1\n", "E"),
    "operators": fill("echo ", "&& ", "x"),
    "pipes": fill("a", "|a"),
    "xargs": fill("xargs ", "xargs ", "rm"),
    "sudo_chain": fill("", "sudo ", "rm x"),
    "redirects": fill("echo", " >a"),
    "redirects_distinct": " ".join(["echo"] + [f">a{i}" for i in range(400)]),
    "varpath_split": fill('rm "', "$aaaaaaaaaa", '!"'),
    "aws_hits": fill("aws s3 rb s3://b", ";aws s3 rb s3://b"),
    "aws_hits_long": ";".join(["aws s3 rb s3://b" + "a" * 90] * 28),
    "aws_one_step": fill("aws s3 ls", " | aws s3 rb s3://b"),
    "find_exec": fill("find . ", "-exec rm {} + "),
    "flags": fill("git push ", "-f "),
    "heredoc_redirects": fill("cat <<E", " >a", "\nx\nE"),
}

SCRIPTS = {
    "shell_varpath": fill('rm "$', "a", '!"\n', size=SCRIPT_N),
    "shell_redirects": fill("echo", " >a", "\n", size=SCRIPT_N),
    "shell_pipes": fill("a", "|a", "\n", size=SCRIPT_N),
    "shell_comments": fill("", "a #\n", size=SCRIPT_N),
    "python_deep": fill("x=", "(", "\n", size=SCRIPT_N),
    "python_attribute": fill("a", ".a", "()\n", size=SCRIPT_N),
    "python_sum": fill("x=1", "+1", "\n", size=SCRIPT_N),
    "python_statements": fill("", "open(1)\n", size=SCRIPT_N),
}


def _spent(command: str, files: dict[str, Script] | None = None) -> float:
    analyzer.rules()
    start = time.process_time()  # flake-ok: CPU time of this process, not wall time
    analyze(command, files)
    return time.process_time() - start  # flake-ok: CPU time, see above


@pytest.mark.parametrize("name", sorted(CASES))
def test_a_hostile_command_is_read_in_time(name: str) -> None:
    command = CASES[name]
    assert len(command) <= analyzer.MAX_COMMAND
    assert _spent(command) < TIMEOUT_SECS  # flake-ok: the bound under test


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_a_hostile_script_is_read_in_time(name: str) -> None:
    path = "x.py" if name.startswith("python") else "x.sh"
    command = f"python {path}" if path.endswith(".py") else f"bash {path}"
    assert (
        _spent(command, {path: Script(SCRIPTS[name])}) < TIMEOUT_SECS
    )  # flake-ok: the bound under test


@pytest.mark.parametrize(
    ("raw", "found"),
    [
        ('"$dir/a-b.txt"', (True, "$dir/a-b.txt")),
        ('"${dir}/x"', (True, "${dir}/x")),
        ("~/a/$b", (False, "~/a/$b")),
        ('"$"', None),
        ('"${a"', None),
        ('"${}"', None),
        ('"a b"', None),
        ('"a', None),
        ('""', None),
        ("$(x)", None),
    ],
)
def test_a_path_with_variables_is_recognised(raw: str, found: tuple[bool, str] | None) -> None:
    assert analyzer._variable_path(raw) == found
