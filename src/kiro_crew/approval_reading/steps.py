"""What is learned while a command is walked: its steps, their notes and the losses."""

from __future__ import annotations

import functools
import json
import os
import posixpath
import re
import shlex
from dataclasses import dataclass, field
from importlib import resources
from pathlib import PurePosixPath
from typing import Any, Callable, Mapping, NamedTuple, Sequence

from kiro_crew.security.shell_commands import SUBST, ShellWord

from .sentences import MARK, _echo_options
from .sentences import name as said_name
from .source import Part


class Script(NamedTuple):
    """A script file the caller read: its text, or why there is none."""

    text: str | None
    reason: str = ""
    crlf: bool = False  # its lines ended in CRLF; only Python reads that as written


#: How much a step's heading deserves an effect over the others of the same step.
_DELETE, _UNCHECKED, _SCRIPT, _WRITE, _CLOUD, _NETWORK, _PROGRAM, _READ = (
    100,
    90,
    80,
    60,
    55,
    50,
    45,
    20,
)


@functools.lru_cache(maxsize=1)
def rules() -> dict[str, Any]:
    """The shipped rule table (``rules.json``)."""
    return json.loads((resources.files(__package__) / "rules.json").read_text(encoding="utf-8"))


def _msg(key: str, **args: str) -> dict[str, Any]:
    return {"k": key, "a": args} if args else {"k": key}


@dataclass
class _Note:
    msg: dict[str, Any]
    rank: int
    tone: str = ""


@dataclass
class _Step:
    notes: list[_Note] = field(default_factory=list)
    said: set[tuple[Any, ...]] = field(default_factory=set)
    scripts: list[dict[str, Any]] = field(default_factory=list)
    bad: bool = False
    fold: tuple[int, int] | None = None
    #: The pass-through functions defined here.
    defines: list[str] = field(default_factory=list)

    def say(self, key: str, rank: int, tone: str = "", **args: str) -> None:
        # This line names no program, so a second one would read the same.
        said = (key,) if key in ("u.unknown", "u.project_code") else (key, *sorted(args.items()))
        if said not in self.said:
            self.said.add(said)
            self.notes.append(_Note(_msg(key, **args), rank, tone))


def _action_first(notes: list[_Note]) -> list[_Note]:
    """*notes* with what the step does ahead of an amber "not known" one."""
    if notes and notes[0].tone == "warn":
        for note in notes[1:]:
            if not note.tone and note.rank >= _PROGRAM:
                return [note, *(n for n in notes if n is not note)]
    return notes


@dataclass
class _Reading:
    """What is learned as the command is walked in order."""

    files: Mapping[str, Script]
    locate: Callable[[str], str | None] | None
    losses: dict[str, int] = field(default_factory=dict)
    unchecked: bool = False
    wanted: list[str] = field(default_factory=list)
    functions: set[str] = field(default_factory=set)
    aliases: set[str] = field(default_factory=set)
    path_changed: bool = False
    #: A variable was set that may change what a program runs or reads.
    configured: bool = False
    #: A variable was set that may change what a command does, not only for whom.
    odd: bool = False
    #: Variables set to plain text by the command itself.
    values: dict[str, str] = field(default_factory=dict)
    folder: str | None = ""
    #: ``cd`` has run, and a later command runs even if it failed.
    moved: bool = False
    adrift: bool = False
    #: The text ``echo`` or ``printf`` hands down the pipe to the next command.
    fed: str | None = None
    #: Where the last ``cd`` ended in the command.
    cd_end: int = 0
    #: A command that may have changed files has been passed.
    dirty: bool = False
    written: dict[str, str | None] = field(default_factory=dict)
    #: Folders the command itself created.
    made: set[str] = field(default_factory=set)
    #: What each ``for`` variable stands for, as a line says it.
    loops: dict[str, str] = field(default_factory=dict)
    steps: int = 0

    def lose(self, step: _Step, noun: str, count: int = 0) -> None:
        """Record something irreversible. A count of 0 means "how many is unknown"."""
        step.bad = True
        if noun in self.losses:
            count = self.losses[noun] + count if count and self.losses[noun] else 0
        self.losses[noun] = count

    def unread(self, step: _Step, key: str, **args: str) -> None:
        self.unchecked = True
        step.say(key, _UNCHECKED, "warn", **args)

    def join(self, path: str) -> str:
        """*path* from the folder the command is in by now; "" when that is unknown."""
        parts = path.replace("\\", "/") if _DRIVES else path
        if ".." in PurePosixPath(parts).parts:
            # After a link, ".." is not the folder written before it.
            return ""
        if full_path(path):
            return posixpath.normpath(path)
        if self.folder is None:
            return ""
        return posixpath.normpath(posixpath.join(self.folder, path))


#: On Windows a drive letter starts a full path, written with "/" or quoted with "\\".
_DRIVES = os.name == "nt"


def full_path(path: str) -> bool:
    """Whether *path* names one place whatever folder the shell is in."""
    return path.startswith(("/", "~")) or (_DRIVES and bool(re.match(r"[A-Za-z]:[\\/]", path)))


def _name_end(text: str, at: int) -> int:
    """Where the run of name characters that starts at *at* ends."""
    while at < len(text) and (text[at].isalnum() or text[at] == "_"):
        at += 1
    return at


def _variable_path(raw: str) -> tuple[bool, str] | None:
    """Whether *raw* is in double quotes, and the text inside: a path made of plain
    characters and ``$name`` / ``${name}``. None for anything else.

    One pass, no pattern: the text is the model's, and no input may take long.
    """
    quoted = len(raw) > 1 and raw[0] == raw[-1] == '"'
    text = raw[1:-1] if quoted else raw
    at = 0
    while at < len(text):
        if text[at] == "$":
            braced = text.startswith("{", at + 1)
            name = at + (2 if braced else 1)
            at = _name_end(text, name)
            if at == name or (braced and not text.startswith("}", at)):
                return None
            at += braced
        elif text[at].isalnum() or text[at] in "_./~-":
            at += 1
        else:
            return None
    return (quoted, text) if text else None


def _short_flag(word: str, letters: str) -> bool:
    """Whether *word* is a cluster of short flags (``-xyz``) holding one of *letters*."""
    cluster = word[1:]
    return (
        word.startswith("-")
        and cluster.isascii()
        and cluster.isalpha()
        and any(letter in cluster for letter in letters)
    )


def _operands(program: str, values: Sequence[str]) -> tuple[list[str], list[int]]:
    """The options of a removal, and where the things it removes stand.

    After ``--`` every word is a name, and ``shred``'s counts are not names.
    """
    options: list[str] = []
    named: list[int] = []
    ended = skip = False
    for index, value in enumerate(values):
        if skip:
            skip = False
        elif not ended and value == "--":
            ended = True
        elif not ended and value.startswith("-") and value != "-":
            options.append(value)
            skip = program == "shred" and bool(
                re.fullmatch(r"-[fuvzx]*[ns]|--(?:iterations|size|random-source)", value)
            )
        else:
            named.append(index)
    return options, named


def _literal_name(word: ShellWord) -> bool:
    """Whether *word* holds pattern signs that quoting keeps from matching anything."""
    raw = word.raw
    if "$" in raw or "`" in raw:
        return False
    bare = re.sub(r"""\\.|'[^']*'|"(?:\\.|[^"\\])*\"""", "", raw)
    return bool(set("*?[") & set(_value(word) or "")) and not set("*?[") & set(bare)


def _as_written_word(word: ShellWord) -> bool:
    """Whether the shell hands *word* on as it stands: no braces, pattern or variable."""
    bare = re.sub(r"""\\.|'[^']*'|"(?:\\.|[^"\\$`])*\"""", "", word.raw)
    return not set("{*?[$`") & set(bare)


def _printed(program: str, args: Sequence[str]) -> str:
    """The text ``echo`` or ``printf`` prints; "" when the words do not give it."""
    if program == "echo":
        text = " ".join(args[_echo_options(args) :])
    elif len(args) == 1 and "%" not in args[0]:
        text = args[0].removesuffix("\\n")
    else:
        return ""
    quoted = said_name(text)
    return "" if "$" in quoted or quoted.startswith(MARK) else quoted


def _installed(name: str, folder: str) -> bool:
    """Whether a copy of *name* in *folder* is one a person put there on purpose.

    Such a copy is normal, so no warning. A Linuxbrew or Nix folder says so for any
    name. A version manager's folder says so for all but the basic system commands.
    """
    table = rules()
    if re.search(table["package_dirs"], folder + "/"):
        return True
    return name not in table["basic"] and bool(re.search(table["managed_dirs"], folder + "/"))


def _value(word: ShellWord) -> str | None:
    """The word's text after quoting, or None when it is decided at run time."""
    raw = word.raw
    if SUBST in raw or "`" in raw or "$(" in raw:
        return None
    try:
        tokens = shlex.split(raw, posix=True)
    except ValueError:
        return None
    if len(tokens) != 1:
        return "" if not tokens else None
    # A substituted value is never worked out: the card names only what is written.
    # ``$'...'`` is one too: its escapes are not decoded here.
    if "$'" in raw or ("$" in tokens[0] and "'" not in raw):
        return None
    return tokens[0]


def _shown(word: ShellWord) -> str:
    """The word without its quoting, or as written when something stands in it."""
    value = _value(word)
    return word.raw if value is None else value


def _part(word: ShellWord, cls: str = "", tip: str = "", **args: str) -> Part:
    return Part(word.start, word.end, cls, tip, args or None)


def _counted(args: list[ShellWord]) -> list[str | None]:
    """Each target of a removal, or None when it may stand for several.

    A name in double quotes with plain variables in it is one name.
    """
    out: list[str | None] = []
    for word in args:
        value = _shown(word)
        quoted = _variable_path(word.raw)
        if quoted and quoted[0]:
            out.append("one")
        elif _literal_name(word):
            out.append("one")
        else:
            out.append(None if "$" in value else value)
    return out


def _count(targets: list[str | None]) -> int:
    if not targets or any(t is None or any(c in t for c in "*?[{$") for t in targets):
        return 0
    return len(targets)


def _names(targets: list[str]) -> str:
    """The targets as written, or "?" when a ``$(...)`` cut one short or stands in it."""
    if any(SUBST in t or t.endswith("$") for t in targets):
        return "?"
    return ", ".join(targets)
