"""A shell command as steps: what each does, what cannot be undone, what was not read.

Pure: the command, the script texts the caller read and a program lookup go in, a
JSON-ready dict comes out. Messages are ids plus arguments; the screens word them.

The reading errs toward warning. A delete is reported whatever the program's name can
be trusted to mean, and anything not understood is "not checked", never harmless.
"""

from __future__ import annotations

import functools
import json
import posixpath
import re
import shlex
from dataclasses import dataclass, field
from importlib import resources
from pathlib import PurePosixPath
from typing import Any, Callable, Mapping, NamedTuple

from kiro_crew.security import soft_confirm
from kiro_crew.security.shell_commands import SUBST, HereDoc, ShellCommand, ShellWord, read_commands

from .python_code import Effect, read_python
from .source import Numbering, Part, lines_of, python_comments, read_in_full, shell_comments

#: A longer command is shown raw: the bound keeps one hostile call from occupying a
#: worker thread while its card waits to be raised.
MAX_COMMAND = 32_000
#: More steps than this are shown raw, for the same reason.
MAX_STEPS = 300
#: Inline code longer than this many lines starts folded.
FOLD_LINES = 8

_BUILTINS = frozenset(
    {"cd", "pushd", "echo", "printf", "test", "[", "[[", "true", ":", "export", "set", "exit",
     "return", "read", "wait", "pwd", "source", ".", "eval", "alias"}
)  # fmt: skip
_KEYWORDS = frozenset(
    {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!", "{", "}"}
)
_WRAPPERS = {
    **soft_confirm._WRAPPERS,
    "timeout": frozenset({"-s", "-k"}),
    "xargs": frozenset({"-n", "-I", "-P", "-d"}),
    "setsid": frozenset(),
}
#: Programs whose own work is project code this reading never opens.
_OPAQUE = frozenset(
    {"make", "npm_run", "npm_test", "npm_install", "pip_install", "pytest", "docker_run", "node"}
)
_ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\+?=(.*)$", re.DOTALL)
_PYTHON = re.compile(r"^python(\d(\.\d+)?)?$")
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_SPLIT = frozenset({";", "&&", "||", "\n", "&", ""})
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


_FIND_ACTIONS = frozenset({"-delete", "-exec", "-execdir", "-ok", "-okdir"})
_FIND_OPERANDS = frozenset(
    {"-name", "-iname", "-path", "-ipath", "-regex", "-iregex", "-lname", "-ilname"}
)
_FIND_OUTPUTS = frozenset({"-fprint", "-fprint0", "-fprintf", "-fls"})
#: Programs that leave every file's content as it was. After any other one, a
#: script's text on disk may not be what will run.
_KEEPS_FILES = frozenset(
    {"cd", "ls", "cat", "grep", "find", "head", "tail", "wc", "echo", "pwd", "date", "which",
     "sleep", "test", "true", "export", "set", "exit", "wait", "read_input", "mkdir", "touch",
     "chmod"}
)  # fmt: skip
#: The flags that may stand before a script or inline code. With any other one, which
#: text runs is not worked out.
_SHELL_FLAGS = re.compile(r"-[euxvlc]+")
_SHELL_OPTIONS = frozenset({"pipefail", "errexit", "nounset", "xtrace"})
_PYTHON_FLAGS = re.compile(r"-[bBdEiIOPqRsSuv]*[cm]?")
#: Short flags of ``git clean`` and ``git push`` that take no value of their own.
_DRY_RUN = re.compile(r"-[dfiqvuxX]*n[dfiqvuxXn]*")
_FILE_NAME = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,7}$")
#: Builtins that set variables and leave files alone.
_REBINDS = frozenset({"read", "unset", "declare", "local", "readonly", "typeset", "for"})
#: One backtick substitution. Matching left to right pairs the ticks.
_BACKTICKS = re.compile(r"`[^`]*`")
#: ``git push`` / ``git clean`` flags that take no value, so none can swallow a ``-n``.
_VALUELESS = re.compile(
    r"-[dfiqnvuxX]+|--(?:dry-run|force|force-with-lease(?:=.*)?|quiet|verbose|tags|all|delete|mirror)"
)


class Script(NamedTuple):
    """A script file the caller read: its text, or why there is none."""

    text: str | None
    reason: str = ""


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
    scripts: list[dict[str, Any]] = field(default_factory=list)
    bad: bool = False
    fold: tuple[int, int] | None = None

    def say(self, key: str, rank: int, tone: str = "", **args: str) -> None:
        note = _Note(_msg(key, **args), rank, tone)
        if all(n.msg != note.msg for n in self.notes):
            self.notes.append(note)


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
    folder: str | None = ""
    #: A command that may have changed files has been passed.
    dirty: bool = False
    written: dict[str, str | None] = field(default_factory=dict)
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
        if ".." in PurePosixPath(path).parts:
            # After a link, ".." is not the folder written before it.
            return ""
        if path.startswith(("/", "~")):
            return posixpath.normpath(path)
        if self.folder is None:
            return ""
        return posixpath.normpath(posixpath.join(self.folder, path))


class _Too(Exception):
    """The command is past a bound; it is shown raw."""


_VARIABLE_PATH = re.compile(r'("?)((?:[\w./~-]|\$\w+|\$\{\w+\})+)\1')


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


def _glued_backtick(source: str) -> bool:
    """Whether a backtick substitution is part of a longer word, which the reader cuts."""
    return any(
        (m.start() and not source[m.start() - 1].isspace())
        or (
            m.end() < len(source) and not (source[m.end()].isspace() or source[m.end()] in ";&|)<>")
        )
        for m in _BACKTICKS.finditer(source)
    )


def _shown(word: ShellWord) -> str:
    """The word without its quoting, or as written when something stands in it."""
    value = _value(word)
    return word.raw if value is None else value


def _is_python(name: str) -> bool:
    return bool(_PYTHON.fullmatch(name))


def _part(word: ShellWord, cls: str = "", tip: str = "", **args: str) -> Part:
    return Part(word.start, word.end, cls, tip, args or None)


def _counted(args: list[ShellWord]) -> list[str | None]:
    """Each target of a removal, or None when it may stand for several.

    A name in double quotes with plain variables in it is one name.
    """
    out: list[str | None] = []
    for word in args:
        value = _shown(word)
        if value.startswith("-"):
            continue
        quoted = _VARIABLE_PATH.fullmatch(word.raw)
        if quoted and quoted.group(1):
            out.append("one")
        else:
            out.append(None if "$" in value else value)
    return out


def _count(targets: list[str | None]) -> int:
    if not targets or any(t is None or any(c in t for c in "*?[{") for t in targets):
        return 0
    return len(targets)


def _names(targets: list[str]) -> str:
    """The targets as written, or "?" when a ``$(...)`` cut one short or stands in it."""
    if any(SUBST in t or t.endswith("$") for t in targets):
        return "?"
    return ", ".join(targets)


def _as_written(command: ShellCommand) -> bool:
    """Whether the first heredoc body of *command* reaches its reader unchanged."""
    if any("<<-" in operator.raw for operator, _ in command.redirects):
        return False
    body = command.heredocs[0]
    return body.quoted or not any(c in body.body for c in "$`\\")


def _stdin_heredoc(command: ShellCommand) -> HereDoc | None:
    """The here-document that is surely what *command* reads on stdin, else None."""
    words = [posixpath.basename(_value(word) or "") for word in command.argv]
    if "xargs" in words or (
        # The wrapper takes input first: arguments for xargs, a password for sudo.
        "sudo" in words
        and any(re.fullmatch(r"--stdin|-[A-Za-z]*S[A-Za-z]*", w) for w in words)
    ):
        return None
    feeds = [
        op.raw for op, _ in command.redirects if "<" in op.raw or re.match(r"0+(?![0-9])", op.raw)
    ]
    if len(command.heredocs) == len(feeds) == 1 and re.match(r"0?<<(?!<)", feeds[0]):
        return command.heredocs[0]
    return None


#: Programs that leave what an interpreter beside them runs as it was.
_BESIDE = frozenset({"cd", "echo", "tail", "head", "grep", "wc", "mkdir", "ls", "pwd", "sleep"})
_PLAIN_FLAG = re.compile(r"-[eux]+|-B|-|pipefail")
_PLAIN_REDIRECT = re.compile(r"0?<<(?!<).*|2>&1|[12]?>>?[\w./-]+", re.DOTALL)
#: Wrapper options that change neither the program nor where or how it runs.
_PLAIN_WRAPPER_OPTIONS = {
    "sudo": re.compile(r"-[ugnEH]|--"),
    "timeout": re.compile(r"-[sk]|--preserve-status|--foreground"),
    "nice": re.compile(r"-n|-\d+"),
    "xargs": re.compile(r"-[0rnIPd].*"),
}


def _plain(commands: list[ShellCommand]) -> bool:
    """Whether the card can be certain which script body the *commands* run.

    Only a few forms count. Anything else may change what runs, so no body is
    taken for the program and no comment in one is left out.
    """
    before = ""
    for command in commands:
        if command.separator not in ("", ";", "\n", "&&", "|") or not all(
            _PLAIN_REDIRECT.fullmatch(op.raw + (target.raw if target else ""))
            for op, target in command.redirects
        ):
            return False
        if not command.words:
            continue
        argv = [word.raw for word in command.argv]
        if argv[:1] in (["sudo"], ["nohup"]):
            argv = argv[1:]
        elif argv[:1] == ["timeout"] and re.fullmatch(r"[0-9.]+[smhd]?", "".join(argv[1:2])):
            argv = argv[2:]
        if not argv:
            return False
        if argv[0] in ("bash", "sh", "python", "python3"):
            rest = argv[1:]
            while rest and (_PLAIN_FLAG.fullmatch(rest[0]) or rest[0] in ("-o", "-euo")):
                rest = rest[1:]
            if not rest and (not command.heredocs or before == "|"):
                return False
            if rest and rest[0].startswith("-") and rest[0] != "-c":
                return False
        elif argv[0] == "cat":
            if any(word.startswith("-") and word != "-" for word in argv[1:]):
                return False
        elif argv[0] not in _BESIDE:
            return False
        before = command.separator
    return True


def _flag_tip(program: str, raw: str) -> str:
    tip = rules()["flags"].get(program, {}).get(raw.split("=", 1)[0])
    return f"f.{tip}" if tip else ""


class _Shell:
    """One shell source (the command, inline code or a script) read in order."""

    def __init__(self, source: str, reading: _Reading, depth: int, numbering: Numbering) -> None:
        self.source = source
        self.reading = reading
        self.depth = depth
        self.numbering = numbering
        self.parts: list[Part] = []
        self.bodies: list[tuple[int, int]] = []
        self.skip: list[tuple[int, int]] = []
        self.plain = False

    # -- grouping ---------------------------------------------------------

    def _groups(self, top: list[ShellCommand]) -> list[list[ShellCommand]]:
        groups: list[list[ShellCommand]] = []
        split = True
        for command in top:
            if command.steps:
                body_end = max(
                    (d.end for c in (groups[-1] if groups else []) for d in c.heredocs), default=0
                )
                if split and command.steps[0].start >= body_end:
                    groups.append([command])
                else:
                    if not groups:
                        groups.append([])
                    groups[-1].append(command)
                split = False
            if command.separator in _SPLIT:
                split = True
        return groups

    def steps(self) -> list[dict[str, Any]]:
        every = list(read_commands(self.source, heredocs=True))
        top = list(read_commands(self.source, heredocs=True, nested=False))
        if _glued_backtick(self.source):
            # A backtick cuts a word short, so no name after it can be trusted.
            raise _Too
        groups = self._groups(top)
        self.reading.steps += len(groups)
        if self.reading.steps > MAX_STEPS:
            raise _Too
        if not read_in_full(self.source, top):
            # Part of the text belongs to no command read here: show it all, claim nothing.
            raise _Too
        self.skip = shell_comments(self.source, top)
        # A body is certain only at the top, in a plain command with no substitution.
        self.plain = self.depth == 0 and len(every) == len(top) and _plain(top)
        starts = [0] + [g[0].steps[0].start for g in groups[1:]]
        ends = starts[1:] + [len(self.source)]
        heads = [
            c
            for c, after in zip(top, top[1:])
            if c.separator == "(" and c.words and not after.words and after.separator == ")"
        ]
        # ``name()`` defines *name*: these commands are not calls of it.
        self.heads = {c.words[-1].start for c in heads}
        out: list[dict[str, Any]] = []
        hits_before = 0
        for start, end in zip(starts, ends):
            step = _Step()
            inside = [c for c in every if c.steps and start <= c.steps[0].start < end]
            nouns_before = dict(self.reading.losses)
            for command in inside:
                self._command(command, step)
            hits = soft_confirm.matching_hits(self.source[:end])
            if len(hits) > hits_before and self.reading.losses == nouns_before:
                # The catalog of irreversible cloud commands saw one this table
                # did not (a wrapper, a variable, a service with no row here).
                for hit in hits[hits_before:]:
                    name = " ".join([hit.row.cli, *hit.row.service])
                    step.say("s.cloud_irreversible", _DELETE, "bad", name=name)
                    self.reading.lose(step, "cloud_resource")
            hits_before = max(hits_before, len(hits))
            notes = sorted(step.notes, key=lambda n: -n.rank)
            lines = lines_of(
                self.source, start, end, self.parts, self.skip, self.numbering, self.bodies
            )
            if not lines and not notes:
                continue
            if not notes and out and self.source[start:end].strip().rstrip(";") == "}":
                # A closing brace ends the step above; it is no step of its own.
                out[-1]["lines"] += lines
                continue
            title = notes[0] if notes else _Note(_msg("s.control"), 0)
            entry: dict[str, Any] = {"title": title.msg, "lines": lines}
            if title.tone == "warn":
                entry["warn"] = True
            if step.bad:
                entry["bad"] = True
            rest = [
                {**n.msg, "tone": n.tone} if n.tone else n.msg
                for n in notes[1:]
                if n.rank >= _PROGRAM or n.tone
            ]
            if rest:
                entry["notes"] = rest
            if step.scripts:
                entry["scripts"] = step.scripts
            if step.fold:
                inner = [ln["n"] for ln in lines if ln.get("indent")]
                if len(inner) > FOLD_LINES:
                    entry["fold"] = [inner[0], inner[-1]]
            out.append(entry)
        return out

    # -- one command ------------------------------------------------------

    def _command(self, command: ShellCommand, step: _Step) -> None:
        reading = self.reading
        argv = list(command.argv)
        while argv and argv[0].raw in _KEYWORDS:
            argv.pop(0)
        if argv and command.separator == "(" and argv[-1].start in self.heads:
            reading.functions.add(argv[-1].raw)
            step.say("s.define_function", _PROGRAM, name=argv[-1].raw)
            argv = []
        if len(argv) > 2 and argv[0].raw == "function":
            # ``function f { rm x; }`` on one line: the body is read like any other.
            reading.functions.add(argv[1].raw)
            argv = argv[2:]
            while argv and argv[0].raw in _KEYWORDS:
                argv.pop(0)
        if argv and argv[0].raw in ("for", "case", "function", "select"):
            step.say("s.control", _READ)
            argv = []
        assigned: list[tuple[str, ShellWord]] = []
        while argv and (match := _ASSIGNMENT.fullmatch(argv[0].raw)):
            assigned.append((match.group(1), argv[0]))
            argv.pop(0)
        for name, word in assigned:
            if name in ("PATH", "BASH_ENV", "LD_PRELOAD", "PYTHONPATH"):
                reading.path_changed = True
                step.say("s.path_changed", _PROGRAM, "warn", name=name)
            if not argv:
                step.say("s.define", 10, name=name)
        self._redirects(command, argv, step)
        if argv:
            self._program(command, argv, step, wrapped=False)

    def _redirects(self, command: ShellCommand, argv: list[ShellWord], step: _Step) -> None:
        reading = self.reading
        for operator, target in command.redirects:
            op = operator.raw
            if "<<" in op:
                continue
            word = target or operator
            path = _value(word) if target else op.lstrip("0123456789&<>|")
            if not target and re.search(r"""["'$\\`]""", path or ""):
                # A name typed against ``>`` is not unquoted here, so it is not known.
                path = None
            if ">" not in op:
                continue
            if path is None:
                # A name made of text and plain variables is named as written. It
                # is still not a known file, so nothing is taken to be read back.
                named = target and _VARIABLE_PATH.fullmatch(target.raw)
                if named:
                    key = "s.append" if ">>" in op else "s.write_file"
                    step.say(key, _WRITE, path=named.group(2))
                else:
                    step.say("s.write_unknown", _WRITE)
                reading.dirty = True
                continue
            if (
                not path
                or path.isdigit()
                or path in ("-", "/dev/null", "/dev/stderr", "/dev/stdout")
            ):
                continue
            append = ">>" in op
            key = "s.append" if append else "s.write_file"
            if not append and path.endswith((".sh", ".py")):
                key = "s.write_script"
            step.say(key, _WRITE, path=path)
            if target:
                self.parts.append(
                    _part(target, "", "w.append_to" if append else "w.write_to", path=path)
                )
            body = _stdin_heredoc(command)
            if not (
                body is not None
                and [w.raw for w in argv] in (["cat"], ["cat", "-"])
                and _as_written(command)
                # Only this shape: the heredoc feeds stdin and stdout goes to this file.
                and re.fullmatch(
                    r"0?<<(?!<)[^ ]* 1?>\|?[\w./-]*|1?>\|?[\w./-]* 0?<<(?!<)[^ ]*",
                    " ".join(w.raw for w, _ in command.redirects),
                )
            ):
                body = None
            if body is not None and self.plain and path.endswith((".sh", ".py")):
                # Written text that is code: its comments go, as in any other code.
                find = python_comments if path.endswith(".py") else shell_comments
                self.skip += [(body.start + a, body.start + b) for a, b in find(body.body)]
                self.bodies.append((body.start, body.end))
            # The text is the file's only if the write surely ran before anything else:
            # an earlier command can skip it or forbid it, and ``&`` can race it.
            sure = (
                self.depth == 0
                and command.words[0].raw == "cat"
                and not self.source[: command.steps[0].start].strip()
                and command.separator not in ("&", "|", "|&")
            )
            joined = reading.join(path)
            if not joined:
                reading.dirty = True
            else:
                kept = sure and not append
                reading.written[joined] = body.body if body is not None and kept else None

    def _unchecked_name(self, name: str) -> tuple[str, str] | None:
        """Why *name* cannot be taken for the program the rule table describes."""
        reading = self.reading
        if name in reading.aliases:
            return ("u.alias", name)
        if "/" in name:
            return (
                None
                if posixpath.dirname(name) in rules()["normal_dirs"]
                else ("u.local_program", name)
            )
        if name in _BUILTINS:
            return None
        if reading.path_changed:
            return ("u.path_changed", name)
        if reading.locate is not None:
            found = reading.locate(name)
            if found is None:
                return ("u.not_found", name)
            if posixpath.dirname(found) not in rules()["normal_dirs"]:
                return ("u.local_program", name)
        return None

    def _program(
        self, command: ShellCommand, argv: list[ShellWord], step: _Step, *, wrapped: bool
    ) -> None:
        reading = self.reading
        head = argv[0]
        name = _value(head)
        args = argv[1:]
        if name is None:
            self.reading.unread(step, "u.dynamic", name=head.raw)
            reading.dirty = True
            return
        if name in reading.functions:
            step.say("s.call_function", _PROGRAM, name=name)
            reading.dirty = True
            return
        program = posixpath.basename(name)
        if program in _WRAPPERS and args:
            self.parts.append(
                _part(head, "kw", f"w.wrapper_{program}" if program in ("sudo", "xargs") else "")
            )
            self._wrapped(command, program, args, step)
            return
        doubt = self._unchecked_name(name)
        script = (
            "/" in name
            and doubt
            and (name.endswith((".sh", ".py")) or reading.join(name) in reading.written)
        )
        if script:
            self._script(head, name, "python" if name.endswith(".py") else "shell", step)
            return
        if doubt:
            reading.unread(step, doubt[0], name=doubt[1])
        values = [_shown(w) for w in args]
        self._known(
            command,
            program,
            values,
            args,
            step,
            head=None if doubt else head,
            doubted=bool(doubt),
        )

    def _wrapped(
        self, command: ShellCommand, wrapper: str, args: list[ShellWord], step: _Step
    ) -> None:
        reading = self.reading
        takes = _WRAPPERS[wrapper]
        index = 0
        while index < len(args):
            raw = args[index].raw
            if wrapper == "env" and re.match(
                r"--split-string|-[A-Za-z0-9]*S", _value(args[index]) or ""
            ):
                # ``env -S`` makes its value the program, so what follows is not it.
                reading.unread(step, "u.dynamic", name=raw)
                return
            option = raw.startswith("-")
            allowed = _PLAIN_WRAPPER_OPTIONS.get(wrapper)
            if (option and not (allowed and allowed.fullmatch(raw))) or (
                wrapper == "env" and _ASSIGNMENT.fullmatch(raw)
            ):
                # It may change the program, the folder or what it reads.
                reading.unread(step, "u.unknown", name=f"{wrapper} {raw}")
            if raw in takes:
                index += 2
            elif raw.startswith("-") or (wrapper == "env" and _ASSIGNMENT.fullmatch(raw)):
                index += 1
            elif wrapper == "timeout" and re.fullmatch(r"[0-9.]+[smhd]?", raw):
                index += 1
            else:
                break
        if wrapper == "sudo":
            step.say("s.as_admin", _PROGRAM, "warn")
        if wrapper == "xargs":
            step.say("s.from_input", _PROGRAM)
        if index < len(args):
            self._program(command, args[index:], step, wrapped=True)
            if wrapper == "xargs":
                for noun in reading.losses:
                    reading.losses[noun] = 0
        elif wrapper == "sudo" and any(
            re.fullmatch(r"--shell|--login|-[A-Za-z]*[si][A-Za-z]*", w.raw) for w in args
        ):
            # With no program named, sudo starts a shell that runs what it is fed.
            reading.unread(step, "u.from_input", name="sudo")

    def _known(
        self,
        command: ShellCommand,
        program: str,
        values: list[str],
        args: list[ShellWord],
        step: _Step,
        *,
        head: ShellWord | None = None,
        doubted: bool = False,
    ) -> None:
        """Read *program* run with *values*; *args* are their words, to mark."""
        reading = self.reading
        table = rules()["programs"]
        base = "python" if _is_python(program) else program
        positional = [(i, v) for i, v in enumerate(values) if not v.startswith("-")]
        sub = positional[0][1] if positional else ""
        key = f"{base} {sub}" if f"{base} {sub}" in table else base
        ident = table.get(key)
        word_of = dict(enumerate(args))
        if not doubted:
            if ident and head is not None:
                self.parts.append(_part(head, "kw", f"p.{ident}"))
                if key != base and positional and positional[0][0] in word_of:
                    self.parts.append(_part(word_of[positional[0][0]], "kw", f"p.{ident}"))
            for i, value in enumerate(values):
                if i in word_of and word_of[i].raw.startswith("-"):
                    tip = _flag_tip(key if key in rules()["flags"] else base, value)
                    self.parts.append(_part(word_of[i], "fl", tip))
        for i, word in word_of.items():
            if word.raw[:1] in ("'", '"'):
                self.parts.append(_part(word, "st"))
        targets = [v for _, v in positional]
        deletes = base == "rsync" and any(
            v.startswith(("--del", "--remove-source")) for v in values
        )
        if deletes or (base == "awk" and any(re.search(r"system|[|>]", v) for v in values)):
            reading.unread(step, "u.unknown", name=base)

        if base in ("alias",):
            reading.aliases.update(v.partition("=")[0] for v in values if "=" in v)
            step.say("s.define_alias", _PROGRAM, "warn")
        elif base in ("source", ".", "eval"):
            reading.path_changed = True
            reading.unread(
                step, "u.eval" if base == "eval" else "u.source", name=_names(values[:1])
            )
        elif base == "export":
            for value in values:
                variable = value.partition("=")[0].rstrip("+")
                if variable in ("PATH", "BASH_ENV", "LD_PRELOAD"):
                    reading.path_changed = True
                    step.say("s.path_changed", _PROGRAM, "warn", name=variable)
            step.say("p.export", 10)
        elif base in ("pushd", "popd"):
            reading.folder = None
            # Bare, it goes back to a folder this reader does not keep.
            step.say("s.folder", 15, path=targets[0] if targets else "-")
        elif base == "cd":
            target = targets[0] if targets else "-" if "-" in values else "~"
            unknown = "$" in target or target == "-" or SUBST in target
            # Only a first "cd" surely runs, and in this shell.
            first = not self.source[: command.words[0].start].strip()
            first = first and command.separator not in ("|", "&")
            reading.folder = None if unknown or not first else (reading.join(target) or None)
            if 0 < len(word_of) and positional and positional[0][0] in word_of:
                self.parts.append(_part(word_of[positional[0][0]], "", "w.folder"))
            step.say("s.folder", 15, path=target)
        elif base == "python" or base in _SHELLS:
            self._interpreter(command, base, values, word_of, step)
        elif base == "aws":
            self._cloud(values, step, word_of)
        elif base in ("rm", "unlink", "shred", "rmdir", "truncate"):
            noun = "folder" if base == "rmdir" else "files"
            recursive = (
                any(
                    v.startswith("-") and ("r" in v.lower())
                    for v in values
                    if not v.startswith("--")
                )
                or "--recursive" in values
            )
            key_ = "s.delete_tree" if recursive else "s.delete_path"
            if targets and _names(targets) != "?":
                step.say(key_, _DELETE, "bad", path=_names(targets))
            else:
                step.say("s.delete_files", _DELETE, "bad")
            reading.lose(step, noun, 0 if recursive else _count(_counted(args)))
        elif base == "dd" and any(v.startswith("of=") for v in values):
            path = next(v[3:] for v in values if v.startswith("of="))
            step.say("s.overwrite", _DELETE, "bad", path=_names([path]))
            reading.lose(step, "overwrite", 1)
        elif (
            base == "cat"
            and ident
            and not doubted
            and len(args) == 1
            and not values[0].startswith("-")
            and _value(args[0]) is not None
            and not any(c in values[0] for c in "*?[{")
            and not command.redirects
            and command.separator not in ("|", "|&")
        ):
            step.say("s.show", _READ, path=values[0])
        elif base == "set" and not doubted and values in (["-o", "noclobber"], ["-C"]):
            step.say("p.set_noclobber", _READ)
        elif base == "find" and any(v in _FIND_ACTIONS | _FIND_OUTPUTS for v in values):
            self._find(values, step)
            reading.dirty = True
        elif base == "git":
            self._git(values, step, ident)
        elif base == "ssh":
            self._remote(values, step)
        elif base in ("docker", "kubectl", "terraform") and ident in (
            "docker_rm",
            "kubectl_delete",
            "terraform_destroy",
        ):
            noun = {"docker_rm": "container", "kubectl_delete": "cluster_resource"}.get(
                ident, "cloud_resource"
            )
            step.say(f"p.{ident}", _DELETE, "bad")
            reading.lose(step, noun)
        elif base == "tee":
            for path in targets:
                key_ = "s.append" if "-a" in values else "s.write_output"
                step.say(key_, _WRITE, path=_names([path]))
                joined = reading.join(path)
                if joined:
                    reading.written[joined] = None
        elif base == "sed" and any(v.startswith(("-i", "--in-place")) for v in values):
            step.say("s.change_file", _WRITE, path=_names(targets[-1:]))
        elif ident:
            if ident in _OPAQUE:
                reading.unchecked = True
                step.say("u.project_code", _PROGRAM + 1, "warn", name=key)
            rank = {"cp": _WRITE, "mv": _WRITE, "mkdir": _WRITE, "touch": _WRITE, "ln": _WRITE,
                    "chmod": _WRITE, "chown": _WRITE, "tar": _WRITE, "unzip": _WRITE,
                    "curl": _NETWORK, "scp": _NETWORK, "gh": _NETWORK, "echo": 5}.get(ident, _READ)  # fmt: skip
            if not doubted:
                step.say(f"p.{ident}", _PROGRAM if ident in _OPAQUE else rank)
        elif not doubted:
            reading.unread(step, "u.unknown", name=program)
        keeps = ident in _KEEPS_FILES or base in _REBINDS or base == "cd"
        if not keeps or (base == "sed" and any(v.startswith(("-i", "--in-place")) for v in values)):
            reading.dirty = True

    def _find(self, values: list[str], step: _Step) -> None:
        """What ``find`` does to what it finds; a ``-name`` operand is not an action."""
        reading = self.reading
        index = 0
        while index < len(values):
            value = values[index]
            if value in _FIND_OPERANDS:
                index += 2
                continue
            if value in _FIND_OUTPUTS:
                path = values[index + 1] if index + 1 < len(values) else "?"
                step.say("s.write_file", _WRITE, path=path)
                index += 2
                continue
            if value == "-delete":
                step.say("s.delete_found", _DELETE, "bad")
                reading.lose(step, "files")
            elif value in _FIND_ACTIONS:
                run = values[index + 1] if index + 1 < len(values) else ""
                if posixpath.basename(run) in ("rm", "rmdir", "shred", "unlink"):
                    step.say("s.delete_found", _DELETE, "bad")
                    reading.lose(step, "files")
                else:
                    reading.unread(step, "u.unknown", name=f"find {value} {run}".strip())
                while index < len(values) and values[index] not in (";", "+"):
                    index += 1
            index += 1

    def _git(self, values: list[str], step: _Step, ident: str | None) -> None:
        reading = self.reading
        words = [v for v in values if not v.startswith("-")]
        flags = [v for v in values if v.startswith("-")]
        # ``git -C dir sub``: the folder is not the subcommand.
        if "-C" in values and words and values.index("-C") + 1 < len(values):
            words.remove(values[values.index("-C") + 1])
        sub = words[0] if words else ""
        force = any(
            f == "--force"
            or f.startswith("--force-with-lease")
            or re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", f)
            for f in flags
        )
        own = values[: values.index("--")] if "--" in values else values
        own = own[own.index(sub) + 1 :] if sub in own else []
        given = [f for f in own if f.startswith("-")]
        dry = (
            sub in ("push", "clean")
            and all(_VALUELESS.fullmatch(f) for f in given)
            and any(f == "--dry-run" or _DRY_RUN.fullmatch(f) for f in given)
        )
        if dry:
            reading.unread(step, "u.unknown", name=f"git {sub} --dry-run")
        elif sub == "push" and (
            force
            or "--delete" in flags
            or "-d" in flags
            or "--prune" in flags
            or "--mirror" in flags
            or any(w.startswith(("+", ":")) for w in words[1:])
        ):
            step.say("s.force_push", _DELETE, "bad")
            reading.lose(step, "remote_history")
        elif (
            (sub == "reset" and "--hard" in flags)
            or sub == "restore"
            or (sub == "switch" and "--discard-changes" in flags)
            or (sub in ("checkout", "switch") and (force or "--" in values or "." in words))
        ):
            step.say("s.discard_changes", _DELETE, "bad")
            reading.lose(step, "local_changes")
        elif sub == "clean" and force:
            step.say("s.clean_untracked", _DELETE, "bad")
            reading.lose(step, "untracked_files")
        elif sub == "branch" and (
            "D" in (short := "".join(re.split("[ut]", f[1:])[0] for f in flags if f[1:2] != "-"))
            or (("d" in short or "--delete" in flags) and force)
        ):
            step.say("s.delete_branch", _DELETE, "bad", name=_names(words[1:]))
            reading.lose(step, "branch", len(words) - 1)
        elif sub in ("stash",) and words[1:2] in (["drop"], ["clear"]):
            step.say("s.discard_changes", _DELETE, "bad")
            reading.lose(step, "local_changes")
        elif sub == "checkout" and len(words) > 1 and not {"-b", "-B", "--orphan"} & set(flags):
            # A branch and a file are written alike; only a file-like one is certain.
            if any(w.startswith("./") or _FILE_NAME.search(w) for w in words[1:]):
                step.say("s.discard_changes", _DELETE, "bad")
                reading.lose(step, "local_changes")
            else:
                reading.unread(step, "u.unknown", name=f"git checkout {words[1]}")
        else:
            found = rules()["programs"].get(f"git {sub}")
            if found:
                step.say(
                    f"p.{found}",
                    (
                        _NETWORK
                        if sub in ("push", "pull", "fetch", "clone")
                        else _WRITE if sub not in ("status", "log", "diff", "show") else _READ
                    ),
                )
            else:
                reading.unread(step, "u.unknown", name=f"git {sub}".strip())

    def _cloud(self, values: list[str], step: _Step, word_of: dict[int, ShellWord]) -> None:
        reading = self.reading
        valued = soft_confirm._VALUE_FLAGS["aws"]
        plain: list[tuple[int, str]] = []
        skip = False
        for i, value in enumerate(values):
            if skip:
                skip = False
            elif value in valued:
                skip = True
            elif value.startswith("-"):
                if plain[1:]:
                    break
            else:
                plain.append((i, value))
        command = " ".join(v for _, v in plain[:2])
        row = rules()["cloud"].get(f"aws {command}")
        for n, (i, _) in enumerate(plain[:2]):
            if i in word_of:
                tip = (
                    "p.cloud_delete"
                    if row and n == 1
                    else "w.cloud_service" if n == 0 else "w.cloud_action"
                )
                self.parts.append(_part(word_of[i], "del" if row and n == 1 else "kw", tip))
        if row and "--dryrun" not in values and "--dry-run" not in values:
            noun, flag = row
            targets: list[str] = []
            if flag:
                for i, value in enumerate(values):
                    if value != flag:
                        continue
                    for j in range(i + 1, len(values)):
                        if values[j].startswith("-"):
                            break
                        targets.append(values[j])
                        if j in word_of:
                            self.parts.append(_part(word_of[j], "st", "w.target"))
            else:
                targets = [v for _, v in plain[2:3]]
            known = [None if "$" in t else t for t in targets]
            many = noun == "files" and "--recursive" in values
            step.say(f"s.delete.{noun}", _DELETE, "bad", path=_names(targets) or "?")
            reading.lose(step, noun, 0 if many else _count(known))
        elif command:
            step.say("s.cloud_call", _CLOUD, name=command)
        else:
            step.say("p.aws", _CLOUD)

    def _remote(self, values: list[str], step: _Step) -> None:
        index = 0
        while index < len(values) and values[index].startswith("-"):
            index += 2 if values[index] in ("-i", "-p", "-o", "-l", "-F", "-L", "-J") else 1
        if index >= len(values):
            step.say("p.ssh", _NETWORK)
            return
        host, rest = values[index], " ".join(values[index + 1 :])
        self.reading.unread(step, "u.remote", name=host)
        if rest:
            self._inline_shell(rest, step)

    def _inline_shell(self, code: str, step: _Step) -> None:
        """Code inside one argument: its effects join the step, its text stays in place."""
        if self.depth >= 2:
            self.reading.unread(step, "u.nested")
            return
        saved = self.reading.folder
        inner = _Shell(code, self.reading, self.depth + 1, Numbering())
        entries = inner.steps()
        self.reading.folder = saved
        for entry in entries:
            step.bad = step.bad or bool(entry.get("bad"))
            for message in (entry["title"], *entry.get("notes", [])):
                rank = _DELETE if entry.get("bad") else _PROGRAM
                step.say(
                    message["k"],
                    rank,
                    message.get("tone", "bad" if entry.get("bad") else ""),
                    **message.get("a", {}),
                )

    def _inline_python(self, code: str, step: _Step) -> None:
        statements = read_python(code)
        if statements is None:
            self.reading.unread(step, "u.unreadable", name="python")
            return
        for statement in statements:
            for effect in statement.effects:
                if effect.rank >= _READ or effect.unchecked:
                    self._effect(effect, step)

    def _effect(self, effect: Effect, step: _Step) -> None:
        if effect.key == "unknown":
            # Below the recognised effects, so a delete or a remote command keeps the heading.
            self.reading.unchecked = True
            step.say("u.unknown", _PROGRAM + 1, "warn", name=effect.args["name"])
            return
        tone = "bad" if effect.noun else "warn" if effect.unchecked else ""
        step.say(f"c.{effect.key}", effect.rank, tone, **effect.args)
        if effect.noun:
            self.reading.lose(step, effect.noun)
        if effect.unchecked:
            self.reading.unchecked = True

    def _interpreter(
        self,
        command: ShellCommand,
        base: str,
        values: list[str],
        word_of: dict[int, ShellWord],
        step: _Step,
    ) -> None:
        reading = self.reading
        language = "python" if base == "python" else "shell"
        read = self._inline_python if language == "python" else self._inline_shell
        # Only what comes before the script (or the code) is the interpreter's.
        inline: int | None = None
        module: int | None = None
        script: tuple[int, str] | None = None
        if values == ["--version"] or (values == ["-V"] and language == "python"):
            # Prints and ends: it reads no code.
            step.say(f"p.{language}", _PROGRAM)
            return
        index = 0
        while index < len(values):
            value = values[index]
            if value == "-" or not value.startswith(("-", "+")):
                break
            if "i" in value and value != "-o":
                # Interactive: it goes on to read stdin, and may run start-up files.
                reading.unread(step, "u.from_input", name=base)
            if language == "python" and _PYTHON_FLAGS.fullmatch(value):
                if value.endswith("c"):
                    inline = index
                    break
                if value.endswith("m"):
                    module = index
                    break
                index += 1
            elif language == "python" and value in ("-W", "-X"):
                index += 2
            elif language == "shell" and _SHELL_FLAGS.fullmatch(value):
                if "c" in value:
                    inline = index
                    break
                index += 1
            elif (
                language == "shell"
                and value in ("-o", "-euo", "-eo")
                and values[index + 1 : index + 2]
                and values[index + 1] in _SHELL_OPTIONS
            ):
                index += 2
            else:
                reading.unread(step, "u.unknown", name=f"{base} {value}")
                return
        if inline is not None:
            word = word_of.get(inline + 1)
            code = _value(word) if word is not None else None
            step.say("s.inline", _PROGRAM)
            if code is None:
                reading.unread(step, "u.dynamic", name=word.raw if word else base)
            else:
                read(code, step)
            return
        if module is not None:
            reading.unchecked = True
            step.say(
                "u.project_code",
                _PROGRAM + 1,
                "warn",
                name=" ".join(values[module : module + 2]),
            )
            return
        if index < len(values) and values[index] != "-":
            script = (index, values[index])
        if script is not None:
            word = word_of.get(script[0])
            if word is not None:
                self._script(word, script[1], language, step)
            else:
                reading.unread(step, "u.script_unresolved", name=script[1])
            return
        body = _stdin_heredoc(command)
        if body is not None:
            if self.plain:
                step.say("s.inline", _PROGRAM)
                step.fold = (body.start, body.end)
            # A shell fed on stdin shares it with what it runs: a command can take part
            # of a later line, so no line after the first is sure, comments included.
            shared = language == "shell" and "\n" in body.body.strip()
            if not _as_written(command):
                reading.unread(step, "u.expanded")
            elif self.plain and not shared:
                find = python_comments if language == "python" else shell_comments
                self.skip += [(body.start + x, body.start + y) for x, y in find(body.body)]
            if shared or not self.plain:
                reading.unread(step, "u.from_input", name=base)
            read(body.body, step)
            self.bodies.append((body.start, body.end))
        else:
            reading.unread(step, "u.from_input", name=base)

    def _script(self, word: ShellWord, path: str, language: str, step: _Step) -> None:
        reading = self.reading
        self.parts.append(_part(word, "", "w.script"))
        step.say("s.run_script", _SCRIPT, name=path)
        entry: dict[str, Any] = {"name": path}
        step.scripts.append(entry)
        joined = "" if "$" in path or SUBST in path else reading.join(path)
        text: str | None = None
        reason = ""
        if self.depth:
            reason = "nested"
        elif not joined or not self.plain:
            reason = "written_unknown" if joined in reading.written else "unresolved"
        elif reading.dirty:
            # Something since the start may have rewritten it: the text on disk, or
            # written above, may not be what runs.
            reason = "written_unknown"
        elif joined in reading.written:
            text = reading.written[joined]
            reason = "" if text is not None else "written_unknown"
        else:
            reading.wanted.append(joined)
            found = reading.files.get(joined, Script(None, "unresolved"))
            text, reason = found
        if text is None:
            entry["reason"] = reason or "unresolved"
            reading.unread(step, f"u.script_{entry['reason']}", name=path)
            reading.dirty = True
            return
        # The script runs in its own process: what it defines ends with it.
        saved = (
            set(reading.functions),
            set(reading.aliases),
            reading.path_changed,
            reading.folder,
        )
        losses_before = dict(reading.losses)
        unchecked_before = reading.unchecked
        reading.unchecked = False
        if language == "python":
            entry["blocks"] = self._python_blocks(text, step)
        else:
            inner = _Shell(text, reading, self.depth + 1, Numbering())
            entry["blocks"] = [
                {
                    "title": e["title"],
                    "lines": e["lines"],
                    **({"notes": e["notes"]} if e.get("notes") else {}),
                    **({"bad": True} if e.get("bad") else {}),
                    **({"warn": True} if e.get("warn") else {}),
                }
                for e in inner.steps()
            ]
        (
            reading.functions,
            reading.aliases,
            reading.path_changed,
            reading.folder,
        ) = saved
        if reading.losses != losses_before:
            step.bad = True
        reading.unchecked = reading.unchecked or unchecked_before
        # A script that ran may have changed any file.
        reading.dirty = True

    def _python_blocks(self, text: str, step: _Step) -> list[dict[str, Any]]:
        statements = read_python(text)
        comments = python_comments(text)
        numbering = Numbering()
        if statements is None:
            self.reading.unread(step, "u.unreadable", name="python")
            return [
                {
                    "title": _msg("u.line_unknown"),
                    "lines": lines_of(text, 0, len(text), [], [], numbering),
                }
            ]
        offsets = [0]
        for line in text.split("\n"):
            offsets.append(offsets[-1] + len(line) + 1)
        firsts = [0] + [offsets[s.first - 1] for s in statements[1:]]
        blocks: list[dict[str, Any]] = []
        for statement, start, end in zip(statements, firsts, firsts[1:] + [len(text)]):
            inner = _Step()
            for effect in statement.effects:
                self._effect(effect, inner)
                if effect.rank >= _WRITE or effect.unchecked:
                    self._effect(effect, step)
            notes = sorted(inner.notes, key=lambda n: -n.rank)
            title = notes[0].msg if notes else _msg("u.line_unknown")
            block: dict[str, Any] = {
                "title": title,
                "lines": lines_of(text, start, min(end, len(text)), [], comments, numbering),
            }
            if len(notes) > 1:
                block["notes"] = [n.msg | ({"tone": n.tone} if n.tone else {}) for n in notes[1:]]
            if inner.bad:
                block["bad"] = True
            elif notes and notes[0].tone == "warn":
                block["warn"] = True
            blocks.append(block)
        return blocks


def raw_view(command: str) -> str:
    """The command as sent, with a line break after each live ``&&``, ``||`` or ``;``."""
    if len(command) > MAX_COMMAND:
        return command
    breaks: list[int] = []
    for part in read_commands(command, heredocs=True, nested=False):
        if part.separator in ("&&", "||", ";") and part.steps:
            at = command.find(part.separator, part.steps[-1].end)
            if at >= 0:
                breaks.append(at + len(part.separator))
    out, last = [], 0
    for at in breaks:
        rest = command[at:].lstrip(" \t")
        if rest and not rest.startswith("\n"):
            out.append(command[last:at] + "\n")
            last = len(command) - len(rest)
    out.append(command[last:])
    return "".join(out)


def _walk(
    command: str, files: Mapping[str, Script], locate: Callable[[str], str | None] | None
) -> tuple[_Reading, list[dict[str, Any]]]:
    if len(command) > MAX_COMMAND:
        raise _Too
    reading = _Reading(files=files, locate=locate)
    return reading, _Shell(command, reading, 0, Numbering()).steps()


def files_run(command: str) -> list[str]:
    """The script paths *command* runs that are not written by it, for the caller to
    read. Relative ones are from the folder the command starts in."""
    try:
        reading, _ = _walk(command, {}, None)
    except Exception:  # noqa: BLE001 -- no reading; the card shows the command raw
        return []
    return list(dict.fromkeys(reading.wanted))


def analyze(
    command: str,
    files: Mapping[str, Script] | None = None,
    locate: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """The card's reading of *command*. ``ok`` is False when it could not be broken
    into steps; the card then shows the command as sent."""
    try:
        reading, steps = _walk(command, files or {}, locate)
        if not steps:
            raise _Too
        losses = [{"noun": noun, "count": count} for noun, count in reading.losses.items()]
        return {
            "v": 1,
            "ok": True,
            "raw": raw_view(command),
            "steps": steps,
            "losses": losses,
            "unchecked": reading.unchecked,
        }
    except Exception:  # noqa: BLE001 -- a reading aid never stands in the way of a card
        return {"v": 1, "ok": False, "raw": command}
