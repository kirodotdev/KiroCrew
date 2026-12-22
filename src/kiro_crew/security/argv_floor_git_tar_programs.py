"""Which programs a command line can run as git, tar or an ssh-family program.

The git/tar self-target floor (``argv_floor_git_tar``) reads a line twice, lowered and
as typed, and refuses it when the two readings split it into different payload frames
and the line carries a self-dial signal.  When only the payload walk's reading of an
``||`` list as a pipe splits them, the floor counts the line itself only when
``_runs_git_tar_unseen`` says the line could run git, tar or an ssh-family program
other than a git command that opens no transport.  The verb test (``_git_tar_verbs``)
and the word cut (``_FRAME_VERB_WORD_RE``) that read and the floor's frame test share
live here too.

``kiro_crew.security.argv_floor`` serves every name defined here, and a patch through
it reaches this module (:mod:`kiro_crew._facade_mirror`).
"""

from __future__ import annotations

import re

from . import shell_normalizer as _shell_normalizer
from .argv_floor_git_grammar import _git_may_dial, _git_verb_at
from .argv_floor_git_tar_parallel import _unmasked
from .argv_floor_self import _SELF_FLOOR_QUOTE_JUNK_RE
from .argv_floor_ssh_gate import _SSH_FAMILY_VERBS, _gate_words, _glob_can_name_ssh_verb
from .shell_normalizer import _glob_could_expand_to, _shell_join_continuations

#: A word, cut at anything not a path or glob character, that could name git/tar. A match
#: starts only where such a run starts, so a long run naming neither costs one scan.
_FRAME_VERB_WORD_RE = re.compile(
    r"(?<![a-z0-9_./*?\[\]+-])[a-z0-9_./*?\[\]+-]*(?:git|tar|[*?\[])[a-z0-9_./*?\[\]+-]*"
)


def _git_tar_verbs(word: str) -> "tuple[bool, bool]":
    """Whether program *word* runs ``git`` and ``tar`` (``gtar`` is GNU tar); a glob
    (``g*t``) is read as every verb it CAN name, as the self floor reads ``pkill``."""
    verb = _unmasked(_shell_normalizer._program_basename(word)).removesuffix(".exe")
    return (
        verb == "git" or _glob_could_expand_to(verb, ("git",)),
        verb in ("tar", "gtar") or _glob_could_expand_to(verb, ("tar", "gtar")),
    )


def _can_name_git_tar(word: str) -> bool:
    """Whether cut *word* can name git or tar as a program (``git``, ``/usr/bin/git``,
    ``g?t``, a git helper such as ``git-upload-pack``), also inside an interpreter's
    list brackets (``['git'``); ``digital``, ``.git`` and ``github.com`` cannot."""
    return any(
        any(_git_tar_verbs(w)) or _shell_normalizer._program_basename(w).startswith("git-")
        for w in (word, word.strip("[]"))
    )


def _runs_git_tar_unseen(text: str) -> bool:
    """False only when *text*, read with no value filled in both as written and with
    each backslash-newline (also one with a carriage return before the newline) removed
    (``_shell_join_continuations``), has in neither reading a word that can name git,
    tar or an ssh-family program (``_can_name_git_tar``) but the program and the options
    before the verb of a git command that opens no transport (``_git_may_dial``) and
    sets no environment, config or expansion of its own; no command takes a redirection
    or here-document or has a ``$``, or a quoted or escaped backtick, in its program
    word (a live backtick ends the command as the reader reads it); no such git command
    is cut short by a live backtick; no word is built at run time (``$'...'``, a brace
    not opened by ``$``); and no git environment name (``GIT_DIR``) appears. A program
    word that can name tar (``[gt][ia][tr]``) is no such git command. Fail closed on a
    read error."""
    from .argv_rules import _program_index
    from .shell_commands import read_commands

    # bash joins a backslash-newline before it reads a word; the regex join also joins
    # where bash does not (after ``\\``, at a backslash-CR-newline, in a comment), so
    # both the text as written and the joined text are read, and either can count.
    for line in dict.fromkeys((text, _shell_join_continuations(text))):
        try:
            commands = read_commands(line)
        except Exception:
            return True
        spans: "set[tuple[int, int]]" = set()
        ticks = 0  # backticks the reader cut commands at so far: odd inside a body
        for command in commands:
            opens = command.separator == "`" and not ticks % 2
            ticks += command.separator == "`"
            if command.redirects or command.separator == "<<":
                return True
            words = [line[word.start : word.end] for word in command.argv]
            found = _program_index([w.lower() for w in words], words)
            if found is None:
                continue
            git, tar = _git_tar_verbs(words[found].lower())
            if tar or "$" in words[found] or "`" in words[found]:
                return True
            if git:
                args = words[found + 1 :]
                verb_at = _git_verb_at(args)
                if (
                    any("=" in w or "$" in w or "`" in w for w in words[:found])
                    or any("$" in w or "`" in w for w in args)
                    or verb_at[2]
                    or _git_may_dial(args)
                    or opens
                ):
                    return True
                spans.update((w.start, w.end) for w in command.argv[found : found + 1 + verb_at[0]])
        probe = _SELF_FLOOR_QUOTE_JUNK_RE.sub("", line.lower())
        if (
            "$'" in line
            or "GIT_" in _SELF_FLOOR_QUOTE_JUNK_RE.sub("", line)
            or any(ch == "{" and line[i - 1 : i] != "$" for i, ch in enumerate(line))
            or _glob_can_name_ssh_verb(probe)
            or any(
                _shell_normalizer._program_basename(word) in _SSH_FAMILY_VERBS
                for word in _gate_words(probe, group_brackets=False)
            )
        ):
            return True
        chars = list(line)
        for start, end in spans:  # a local git command's program and options before its verb
            chars[start:end] = " " * (end - start)
        probe = _SELF_FLOOR_QUOTE_JUNK_RE.sub("", "".join(chars).lower())
        if any(_can_name_git_tar(w) for w in _FRAME_VERB_WORD_RE.findall(probe)):
            return True
    return False
