"""Which words of a command name a file the card may preview.

A wrong file is worse than none: a word is marked only for a program listed here,
with flags listed here, written as a literal, from a folder that is certain. The
card asks the dashboard's own file routes for the content; nothing is read here.
"""

from __future__ import annotations

import os
import re
import stat
from typing import Any, NamedTuple

from kiro_crew.hooks import is_unc_shape
from kiro_crew.security.shell_commands import SUBST, ShellWord


class _Takes(NamedTuple):
    flags: str  # flags that take no separate value
    valued: tuple[str, ...] = ()  # flags whose next word is a value, not a path
    skip: int = 0  # leading operands that are not paths (a mode, an owner)


_PROGRAMS = {
    "rm": _Takes(r"-[rRfivd]+|--recursive|--force|--verbose|--"),
    "rmdir": _Takes(r"-[pv]+|--"),
    "unlink": _Takes(r"--"),
    "shred": _Takes(r"-[fuzvx]+|--"),
    "cat": _Takes(r"-[AbeEnstTuv]+|--"),
    "head": _Takes(r"-[qvz]+|-\d+|-[nc]\+?\d+|--", ("-n", "-c")),
    "tail": _Takes(r"-[qvzfF]+|-\d+|-[nc]\+?\d+|--", ("-n", "-c")),
    "ls": _Takes(r"-[aAbBcCdfFgGhHklLmnopqQrRsStuUvxXZ1]+|--all|--"),
    "wc": _Takes(r"-[clwmL]+|--"),
    "du": _Takes(r"-[shackmbxL]+|--"),
    "stat": _Takes(r"-[L]+|--"),
    "file": _Takes(r"-[bL]+|--"),
    "cp": _Takes(r"-[rRafnpvuiLPdl]+|--"),
    "mv": _Takes(r"-[fnvui]+|--"),
    "mkdir": _Takes(r"-[pv]+|--"),
    "touch": _Takes(r"-[acm]+|--"),
    "chmod": _Takes(r"-[Rvcf]+|--", skip=1),
    "chown": _Takes(r"-[Rvcfh]+|--", skip=1),
    "tee": _Takes(r"-[ai]+|--append|--"),
}

_HOME = re.compile(r'("?)\$(?:HOME|\{HOME\})(/[\w./+@%=:,-]*)?\1')
_UNSURE = frozenset("*?[{$`")


def home_kept(source: str) -> bool:
    """Whether *source* names HOME only to read it, so ``~`` is this account's folder."""
    return "HOME" not in source.replace("$HOME", "").replace("${HOME}", "")


#: Text that may run a shell builtin which changes the folder, or hide its name.
_MOVES = re.compile(
    r"[$(`{\\'\"]|\b(?:cd|chdir|builtin|command|trap|enable|source|eval|pushd|popd|time|exec)\b"
    r"|(?<!\S)[.!](?!\S)"
)


def first_move(source: str, start: int, defined: set[str]) -> int:
    """Where the folder a ``cd`` ending at *start* chose may first be left.

    *defined* names the command's own functions and aliases.
    """
    match = _MOVES.search(source, start)
    found = [match.start() if match else len(source)]
    found += [at for name in defined if (at := source.find(name, start)) >= 0]
    return min(found)


def literal_path(word: ShellWord, value: str | None, source: str) -> str:
    """The path *word* names (relative, absolute or ``~``), or "" when not certain.

    *value* is the word after quoting, None when it is decided at run time.
    """
    home = _HOME.fullmatch(word.raw)
    if home:
        # ``$HOME`` is the home folder only while the command does not set it.
        return "~" + (home.group(2) or "") if home_kept(source) else ""
    if not value or SUBST in value or value.startswith("-") or _UNSURE & set(value):
        return ""
    # Quoted, a tilde is a plain character; ``~name`` is another account's folder.
    if value.startswith("~") and (
        not (word.raw == "~" or word.raw.startswith("~/")) or not home_kept(source)
    ):
        return ""
    return value


def operands(program: str, values: list[str]) -> list[int]:
    """The positions in *values* that are file paths of *program*; none when unsure."""
    takes = _PROGRAMS.get(program)
    if takes is None:
        return []
    found: list[int] = []
    literal = False
    skip_next = False
    skipped = 0
    for index, value in enumerate(values):
        if skip_next:
            skip_next = False
        elif literal or not value.startswith("-") or value == "-":
            if value == "-":
                continue
            if skipped < takes.skip:
                skipped += 1
            else:
                found.append(index)
        elif value == "--":
            literal = True
        elif value in takes.valued:
            skip_next = True
        elif not re.fullmatch(takes.flags, value):
            return []
    return found


def place(reading: dict[str, Any], cwd: str) -> None:
    """Keep the mark of each path of *reading* whose folder is certain; drop the rest.

    Blocking (it looks at each path for a link): call off the event loop. An empty
    or relative *cwd* (a command on another machine) drops every mark. A relative
    path is dropped too: a shell may have kept a folder from an earlier call, so
    only an absolute path, ``~``, or a ``cd`` to one in this command names a file.
    """
    steps = reading.get("steps", [])
    scripts = [s for step in steps for s in step.get("scripts", ())]
    blocks = [block for script in scripts for block in script.get("blocks", ())]
    for part in [*steps, *blocks]:
        for line in part.get("lines", ()):
            for seg in line["segs"]:
                path = seg.pop("p", None)
                wrote = seg.pop("w", None)
                # On Windows the shell that runs is not known, nor how it reads a path.
                if not path or not os.path.isabs(cwd) or os.name == "nt":
                    continue
                if path.startswith("~"):
                    path = os.path.expanduser(path)
                if not os.path.isabs(path):
                    continue
                path = os.path.normpath(path)
                if is_unc_shape(path):
                    continue
                try:
                    # A link would show its target under a name the command may only remove.
                    if stat.S_ISLNK(os.lstat(path).st_mode):
                        continue
                except (OSError, ValueError):
                    pass  # Not there: the card says so.
                seg["p"] = path
                if wrote:
                    seg["w"] = True
