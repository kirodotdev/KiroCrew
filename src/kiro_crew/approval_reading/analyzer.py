"""A shell command as steps: what each does, what cannot be undone, what was not read.

Pure: the command, the script texts the caller read and a program lookup go in, a
JSON-ready dict comes out. Messages are ids plus arguments; the screens word them.

The reading errs toward warning. A delete is reported whatever the program's name can
be trusted to mean, and anything not understood is "not checked", never harmless.
"""

from __future__ import annotations

import posixpath
import re
from typing import Any, Callable, Mapping, Sequence

from kiro_crew.security import soft_confirm
from kiro_crew.security.shell_commands import SUBST, HereDoc, ShellCommand, ShellWord, read_commands

from .also import RUNS_PROGRAM, also, wget_as_curl
from .calm import (
    calm_commands,
    look_of,
    place_of,
    safe_variable,
)
from .chips import chips, has_row, merged, option
from .destroys import _Destroys
from .functions import PassThrough, pass_throughs
from .paths import first_move, home_kept, literal_path, operands
from .python_code import Effect, read_python
from .sentences import MARK, Context, _split, describe
from .sentences import name as said_name
from .sentences import names as said_names
from .signs import scan_signs, with_signs
from .source import Numbering, Part, lines_of, python_comments, read_in_full, shell_comments
from .steps import (
    _DELETE,
    _NETWORK,
    _PROGRAM,
    _READ,
    _SCRIPT,
    _WRITE,
    Script,
    _action_first,
    _installed,
    _msg,
    _names,
    _Note,
    _part,
    _printed,
    _Reading,
    _short_flag,
    _shown,
    _Step,
    _value,
    _variable_path,
    full_path,
    rules,
)

#: Past either bound only the start of a command is read, up to ``MAX_SHELL``, and
#: the rest is said to be unexplained: reading it all takes over 50 ms. Here-document
#: bodies cost little, so they count only toward ``MAX_COMMAND``.
MAX_SHELL = 2_500
MAX_COMMAND = 32_000
#: More steps than this are shown raw, for the same reason.
MAX_STEPS = 300
#: Up to this long, the cloud catalog reads each step with all that came before it.
_PREFIX_READS = 4096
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
    "stdbuf": frozenset({"-i", "-o", "-e", "--input", "--output", "--error"}),
    "ionice": frozenset({"-c", "-n", "-p", "--class", "--classdata"}),
}
#: ``sed``'s edit in place, alone or ending a cluster, with its ending for a copy.
_IN_PLACE = re.compile(r"(?:-[nErsuz]*i(.*)|--in-place(?:=(.*))?)\Z")
#: Lines that say a command changes nothing.
_LOOKS = frozenset(
    {"s.try_copy", "s.try_delete", "s.try_add", "s.try_push", "s.try_commit", "s.try_cloud",
     "s.help_only"}
)  # fmt: skip
#: Programs with a line that says they only look, proven word by word.
#: Builtins that set a variable, for the shell or for what it starts.
_SETTERS = frozenset({"export", "declare", "typeset", "local", "readonly"})
#: Programs whose own work is project code this reading never opens.
_OPAQUE = frozenset(
    {
        "make",
        "npm_run",
        "npm_test",
        "npm_install",
        "pip_install",
        "pytest",
        "docker_run",
        "node",
        "npx",
    }
)
_ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\+?=(.*)$", re.DOTALL)
_PYTHON = re.compile(r"^python(\d(\.\d+)?)?$")
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
#: Writing to one of these overwrites nothing.
_SINKS = frozenset({"/dev/null", "/dev/stderr", "/dev/stdout"})
#: A name that stands alone, not inside a longer word.
_WHOLE = r"(?<![\w.-]){}(?![\w.-])"
_SPLIT = frozenset({";", "&&", "||", "\n", "&", ""})
_FIND_ACTIONS = frozenset({"-delete", "-exec", "-execdir", "-ok", "-okdir"})
_FIND_OUTPUTS = frozenset({"-fprint", "-fprint0", "-fprintf", "-fls"})
#: With one of these, ``find`` may print something other than the files it finds.
_FIND_NOT_LISTING = (
    _FIND_OUTPUTS
    | (_FIND_ACTIONS - {"-delete"})
    | frozenset({"-printf", "-ls", "-help", "--help", "-version", "--version", "-files0-from"})
)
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
#: Builtins that set variables and leave files alone.
_REBINDS = frozenset({"read", "unset", "declare", "local", "readonly", "typeset", "for"})
#: One backtick substitution. Matching left to right pairs the ticks.
_BACKTICKS = re.compile(r"`[^`]*`")


class _Too(Exception):
    """The command is past a bound; it is shown raw."""


def _glued_backtick(source: str) -> bool:
    """Whether a backtick substitution is part of a longer word, which the reader cuts."""
    return any(
        (m.start() and not source[m.start() - 1].isspace())
        or (
            m.end() < len(source) and not (source[m.end()].isspace() or source[m.end()] in ";&|)<>")
        )
        for m in _BACKTICKS.finditer(source)
    )


def _is_python(name: str) -> bool:
    return bool(_PYTHON.fullmatch(name))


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
        and any(w == "--stdin" or _short_flag(w, "S") for w in words)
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
    "stdbuf": re.compile(r"-[ioe].*|--(?:input|output|error)(?:=.*)?"),
    "ionice": re.compile(r"-[cnt].*|--(?:class|classdata)(?:=.*)?|--ignore"),
}
#: Programs not read here that run the command in their arguments.
_RUNS_ITS_WORDS = frozenset(
    {"chrt", "taskset", "flock", "strace", "watch", "unshare", "setpriv", "runuser", "doas"}
)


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


def _plain_values(source: str, top: list[ShellCommand]) -> dict[str, str]:
    """Variables the command surely set to plain text before anything could branch.

    Used only to tell which words name a cloud service and its operation, never
    to decide what is deleted, dry or allowed.
    """
    found: dict[str, str] = {}
    for command in top:
        if command.separator not in ("", ";", "\n", "&&"):
            break
        words = list(command.argv)
        if words and words[0].raw in _KEYWORDS:
            break
        match = _ASSIGNMENT.fullmatch(words[0].raw) if len(words) == 1 else None
        if not match:
            continue
        name, value = match.group(1), _value(words[0])
        once = len(re.findall(rf"(?<![\w$]){name}\+?=", source)) == 1
        changed = re.search(rf"\b(?:read|unset|for|getopts|printf)\b[^;\n|&]*\b{name}\b", source)
        if value is not None and once and not changed:
            found[name] = value.partition("=")[2]
    return found


def _flag_tip(program: str, raw: str) -> str:
    tip = rules()["flags"].get(program, {}).get(raw.split("=", 1)[0])
    return f"f.{tip}" if tip else ""


class _Shell(_Destroys):
    """One shell source (the command, inline code or a script) read in order."""

    def __init__(self, source: str, reading: _Reading, depth: int, numbering: Numbering) -> None:
        self.source = source
        self.reading = reading
        self.depth = depth
        self.numbering = numbering
        self.parts: list[Part] = []
        #: The meanings of options and values, laid over *parts* at the end.
        self.chips: list[Part] = []
        #: Where each span of *parts* first stands, filled up to ``indexed``.
        self.spans: dict[tuple[int, int], int] = {}
        self.indexed = 0
        #: ``first_move`` for each ``cd`` end and count of defined names.
        self.moves: dict[tuple[int, int], int] = {}
        self.bodies: list[tuple[int, int]] = []
        self.skip: list[tuple[int, int]] = []
        #: Where each command ends that ``find`` pipes its list into.
        self.found: set[int] = set()
        self.plain = False
        #: The text of a script file that runs on this host.
        self.local = False
        #: Whether the command that runs this text leaves a calm line possible,
        #: the commands here whose own pipe does, and whether this one's does.
        self.calm_around = True
        self.calm: frozenset[tuple[int, int]] = frozenset()
        self.command_calm = False

    # -- grouping ---------------------------------------------------------

    def _groups(self, top: list[ShellCommand]) -> list[list[ShellCommand]]:
        groups: list[list[ShellCommand]] = []
        split = True
        body_end = 0
        for command in top:
            if command.steps:
                if split and command.steps[0].start >= body_end:
                    groups.append([command])
                    body_end = 0
                else:
                    if not groups:
                        groups.append([])
                    groups[-1].append(command)
                body_end = max([body_end, *(d.end for d in command.heredocs)])
                split = False
            if command.separator in _SPLIT:
                split = True
        return groups

    def steps(self) -> list[dict[str, Any]]:
        every = list(read_commands(self.source, heredocs=True))
        top = list(read_commands(self.source, heredocs=True, nested=False))
        # The character that marks a worded name in a line: text holding it is shown raw.
        if MARK in self.source or _glued_backtick(self.source):
            # A backtick cuts a word short, so no name after it can be trusted.
            raise _Too
        groups = self._groups(top)
        self.calm = calm_commands(top) if self.calm_around else frozenset()
        self.reading.steps += len(groups)
        if self.reading.steps > MAX_STEPS:
            raise _Too
        if not read_in_full(self.source, top):
            # Part of the text belongs to no command read here: show it all, claim nothing.
            raise _Too
        self.skip = shell_comments(self.source, top)
        self.found = {
            after.steps[-1].end
            for before, after in zip(top, top[1:])
            if before.separator == "|" and after.steps and _lists_files(before)
        }
        if self.depth == 0:
            self.reading.values = _plain_values(self.source, top)
        # A script file defines its functions the way the command does.
        through = (
            pass_throughs(self.source, _heads(top), self.skip)
            if self.depth == 0 or self.local
            else {}
        )
        # A definition is one step, however many commands its braces hold.
        joined: list[list[ShellCommand]] = []
        for group in groups:
            at = group[0].steps[0].start
            if joined and any(f.start < at < f.end for f in through.values()):
                joined[-1] = [*joined[-1], *group]
            else:
                joined.append(group)
        groups = joined
        literal = bytearray(len(self.source))
        for command in top:
            for character in command.steps:
                if not character.active:
                    size = character.end - character.start
                    literal[character.start : character.end] = b"\1" * size
            for doc in command.heredocs:
                literal[doc.start : doc.end] = b"\1" * (doc.end - doc.start)
        # A body is certain only at the top, in a plain command with no substitution.
        self.plain = self.depth == 0 and len(every) == len(top) and _plain(top)
        signs = self._signs(top, every, through)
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
        defining: list[dict[str, Any]] = []
        for start, end in zip(starts, ends):
            step = _Step()
            inside = [c for c in every if c.steps and start <= c.steps[0].start < end]
            nouns_before = dict(self.reading.losses)
            for command in inside:
                at = command.steps[0].start
                defined = next((f for f in through.values() if f.start <= at < f.end), None)
                if defined:
                    # The body is not run here; the calls below are read instead.
                    if defined.name not in step.defines:
                        step.defines.append(defined.name)
                        written = re.findall(_WHOLE.format(re.escape(defined.name)), self.source)
                        kind = (defined.hides or "same") if len(written) > 1 else "unused"
                        step.say(f"s.function_{kind}", _PROGRAM)
                    continue
                called, handed = _called(command, through)
                if not called:
                    self._command(command, step)
                else:
                    noted = len(step.notes)
                    self._command(handed, step)
                    for note in step.notes[noted:]:
                        # A call that redirects also changes a file: claim nothing hidden.
                        if called.hides and not note.tone and not command.redirects:
                            note.msg["q"] = called.hides
                if self.depth == 0 and self.reading.moved:
                    self.reading.adrift |= command.separator not in ("", "&&", "|")
            # A line with no hit as a whole has none to place, so its prefixes are
            # not read: reading each would cost the square of its length.
            if len(self.source) <= _PREFIX_READS and soft_confirm.matching_hits(self.source):
                hits = soft_confirm.matching_hits(self.source[:end])
                new = hits[hits_before:]
                hits_before = max(hits_before, len(hits))
            else:
                new = soft_confirm.matching_hits(self.source[start:end])
                hits_before += len(new)
                if end == len(self.source):
                    # What only the whole command shows is named on the last step.
                    new += soft_confirm.matching_hits(self.source)[hits_before:]
            if self.reading.losses == nouns_before:
                # The catalog of irreversible cloud commands saw one this table
                # did not (a wrapper, a variable, a service with no row here).
                for hit in new:
                    name = " ".join([hit.row.cli, *hit.row.service])
                    step.say("s.cloud_irreversible", _DELETE, "bad", name=name)
                    self.reading.lose(step, "cloud_resource")
            # With nothing to warn of, the lines follow the order things happen in.
            toned = any(n.tone for n in step.notes)
            notes = sorted(step.notes, key=lambda n: -n.rank) if toned else list(step.notes)
            parts = with_signs(
                merged([p for p in self.parts + self.chips if p.end > start and p.start < end]),
                [s for s in signs if start <= s.start < end],
            )
            lines = lines_of(
                self.source,
                start,
                end,
                parts,
                self.skip,
                self.numbering,
                self.bodies,
                literal,
            )
            if not lines and not notes:
                continue
            if (
                not notes
                and out
                and self.source[start:end].strip().rstrip(";") in ("}", "done", "fi")
            ):
                # A closing word ends the step above; it is no step of its own.
                out[-1]["lines"] += lines
                continue
            if not step.bad:
                notes = _action_first(notes)
            title = notes[0] if notes else _Note(_msg("s.control"), 0)
            entry: dict[str, Any] = {"title": title.msg, "lines": lines}
            if step.defines:
                defining.append(entry)
            if title.tone == "warn":
                entry["warn"] = True
            if step.bad:
                entry["bad"] = True
            rest = [{**n.msg, "tone": n.tone} if n.tone else n.msg for n in notes[1:]]
            if rest:
                entry["notes"] = rest
            if step.scripts:
                entry["scripts"] = step.scripts
            if step.fold:
                inner = [ln["n"] for ln in lines if ln.get("indent")]
                if len(inner) > FOLD_LINES:
                    entry["fold"] = [inner[0], inner[-1]]
            out.append(entry)
        # A shortcut's definition is no step of the work: it is explained last.
        return [e for e in out if e not in defining] + defining

    def _signs(
        self,
        top: list[ShellCommand],
        every: list[ShellCommand],
        through: Mapping[str, PassThrough],
    ) -> list[Part]:
        """A part for each shell sign and each written name of a helper."""
        calls: dict[str, list[list[str]]] = {name: [] for name in through}
        names = [(self.source.index(n, f.start), n) for n, f in through.items()]
        for command in every:
            called, handed = _called(command, through)
            if called:
                calls[called.name].append([w.raw for w in handed.argv if w.raw not in _KEYWORDS])
                name = next(w for w in command.argv if w.raw not in _KEYWORDS)
                names.append((name.start, called.name))
        # A here-document's body is its reader's input, not shell read here.
        docs = [(d.start, d.tail if d.tail > d.end else d.end) for c in top for d in c.heredocs]
        values = self.reading.values if self.depth == 0 else {}
        return scan_signs(self.source, sorted(self.skip + docs), values, through, calls, names)

    # -- one command ------------------------------------------------------

    def _command(self, command: ShellCommand, step: _Step) -> None:
        reading = self.reading
        self.command_calm = place_of(command) in self.calm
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
        if len(argv) > 3 and argv[0].raw == "for" and argv[2].raw == "in":
            listed = said_names([_shown(w) for w in argv[3:]])
            reading.loops[argv[1].raw] = listed
            self.chips.append(option(argv[1], "loop_name"))
            self.chips += chips("for", [_shown(w) for w in argv[3:]], argv[3:])
            step.say("d.each", _READ, path=listed)
            argv = []
        elif argv and argv[0].raw in ("for", "case", "function", "select"):
            step.say("s.control", _READ)
            argv = []
        assigned: list[tuple[str, ShellWord]] = []
        while argv and (match := _ASSIGNMENT.fullmatch(argv[0].raw)):
            assigned.append((match.group(1), argv[0]))
            argv.pop(0)
        for name, word in assigned:
            if "$" not in word.raw and "`" not in word.raw:
                profile = re.fullmatch(
                    r"--profile[= ](\S+)", (_value(word) or "").partition("=")[2]
                )
                self.chips.append(
                    option(word, "account", name=profile[1])
                    if profile
                    else option(word, "saved", name=name)
                )
            reading.configured = True
            reading.odd = reading.odd or not safe_variable(name)
            if RUNS_PROGRAM.fullmatch(name):
                reading.unread(step, "u.unknown", name=name)
            if name in ("PATH", "BASH_ENV", "LD_PRELOAD", "PYTHONPATH"):
                reading.path_changed = True
                step.say("s.path_changed", _PROGRAM, "warn", name=name)
            if not argv:
                step.say("s.define", 10, name=name)
        before = len(step.notes)
        self._redirects(command, argv, step)
        redirected = step.notes[before:]
        del step.notes[before:]
        if argv:
            self._paths(argv)
            self._program(command, argv, step, wrapped=False)
        step.notes += redirected

    def _redirects(self, command: ShellCommand, argv: list[ShellWord], step: _Step) -> None:
        reading = self.reading
        redirects = command.redirects
        if not redirects:
            return
        words = command.words
        body = _stdin_heredoc(command)
        if not (
            body is not None
            and len(redirects) == 2
            and [w.raw for w in argv] in (["cat"], ["cat", "-"])
            and _as_written(command)
            # Only this shape: the heredoc feeds stdin and stdout goes to this file.
            and re.fullmatch(
                r"0?<<(?!<)[^ ]* 1?>\|?[\w./-]*|1?>\|?[\w./-]* 0?<<(?!<)[^ ]*",
                " ".join(w.raw for w, _ in redirects),
            )
        ):
            body = None
        # Of several ">" for the same output only the last gets the text.
        ops = [operator.raw for operator, _ in redirects]
        outputs = [i for i, op in enumerate(ops) if re.match(r"(?:1?>(?!&)|&>)", op)]
        unused = set() if any(">&" in op for op in ops) else set(outputs[:-1])
        for number, (operator, target) in enumerate(redirects):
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
                named = _variable_path(target.raw) if target else None
                if named:
                    self._save(op, argv, body, step, named[1])
                else:
                    step.say("s.write_unknown", _WRITE)
                reading.dirty = True
                continue
            if not path or path.isdigit() or path == "-" or path in _SINKS:
                continue
            append = ">>" in op
            if number in unused:
                key = "s.opened_only" if append else "s.emptied"
                step.say(key, _WRITE, path=said_name(path))
                reading.written[reading.join(path)] = None
                reading.dirty = True
                continue
            self._save(op, argv, body, step, path)
            if target:
                self.parts.append(
                    _part(target, "", "w.append_to" if append else "w.write_to", path=path)
                )
                self._mark(target, wrote=True)
            if body is not None and self.plain and path.endswith((".sh", ".py")):
                # Written text that is code: its comments go, as in any other code.
                find = python_comments if path.endswith(".py") else shell_comments
                self.skip += [(body.start + a, body.start + b) for a, b in find(body.body)]
                self.bodies.append((body.start, body.end))
            # The text is the file's only if the write surely ran before anything else:
            # an earlier command can skip it or forbid it, and ``&`` can race it.
            sure = (
                self.depth == 0
                and words[0].raw == "cat"
                and not self.source[: command.steps[0].start].strip()
                and command.separator not in ("&", "|", "|&")
            )
            joined = reading.join(path)
            if not joined:
                reading.dirty = True
            else:
                kept = sure and not append
                reading.written[joined] = body.body if body is not None and kept else None

    def _save(
        self, op: str, argv: list[ShellWord], body: HereDoc | None, step: _Step, path: str
    ) -> None:
        """The line for a redirect of *argv*'s result into *path*."""
        append = ">>" in op
        said = said_name(path)
        program = _value(argv[0]) if argv else None
        if program in ("echo", "printf"):
            self._wrote_text(_printed(program, [_shown(w) for w in argv[1:]]), append, said, step)
        elif argv and body is None and not op.startswith("2"):
            step.say("s.add_result" if append else "s.save_result", _WRITE, path=said)
        else:
            key = "s.append" if append else "s.write_file"
            if not append and path.endswith((".sh", ".py")):
                key = "s.write_script"
            step.say(key, _WRITE, path=said)

    def _wrote_text(self, text: str, append: bool, path: str, step: _Step) -> None:
        """The line for *text* going into the file *path*."""
        verb = "append" if append else "write"
        if text:
            step.say(f"s.{verb}_text", _WRITE, text=text, path=path)
        else:
            step.say(f"s.{verb}_some_text", _WRITE, path=path)

    def _folder_kept(self, word: ShellWord) -> bool:
        """Whether a relative path at *word* is still read from ``reading.folder``."""
        reading = self.reading
        # "" is the folder the call starts in, which no reader knows for sure.
        if not reading.folder or reading.adrift:
            return False
        key = (reading.cd_end, len(reading.functions) + len(reading.aliases))
        if key not in self.moves:
            defined = reading.functions | reading.aliases
            self.moves[key] = first_move(self.source, reading.cd_end, defined)
        return word.start <= self.moves[key]

    def _mark(self, word: ShellWord, *, wrote: bool = False) -> None:
        """Mark *word* as a file the card may preview, when which file is certain."""
        reading = self.reading
        path = literal_path(word, _value(word), self.source)
        # A script file on this host: its own absolute paths are certain. Deeper code
        # may run elsewhere (``ssh``), so it marks nothing.
        if not path or (self.depth and not (self.local and path.startswith("/"))):
            return
        if not path.startswith(("/", "~")) and not self._folder_kept(word):
            return
        joined = reading.join(path)
        if not joined:
            return
        while self.indexed < len(self.parts):
            part = self.parts[self.indexed]
            self.spans.setdefault((part.start, part.end), self.indexed)
            self.indexed += 1
        at = self.spans.get((word.start, word.end))
        if at is None:
            self.parts.append(Part(word.start, word.end, path=joined, wrote=wrote))
        else:
            part = self.parts[at]
            self.parts[at] = part._replace(path=joined, wrote=wrote or part.wrote)

    def _paths(self, argv: list[ShellWord]) -> None:
        """The operands of a known program, run by name: its files."""
        name = _value(argv[0]) or ""
        program = posixpath.basename(name)
        if name in self.reading.functions or name in self.reading.aliases:
            return
        args = argv[1:]
        if program == "cd" and len(args) == 1:
            if _past_cdpath(args[0].raw):
                self._mark(args[0])
            return
        for index in operands(program, [_shown(w) for w in args]):
            self._mark(args[index], wrote=program == "tee")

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
            folder = posixpath.dirname(found)
            if folder not in rules()["normal_dirs"] and not _installed(name, folder):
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
            step.say("s.call_function", _PROGRAM, "warn", name=name)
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
        values = [_shown(w) for w in args]
        usual = None
        if doubt and doubt[0] in ("u.local_program", "u.path_changed") and "/" not in name:
            usual = head
        if (
            doubt == ("u.local_program", name)
            and name in ("python", "python3")
            and values == ["--version"]
        ):
            doubt = None  # Prints and ends, whichever Python the path finds.
        if doubt:
            reading.unread(step, doubt[0], name=doubt[1])
        self._known(
            command,
            program,
            values,
            args,
            step,
            head=None if doubt else head,
            doubted=bool(doubt),
            usual=usual if doubt else None,
        )

    def _wrapped(
        self, command: ShellCommand, wrapper: str, args: list[ShellWord], step: _Step
    ) -> None:
        reading = self.reading
        takes = _WRAPPERS[wrapper]
        index = 0
        doubt = False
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
                doubt = True
            if raw in takes:
                index += 2
            elif raw.startswith("-") or (wrapper == "env" and _ASSIGNMENT.fullmatch(raw)):
                index += 1
            elif wrapper == "timeout" and re.fullmatch(r"[0-9.]+[smhd]?", raw):
                index += 1
            else:
                break
        own = args[:index]
        self.chips += chips(wrapper, [_shown(w) for w in own], own)
        if wrapper == "sudo":
            step.say("s.as_admin", _PROGRAM, "warn")
        if index < len(args):
            before = dict(reading.losses)
            self._program(command, args[index:], step, wrapped=True)
            # An option read wrongly makes its value look like the program.
            if doubt and reading.losses == before:
                self._hidden_removal(args[index + 1 :], step)
            if wrapper == "xargs":
                for noun in reading.losses:
                    reading.losses[noun] = 0
        elif wrapper == "sudo" and any(
            w.raw in ("--shell", "--login") or _short_flag(w.raw, "si") for w in args
        ):
            # With no program named, sudo starts a shell that runs what it is fed.
            reading.unread(step, "u.from_input", name="sudo")

    def _hidden_removal(self, args: list[ShellWord], step: _Step) -> None:
        """Name a delete that stands behind words this reading cannot follow."""
        if any(posixpath.basename(_shown(w)) in ("rm", "rmdir", "shred", "unlink") for w in args):
            step.say("s.delete_files", _DELETE, "bad")
            self.reading.lose(step, "files")

    def _takes_found(self, command: ShellCommand) -> bool:
        """Whether *command* surely reads the file list that ``find`` printed."""
        reading = self.reading
        return (
            command.steps[-1].end in self.found
            and "find" not in reading.functions | reading.aliases
            and not reading.path_changed
            # Another input, or ``-a list``, is read in place of the pipe.
            and not any("<" in op.raw for op, _ in command.redirects)
            and not any(w.raw.startswith(("-a", "--arg-file")) for w in command.argv)
        )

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
        usual: ShellWord | None = None,
    ) -> None:
        """Read *program* run with *values*; *args* are their words, to mark."""
        reading = self.reading
        table = rules()["programs"]
        base = "python" if _is_python(program) else program
        fed, reading.fed = reading.fed, None
        if base in ("echo", "printf") and command.separator == "|" and not command.redirects:
            reading.fed = _printed(base, values)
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
        if not doubted and (ident or base in ("aws", "git", "docker")):
            self.chips += chips(self._chip_key(base, values), values, args)
        if usual is not None and ident:
            # The words mean what they usually mean; this program may not.
            tips = [_part(usual, "kw", f"p.{ident}")]
            for i, value in enumerate(values):
                if i in word_of and word_of[i].raw.startswith("-"):
                    tip = _flag_tip(key if key in rules()["flags"] else base, value)
                    tips.append(_part(word_of[i], "fl", tip))
            tips += chips(self._chip_key(base, values), values, args)
            # What the program and its options usually do; a value is what it is.
            hedged = {usual.start} | {w.start for w in args if w.raw.startswith("-")}
            self.chips += [
                (
                    p._replace(tip="o.usually", args={**(p.args or {}), "of": p.tip})
                    if p.tip and p.start in hedged
                    else p
                )
                for p in merged(tips)
            ]
        for i, word in word_of.items():
            if word.raw[:1] in ("'", '"'):
                self.parts.append(_part(word, "st"))
        targets = [v for _, v in positional]
        if base == "awk" and any(re.search(r"system|[|>]", v) for v in values):
            reading.unread(step, "u.unknown", name=base)

        if base in ("alias",):
            reading.aliases.update(v.partition("=")[0] for v in values if "=" in v)
            step.say("s.define_alias", _PROGRAM, "warn")
        elif base in ("source", ".", "eval"):
            reading.path_changed = True
            # It may change folder.
            reading.folder = None
            reading.unread(
                step, "u.eval" if base == "eval" else "u.source", name=_names(values[:1])
            )
        elif base in _SETTERS:
            for value in values:
                variable = value.partition("=")[0].rstrip("+")
                if variable.startswith("-") and base != "export":
                    continue
                reading.odd = reading.odd or not safe_variable(variable)
                if RUNS_PROGRAM.fullmatch(variable):
                    reading.configured = True
                    reading.unread(step, "u.unknown", name=variable)
                if variable in ("PATH", "BASH_ENV", "LD_PRELOAD"):
                    reading.path_changed = True
                    step.say("s.path_changed", _PROGRAM, "warn", name=variable)
            if base == "export":
                step.say("p.export", 10)
            else:
                reading.unread(step, "u.unknown", name=base)
        elif base in ("pushd", "popd"):
            reading.folder = None
            # Bare, it goes back to a folder this reader does not keep.
            step.say("s.folder", 15, path=said_name(targets[0]) if targets else "-")
        elif base == "cd":
            target = targets[0] if targets else "-" if "-" in values else "~"
            unknown = "$" in target or target == "-" or SUBST in target
            unknown = unknown or (target.startswith("~") and not home_kept(self.source))
            unknown = unknown or not _past_cdpath(target)
            # zsh reads "cd old new" as a swap inside the current folder's name.
            unknown = unknown or len(targets) > 1
            # Quoted, a tilde is a folder of that name; a pattern may be any folder.
            unknown = unknown or bool(set("*?[{`") & set(target))
            if target.startswith("~") and targets:
                unknown = unknown or not any(
                    w.raw == "~" or w.raw.startswith("~/") for w in command.words
                )
            # Only a first "cd" surely runs, and in this shell.
            first = not self.source[: command.words[0].start].strip()
            first = first and command.separator not in ("|", "&")
            reading.folder = None if unknown or not first else (reading.join(target) or None)
            reading.moved = True
            reading.cd_end = command.words[-1].end
            step.say("s.folder", 15, path=said_name(target))
        elif not doubted and (look := self._proven(command)).startswith("s."):
            step.say(look, _READ)
        elif base == "python" or base in _SHELLS:
            self._interpreter(command, base, values, word_of, step)
        elif base == "aws":
            self._cloud(values, step, word_of, bool(self._proven(command)))
        elif base in ("rm", "unlink", "shred", "rmdir", "truncate"):
            self._remove(command, base, values, args, step)
        elif base == "docker" and self._docker_prune(values, step):
            pass
        elif base == "dd" and any(v.startswith("of=") and v[3:] not in _SINKS for v in values):
            path = next(v[3:] for v in values if v.startswith("of="))
            step.say("s.overwrite", _DELETE, "bad", path=said_name(_names([path])))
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
            step.say("s.show", _READ, path=said_name(values[0]))
        elif base == "set" and not doubted and values in (["-o", "noclobber"], ["-C"]):
            step.say("p.set_noclobber", _READ)
        elif base == "set" and not doubted and values in (["-e"], ["-euo", "pipefail"]):
            step.say("p.set_errexit", _READ)
        elif base == "set" and not doubted and values == ["-x"]:
            step.say("p.set_xtrace", _READ)
        elif base == "find" and any(v in _FIND_ACTIONS | _FIND_OUTPUTS for v in values):
            self._find(values, step)
            reading.dirty = True
        elif base == "git":
            self._git(command, values, step, ident)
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
            if values[:1] == ["rmi"]:
                noun = "image"
            self._describe(command, ident, values, step, _DELETE, "bad")
            reading.lose(step, noun)
        elif base == "tee":
            append = "-a" in values or "--append" in values
            if fed is not None:
                # The write says the text, so the line for the text alone goes.
                step.notes = [n for n in step.notes if n.msg["k"] != "d.text_in"]
            for path in targets:
                said = said_name(_names([path]))
                if fed is not None:
                    self._wrote_text(fed, append, said, step)
                else:
                    step.say("s.append" if append else "s.write_output", _WRITE, path=said)
                joined = reading.join(path)
                if joined:
                    reading.written[joined] = None
        elif base == "sed" and any(_IN_PLACE.match(v) for v in values):
            # The last one counts, and an empty ending keeps no copy.
            last = [m for v in values if (m := _IN_PLACE.match(v))][-1]
            key_ = "s.change_file_kept" if last[1] or last[2] else "s.change_file"
            scripted = ("-e", "-f", "--expression", "--file")
            flags, files = _split(values, scripted)
            if not set(scripted) & set(flags):
                files = files[1:]
            said = said_names(files) if _names(files) != "?" else said_name(_names(files[-1:]))
            step.say(key_, _WRITE, path=said)
        elif ident:
            if ident in _OPAQUE:
                reading.unchecked = True
                step.say("u.project_code", _PROGRAM + 1, "warn", name=key)
            rank = {"cp": _WRITE, "mv": _WRITE, "mkdir": _WRITE, "touch": _WRITE, "ln": _WRITE,
                    "chmod": _WRITE, "chown": _WRITE, "tar": _WRITE, "unzip": _WRITE,
                    "curl": _NETWORK, "scp": _NETWORK, "gh": _NETWORK, "echo": 5}.get(ident, _READ)  # fmt: skip
            if not doubted:
                said = _tar_mode(values) if ident == "tar" else ident
                given = wget_as_curl(values) if base == "wget" else values
                self._describe(command, said, given, step, _PROGRAM if ident in _OPAQUE else rank)
            if base == "rsync":
                self._copied_away(values, step)
        elif not doubted:
            reading.unread(step, "u.unknown", name=program)
            if base in _RUNS_ITS_WORDS:
                self._hidden_removal(args, step)
        if all(note.msg["k"] not in _LOOKS for note in step.notes):
            self._also(base, values, step)
        keeps = ident in _KEEPS_FILES or base in _REBINDS or base == "cd"
        if not keeps or (base == "sed" and any(_IN_PLACE.match(v) for v in values)):
            reading.dirty = True

    def _also(self, base: str, values: list[str], step: _Step) -> None:
        """The lines for what options add to what the program's name says."""
        for effect in also(base, values):
            if effect.unread:
                self.reading.unread(step, "u.unknown", name=effect.unread)
                continue
            if effect.key:
                rank, tone = (_DELETE, "bad") if effect.loses else (_WRITE, "")
                step.say(effect.key, rank, tone, **effect.args)
            if effect.loses:
                self.reading.lose(step, effect.loses)
            self.reading.dirty = True

    def _chip_key(self, base: str, values: list[str]) -> str:
        """The row of the chip table for *base*: git's is per subcommand."""
        if base != "git":
            return base
        words = [v for v in values if not v.startswith("-")]
        if "-C" in values and words:
            words = words[1:]
        key = f"git {words[0]}" if words else "git"
        return key if has_row(key) else "git"

    def _describe(
        self,
        command: ShellCommand,
        ident: str,
        values: list[str],
        step: _Step,
        rank: int,
        tone: str = "",
    ) -> None:
        """The line or lines for *ident*, with the names *values* give."""
        reading = self.reading
        context = Context(
            found=self._takes_found(command),
            saved=any(
                ">" in op.raw
                and not op.raw.startswith("2")
                and (target is None or target.raw not in _SINKS)
                for op, target in command.redirects
            ),
            fed=bool(command.heredocs),
            calm=bool(self._proven(command)),
            piped=command.separator in ("|", "|&"),
            made=frozenset(reading.made),
            loops=dict(reading.loops),
        )
        lines = describe(ident, values, context)
        if lines is None:
            step.say(f"p.{ident}", rank, tone)
            return
        for key, args in lines:
            step.say(key, rank, tone, **args)
        if context.found and ident not in ("tar_create", "xargs"):
            step.say("d.on_found", rank)
        if ident == "mkdir":
            reading.made.update(v.rstrip("/") for v in values if not v.startswith("-"))

    def _proven(self, command: ShellCommand) -> str:
        """The calm sentence *command* may be given, or ""."""
        reading = self.reading
        if not self.command_calm or reading.odd or reading.path_changed:
            return ""
        return look_of(command)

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
        saved = self.reading.folder, self.reading.cd_end
        inner = _Shell(code, self.reading, self.depth + 1, Numbering())
        inner.calm_around = self.command_calm
        entries = inner.steps()
        self.reading.folder, self.reading.cd_end = saved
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
        args = {key: said_name(value) for key, value in effect.args.items()}
        step.say(f"c.{effect.key}", effect.rank, tone, **args)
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
            step.say("p.python_version" if language == "python" else "p.shell", _PROGRAM)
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
        self._mark(word)
        step.say("s.run_script", _SCRIPT, name=said_name(path))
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
        elif not full_path(joined) or (not full_path(path) and not self._folder_kept(word)):
            # A shell that kept a folder from an earlier call runs another file.
            reason = "unresolved"
        else:
            reading.wanted.append(joined)
            found = reading.files.get(joined, Script(None, "unresolved"))
            text, reason = found.text, found.reason
            if found.crlf and language != "python":
                text, reason = None, "unresolved"
        # A relative name from a folder that is not certain gets its own words.
        if (
            reason == "unresolved"
            and not (full_path(path) or "$" in path or SUBST in path)
            and not (full_path(joined) and self._folder_kept(word))
        ):
            reason = "folder"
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
            reading.cd_end,
        )
        losses_before = dict(reading.losses)
        unchecked_before = reading.unchecked
        reading.unchecked = False
        if language == "python":
            entry["blocks"] = self._python_blocks(text, step)
        else:
            inner = _Shell(text, reading, self.depth + 1, Numbering())
            inner.local = True
            inner.calm_around = self.command_calm
            entry["blocks"] = [
                {
                    "title": e["title"],
                    "lines": e["lines"],
                    **({"notes": e["notes"]} if e.get("notes") else {}),
                    **({"bad": True} if e.get("bad") else {}),
                    **({"warn": True} if e.get("warn") else {}),
                    **({"uses": e["uses"]} if "uses" in e else {}),
                }
                for e in inner.steps()
            ]
        (
            reading.functions,
            reading.aliases,
            reading.path_changed,
            reading.folder,
            reading.cd_end,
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
            if not inner.bad:
                notes = _action_first(notes)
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


def _tar_mode(values: list[str]) -> str:
    """ "tar_create" or "tar_extract" when the flags say which, else "tar"."""
    flags = "".join(v[1:] for v in values if v.startswith("-") and not v.startswith("--"))
    if values and not values[0].startswith("-"):
        flags += values[0]
    creates = "c" in flags or "--create" in values
    extracts = "x" in flags or "--extract" in values or "--get" in values
    if creates == extracts:
        return "tar"
    return "tar_create" if creates else "tar_extract"


def _lists_files(command: ShellCommand) -> bool:
    """Whether *command* is a ``find`` that prints only the files it finds."""
    argv = list(command.argv)
    while argv and argv[0].raw in _KEYWORDS:
        argv.pop(0)
    if not argv or _value(argv[0]) != "find":
        return False
    # A word not known here could be an option that prints something else.
    values = [_value(word) for word in argv[1:]]
    if any(v is None or v in _FIND_NOT_LISTING for v in values):
        return False
    return all(
        f"{op.raw}{target.raw if target else ''}" == "2>/dev/null"
        for op, target in command.redirects
    )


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


def _past_cdpath(target: str) -> bool:
    """Whether ``cd`` *target* names its folder whatever ``CDPATH`` the shell holds."""
    return target in (".", "..") or target.startswith(("/", "./", "../", "~"))


def _heads(commands: Sequence[ShellCommand]) -> list[str]:
    """The word each command starts with, past keywords and assignments."""
    heads = []
    for command in commands:
        raws = [w.raw for w in command.argv]
        while raws and (raws[0] in _KEYWORDS or _ASSIGNMENT.fullmatch(raws[0])):
            raws.pop(0)
        if raws:
            heads.append(raws[0])
    return heads


def _called(
    command: ShellCommand, through: Mapping[str, PassThrough]
) -> tuple[PassThrough | None, ShellCommand]:
    """The pass-through function *command* calls, and the command it hands over."""
    argv = list(command.argv)
    while argv and argv[0].raw in _KEYWORDS:
        argv.pop(0)
    found = through.get(argv[0].raw) if argv and command.steps[0].start >= 0 else None
    if not found or command.steps[0].start < found.end or len(argv) < 2:
        return None, command
    # What "$@" runs is a command name: neither a keyword nor an assignment there.
    first = argv[1].raw
    if first in _KEYWORDS or first == "time" or _ASSIGNMENT.fullmatch(first):
        return None, command
    # Only the name goes: a redirection anywhere in the call still counts.
    name = argv[0]
    rest = command._replace(
        steps=tuple(s for s in command.steps if not name.start <= s.start < name.end)
    )
    return found, rest


def _too_long(command: str) -> bool:
    """Whether *command* is past what is read in a card's time."""
    if len(command) <= MAX_SHELL:
        return False
    # Without a here-document every character is shell text: no need to read it.
    if len(command) > MAX_COMMAND or "<<" not in command:
        return True
    parts = read_commands(command, heredocs=True, nested=False)
    bodies = sum(len(doc.body) for part in parts for doc in part.heredocs)
    return len(command) - bodies > MAX_SHELL


#: Words that open a block, wherever they stand: counting one too many only cuts less.
_OPENS = frozenset({"if", "for", "while", "until", "case", "select", "{"})
_CLOSES = frozenset({"fi", "done", "esac", "}"})
#: Words a closing word may stand after and still close.
_LEADS = frozenset({"then", "do", "else", "elif", "!", "time"})


def _head(command: str) -> str:
    """The whole top-level commands of *command* that end inside ``MAX_SHELL``; ""
    when there is none."""
    parts = list(read_commands(command[:MAX_SHELL], heredocs=True, nested=False))
    head = blocks = parens = ticks = tests = body = 0
    # The last part may be cut short, so no cut is made at its end.
    for part in parts[:-1]:
        raws = [word.raw for word in part.argv]
        blocks += sum(raw in _OPENS for raw in raws)
        for raw in raws:
            if raw in _CLOSES:
                blocks -= 1
            elif raw not in _LEADS:
                break
        tests += raws.count("[[") - raws.count("]]")
        parens += (part.separator == "(") - (part.separator == ")")
        ticks += part.separator == "`"
        for doc in part.heredocs:
            # A body nothing closed reaches past every cut.
            body = max(body, doc.tail if doc.tail > doc.end else MAX_SHELL + 1)
        if not part.steps or part.separator not in (";", "\n", "&&", "||"):
            continue
        end = part.steps[-1].end
        if not (blocks or parens or tests or ticks % 2) and end >= body:
            head = end
    return command[:head]


def _walk(
    command: str,
    files: Mapping[str, Script],
    locate: Callable[[str], str | None] | None,
    folder: str,
) -> tuple[_Reading, list[dict[str, Any]]]:
    source = _head(command) if _too_long(command) else command
    if command and not source:
        raise _Too
    reading = _Reading(files=files, locate=locate, folder=folder)
    numbering = Numbering()
    shell = _Shell(source, reading, 0, numbering)
    shell.calm_around = source == command
    steps = shell.steps()
    if source != command:
        reading.unchecked = True
        # What is not read may lose more, or something else: no list of losses is whole.
        reading.losses = {}
        # Every character counts as written: a blank line or an end space stays.
        written = bytearray(b"\1" * len(command))
        rest = lines_of(command, len(source), len(command), [], [], numbering, literal=written)
        steps.append({"title": _msg("u.line_unknown"), "lines": rest, "warn": True})
    return reading, steps


def files_run(command: str, folder: str = "") -> list[str]:
    """The script paths *command* runs that are not written by it, for the caller to
    read. *folder* is where the call runs, "" when that is not known."""
    try:
        reading, _ = _walk(command, {}, None, folder)
    except Exception:  # noqa: BLE001 -- no reading; the card shows the command raw
        return []
    return list(dict.fromkeys(reading.wanted))


def analyze(
    command: str,
    files: Mapping[str, Script] | None = None,
    locate: Callable[[str], str | None] | None = None,
    folder: str = "",
) -> dict[str, Any]:
    """The card's reading of *command*. ``ok`` is False when it could not be broken
    into steps; the card then shows the command as sent."""
    try:
        reading, steps = _walk(command, files or {}, locate, folder)
        if not steps:
            raise _Too
        losses = [{"noun": noun, "count": count} for noun, count in reading.losses.items()]
        return {
            "v": 1,
            "ok": True,
            "raw": command if _too_long(command) else raw_view(command),
            "command": command,
            "steps": steps,
            "losses": losses,
            "unchecked": reading.unchecked,
        }
    except Exception:  # noqa: BLE001 -- a reading aid never stands in the way of a card
        return {"v": 1, "ok": False, "raw": command}
