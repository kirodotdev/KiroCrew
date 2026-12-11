"""Build, lay out and quote the commands a prepare-pr script prints for the user to paste.

Stdlib only, and loaded by path (the scripts directory is not a package).
``local_review.py`` prints them in its stale-copy hint, and ``resolve_profile.py`` in
its stale-profile refusal. ``base_copy_commands`` builds the commands that run the base
commit's copy of a script, ``shell_lines`` lays each command out for the shell it will
be pasted into, and the two word helpers quote each word so the pasted line runs as
printed.
"""

import os
import shlex
import sys
import tempfile

#: Where this skill lives in the Kiro Crew repository. The copy that runs is often an
#: installed one outside any checkout, so this is the path a base commit's copy of a
#: script is looked up and run under.
SKILL_REPO_PARTS = ("src", "kiro_crew", "builtin_skills", "kirocrew-dev", "kirocrew-prepare-pr")

#: Every character PowerShell reads as a single quote: the ASCII apostrophe and
#: U+2018 to U+201B. A doubled one stands for itself.
POWERSHELL_SINGLE_QUOTES = frozenset("'\u2018\u2019\u201a\u201b")


def powershell_quoted(word: str) -> str:
    return "'{}'".format("".join(ch * 2 if ch in POWERSHELL_SINGLE_QUOTES else ch for ch in word))


def cmd_quoted(word: str) -> str:
    # A backslash before the closing quote would escape it, so trailing ones are doubled.
    trailing = len(word) - len(word.rstrip("\\"))
    return '"{}{}"'.format(word, "\\" * trailing)


def base_copy_commands(
    worktree: str, base_sha: str, script: str, arguments: list[str]
) -> list[list[str]]:
    """The commands that run this skill's ``script`` from a detached worktree of ``base_sha``.

    Never the checkout's copy, even when it matches the base: it loads its sibling
    scripts and bundled profile from the branch, so the branch would choose its own
    gates and reviewers. A detached worktree of the base supplies all of them from the
    base commit. Its directory is created here, empty, private and unpredictable
    (mkdtemp), because a fixed name under a shared temp dir lets another local user plant
    the code the printed command then runs. ``git worktree add`` accepts an existing
    empty directory, and ``--lock`` keeps a prune off it.
    """
    detached = tempfile.mkdtemp(prefix="kirocrew-prepare-pr-base-")
    copy = os.path.join(detached, *SKILL_REPO_PARTS, "scripts", script)
    return [
        ["git", "-C", worktree, "worktree", "add", "--lock", "--detach", detached, base_sha],
        [sys.executable, copy, *arguments],
        ["git", "-C", worktree, "worktree", "unlock", detached],
        ["git", "-C", worktree, "worktree", "remove", detached],
    ]


def shell_lines(commands: list[list[str]], windows: bool) -> list[str]:
    """Indented lines that run ``commands`` in order, under a label per Windows shell.

    PowerShell reads a line that opens with a quoted path as a string, so its lines
    put the call operator before single-quoted words. cmd.exe gets every word
    double-quoted, and no lines when a word holds ``%`` or ``!``, which it expands
    even inside quotes, or a ``"``, which would end the quoting. The quoting follows
    the launcher hints in ``kiro_prerequisite_status.py``, which these stdlib-only
    scripts cannot import.
    """
    if not windows:
        return ["    " + shlex.join(command) for command in commands]
    lines = ["In PowerShell:"]
    lines += ["    & " + " ".join(map(powershell_quoted, command)) for command in commands]
    if not any(ch in word for command in commands for word in command for ch in '%!"'):
        lines.append("In cmd.exe:")
        lines += ["    " + " ".join(map(cmd_quoted, command)) for command in commands]
    return lines
