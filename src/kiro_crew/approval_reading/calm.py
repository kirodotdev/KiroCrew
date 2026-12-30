"""Whether a line that says "only looks" or "nothing changes" may be said at all.

Such a line appears only for a command with a row in ``exact``, in a line where
every other part is known too: a listed command, a plain reader of its pipe, or
one of the few words below that change nothing. One part that is none of these,
and no command of the line gets a calm line.
"""

from __future__ import annotations

import re
from typing import Sequence

from kiro_crew.security.shell_commands import ShellCommand, ShellWord

from .exact import listed
from .steps import _as_written_word, _value

_BEFORE = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{"})
_CLOSERS = frozenset({"}", "done", "fi", "esac"})
#: A redirect that reads nothing and writes to no file.
_HARMLESS = re.compile(r"[012]?>&[012]|(?:[012]|&)?>>?/dev/null|0?</dev/null")
#: Programs that only print what they read, with every option that keeps them so.
_READERS = {
    "cat": r"-[AbeEnstTuv]+",
    "head": r"-[qv]+|-\d+|-[nc]-?\d*|\d+",
    "tail": r"-[qvfF]+|-\d+|-[nc]\+?\d*|\+?\d+",
    "grep": r"-[ivnEFGPwxcoHhlLqsarRI]+|-[ABCm]\d*|-e|--color(?:=\w+)?|--line-buffered",
    "wc": r"-[lwcmL]+",
    "sort": r"-[nrukbfhVdgM]+",
    "uniq": r"-[cdui]+",
    "cut": r"-[dfcb].*|-s|--complement",
    "tr": r"-[cdsC]+",
    "jq": r"-[rcesSMnRj]+",
}
#: Variables that only choose an account or a language, or hold a count or a job id.
_SAFE_NAMES = frozenset(
    {"AWS_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION", "GH_TOKEN", "GH_REPO", "GH_HOST",
     "GITHUB_TOKEN", "LC_ALL", "LANG", "NO_COLOR", "PID", "pid", "rc", "status", "count",
     "i", "j", "n", "x"}
)  # fmt: skip


def safe_variable(name: str) -> bool:
    """Whether setting *name* leaves a command doing what it did."""
    return name in _SAFE_NAMES


#: A word before the program that changes neither the program nor its words.
_PLAIN_BEFORE = _BEFORE | {"sudo", "time", "command", "nice", "builtin"}


def _run(command: ShellCommand) -> list[ShellWord]:
    """The program of *command* and its words, past the words that only hand it on."""
    words = list(command.argv)
    timed = False
    while words:
        raw = words[0].raw
        name, eq, _ = raw.partition("=")
        if raw == "timeout":
            timed = True
        elif timed and re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", raw):
            timed = False
        elif not (
            raw in _PLAIN_BEFORE
            or (eq and name.isidentifier() and safe_variable(name) and _value(words[0]) is not None)
        ):
            break
        words.pop(0)
    return words


def look_of(command: ShellCommand) -> str:
    """The calm sentence *command* has a row for, or ""."""
    return listed(_run(command))


def _argv(command: ShellCommand) -> list[str]:
    words = [w.raw for w in command.argv]
    while words and words[0] in _BEFORE:
        words.pop(0)
    return words


def _redirects_harmless(command: ShellCommand) -> bool:
    return all(
        _HARMLESS.fullmatch(op.raw + (target.raw if target else ""))
        for op, target in command.redirects
    )


def _plain_reader(command: ShellCommand) -> bool:
    words = list(command.argv)
    if not words or not _redirects_harmless(command):
        return False
    options = _READERS.get(words[0].raw)
    if options is None:
        return False
    operands = 0
    for word in words[1:]:
        value = _value(word)
        if value is None:
            return False
        if value.startswith("-") and value != "-":
            if not re.fullmatch(options, value):
                return False
        # A pattern or braces may become two names.
        elif words[0].raw == "uniq" and not _as_written_word(word):
            return False
        else:
            operands += 1
    # A second name given to ``uniq`` is the file it writes.
    return words[0].raw != "uniq" or operands <= 1


def place_of(command: ShellCommand) -> tuple[int, int]:
    """Where *command* stands in its text: the same for every reading of it."""
    return (command.steps[0].start, command.steps[-1].end) if command.steps else (-1, -1)


def _still(command: ShellCommand) -> bool:
    """Whether *command* is one of the words that change nothing a later command does."""
    words = _argv(command)
    if not words or (len(words) == 1 and words[0] in _CLOSERS):
        return True
    # A number or the last job's id: a value that can add no option to a later command.
    pairs = [w.partition("=") for w in words]
    if all(safe_variable(n) and (v == "$!" or v.isdigit()) for n, _, v in pairs):
        return True
    if words[0] == "for":
        counted = words[2:3] == ["in"] and all(w.isdigit() for w in words[3:])
        return counted and safe_variable(words[1])
    if words[0] == "cd":
        return len(words) == 2 and _value(command.argv[-1]) is not None
    return words[:3] == ["git", "config", "--get"] and len(words) == 4


def calm_commands(top: Sequence[ShellCommand]) -> frozenset[tuple[int, int]]:
    """Where each command of *top* stands that may be given a calm line."""
    found = set()
    piped = False
    for command in top:
        # A subshell, a substitution or a function body holds words no row covers.
        if command.separator in ("(", ")", "`") or not _redirects_harmless(command):
            return frozenset()
        if look_of(command):
            found.add(place_of(command))
        elif not (
            _plain_reader(command) or (not piped and command.separator != "|" and _still(command))
        ):
            return frozenset()
        piped = command.separator in ("|", "|&")
    return frozenset(found)
