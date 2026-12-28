"""Build, lay out and quote the commands a prepare-pr script prints for the user to paste.

Stdlib only, and loaded by path (the scripts directory is not a package).
``local_review.py`` prints them in its stale-copy hint, ``resolve_profile.py`` in
its stale-profile refusal, ``push_guard.py`` in its refusals and ``regen_shared.py`` in
its amend hint. ``base_copy_commands`` builds the commands that run the base commit's
copy of a script, ``shell_lines`` lays each command out for the shell it will be pasted
into, the two word helpers quote each word so the pasted line runs as printed, and
``windows_word`` quotes a word printed alone for either Windows shell.
"""

import os
import shlex
import sys
import tempfile
from typing import Optional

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


#: What a double-quoted word may not hold for PowerShell and cmd.exe to both read it as
#: itself: cmd.exe expands ``%`` and ``!`` inside quotes, PowerShell expands ``$`` and
#: a backtick there, and a ``"`` ends the quoting in both.
WINDOWS_DOUBLE_QUOTE_UNSAFE = frozenset('%!$`"')


def windows_word(word: str) -> Optional[str]:
    """``word`` double-quoted so PowerShell and cmd.exe both read it as itself, or None.

    For a word printed alone, such as a path to name back after ``--``, where the
    shell it is pasted into is not known. A non-ASCII word is refused because
    PowerShell reads U+201C to U+201E as double quotes, and a trailing backslash
    because cmd.exe's argument parser and PowerShell read it differently.
    """
    if not word.isascii() or word.endswith("\\") or WINDOWS_DOUBLE_QUOTE_UNSAFE.intersection(word):
        return None
    return '"{}"'.format(word)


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


#: local_review.py's evidence flags, each taking one value; a base copy older than
#: them would refuse a command that passes them.
EVIDENCE_FLAGS = ("--screenshot", "--body-file")


def forwardable(arguments: list[str], script_text: str) -> tuple[list[str], list[str]]:
    """``arguments`` minus each EVIDENCE_FLAGS pair ``script_text`` does not define.

    Returns the arguments to print and the sorted names of the flags left out, so the
    printed command runs on the base copy and the caller can say what it drops.
    """
    kept: list[str] = []
    dropped: set[str] = set()
    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word in EVIDENCE_FLAGS and index + 1 < len(arguments):
            if '"{}"'.format(word) in script_text:
                kept += arguments[index : index + 2]
            else:
                dropped.add(word)
            index += 2
            continue
        kept.append(word)
        index += 1
    return kept, sorted(dropped)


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
