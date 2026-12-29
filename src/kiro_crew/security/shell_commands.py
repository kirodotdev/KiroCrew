"""A quote-aware reader of a shell command line, one command at a time.

It walks the text with the shared quote machine
(:func:`shell_normalizer._iter_shell_chars`) and keeps the two facts a dequoted
token list drops: which characters were quoted, and where a live control operator
ends a command even when it is glued to a word (``a&&rm``). Each
:class:`ShellCommand` carries its steps (raw text, raw offsets, quote state), the
words built from them, its redirections, and the separator that ended it.

A reader, not a parser: it expands and evaluates nothing. By default it stops at a
live ``<<`` because a heredoc body is data; with ``heredocs=True`` it hands each body
to its command as a :class:`HereDoc` and reads on. A ``$(…)`` or backtick body inside double
quotes is read as commands of its own (listed before the command holding it), and
that command keeps one :data:`SUBST` step in its place.
"""

from __future__ import annotations

import re
from typing import Callable, NamedTuple

from . import shell_normalizer as _shell
from . import shell_normalizer_walk as _walk

# One gate call's payloads per frame text are kept in ``_CALL_VIEWS`` under the plain
# text; ``shell_normalizer._shell_payload_walk`` keeps its frames there under tuple keys.
from .call_views import (  # noqa: F401  (also served to importers)
    _CALL_VIEWS,
    once_per_call,
    sharing_views,
)
from .deny_gate_nesting import _MAX_SUBSTITUTION_DEPTH

#: The step standing for a substitution read on its own: it may expand to nothing.
SUBST = "\1"
#: Live characters that end a command: ``;`` ``&`` ``|`` newline, a backtick or a paren.
_CUT_CHARS = frozenset(";&|\n`()")
#: Doubled, these end one command as one operator (``&&``, ``||``).
_DOUBLED = frozenset("&|")
_BLANKS = frozenset(" \t")
#: The walks and heredoc re-reads (:func:`_reader_close`) one read a caller starts is charged, in
#: characters per character of its text plus a floor, so a line of many substitutions stays
#: linear; past it a double-quoted ``$(`` closes with the paren walk alone, as before.
_REREAD_PER_CHAR, _REREAD_FLOOR = 8, 8192


class ShellStep(NamedTuple):
    """One step of a command: a character, an escape pair, or a :data:`SUBST`."""

    #: Raw offsets in the text handed to :func:`read_commands`.
    start: int
    end: int
    #: The raw text consumed (``SUBST`` for a substitution).
    text: str
    #: The significant character: for an escape pair, the character escaped.
    char: str
    #: Quote state after this step: 0 normal, 1 single-quoted, 2 double-quoted.
    state: int
    #: Live shell syntax: unquoted and unescaped.
    active: bool
    #: The first character of a live redirection operator (``>``, ``2>``'s ``>``).
    redirect: bool


class ShellWord(NamedTuple):
    """One word of a command: the steps between live blanks."""

    steps: "tuple[ShellStep, ...]"

    @property
    def raw(self) -> str:
        return "".join(step.text for step in self.steps)

    @property
    def start(self) -> int:
        return self.steps[0].start

    @property
    def end(self) -> int:
        return self.steps[-1].end

    @property
    def quoted(self) -> "tuple[bool, ...]":
        """Per step: True where it is not live syntax (quoted, escaped or a closing quote)."""
        return tuple(not step.active for step in self.steps)

    @property
    def is_redirect(self) -> bool:
        return any(step.redirect for step in self.steps)

    @property
    def wants_target(self) -> bool:
        """A redirection whose operator ends the word, so the next word is its target."""
        at = next((i for i, step in enumerate(self.steps) if step.redirect), None)
        if at is None:
            return False
        rest = self.steps[at + 1 :]
        return all(step.active and step.char in "<>&|" for step in rest)


class HereDoc(NamedTuple):
    """One here-document body, read with ``heredocs=True``."""

    #: The body text, without its tag line.
    body: str
    #: Raw offsets of the body in the text handed to :func:`read_commands`.
    start: int
    end: int
    #: The tag was quoted (``<<'EOF'``, ``<<\\EOF``): the body expands nothing.
    quoted: bool
    #: Raw offset past the tag line that closed the body; ``end`` when nothing closed it.
    tail: int = -1
    #: The ``<<`` was held inside an open ``$(( ))`` / ``(( ))`` arithmetic span and
    #: only became a body because the span was still open at a newline (the reader's
    #: conservative multiline-arithmetic reading). Inside arithmetic ``<<`` is a left
    #: SHIFT, not a here-document, so this body is a fiction bash never reads.
    arith_held: bool = False


class ShellCommand(NamedTuple):
    """One command: its steps and the live separator that ended it (``""`` at the end)."""

    steps: "tuple[ShellStep, ...]"
    #: ``;`` ``&`` ``&&`` ``|`` ``||`` ``\\n`` a backtick or paren, ``<<`` where a
    #: heredoc stopped the read, or ``""`` at the end of the text.
    separator: str
    #: The here-documents this command reads, in order (only with ``heredocs=True``).
    heredocs: "tuple[HereDoc, ...]" = ()

    @property
    def words(self) -> "tuple[ShellWord, ...]":
        """Words split at live blanks and at a ``\\``-newline (bash drops it) before the first
        word; a live redirection starts its own word, keeping a standalone fd prefix glued."""
        words: list[tuple[ShellStep, ...]] = []
        word: list[ShellStep] = []
        for step in self.steps:
            if step.active and step.char in _BLANKS or step.text == "\\\n" and not (words or word):
                if word:
                    words.append(tuple(word))
                word = []
                continue
            if step.redirect and word and not _is_fd_prefix("".join(s.text for s in word)):
                words.append(tuple(word))
                word = []
            word.append(step)
        if word:
            words.append(tuple(word))
        return tuple(ShellWord(steps) for steps in words)

    @property
    def redirects(self) -> "tuple[tuple[ShellWord, ShellWord | None], ...]":
        """Each redirection word with its separate target word, if it takes one."""
        return self._parts()[1]

    @property
    def argv(self) -> "tuple[ShellWord, ...]":
        """The words left once every redirection and its target are stepped over."""
        return self._parts()[0]

    def _parts(
        self,
    ) -> "tuple[tuple[ShellWord, ...], tuple[tuple[ShellWord, ShellWord | None], ...]]":
        argv: list[ShellWord] = []
        redirects: list[tuple[ShellWord, ShellWord | None]] = []
        words = self.words
        i = 0
        while i < len(words):
            if words[i].is_redirect:
                target = words[i + 1] if words[i].wants_target and i + 1 < len(words) else None
                redirects.append((words[i], target))
                i += 2 if target is not None else 1
            else:
                argv.append(words[i])
                i += 1
        return tuple(argv), tuple(redirects)


def _is_fd_prefix(raw: str) -> bool:
    if raw.isdigit():
        return True
    name = raw[1:-1]
    return raw[:1] == "{" and raw[-1:] == "}" and name.isidentifier() and name.isascii()


@once_per_call(fresh=list)
def read_commands(
    command: str,
    track: bool = True,
    _base: int = 0,
    nested: bool = True,
    heredocs: bool = False,
    _paren_close: bool = False,
    _body_reads: bool = True,
) -> "list[ShellCommand]":
    """*command* as the commands a shell would run, in reading order.

    *track* follows open ``${…}`` / ``$[…]`` spans (opened by an odd run of live
    ``$``), inside which a ``#`` or ``<<`` is data; a caller that cannot trust that
    tracking reads the text both ways; *nested* False skips the commands of a quoted
    substitution body (its :data:`SUBST` step stays). A double-quoted ``$(…)`` ends
    where the paren walk ends it, or, when that walk proves no close (a quote or paren in
    a heredoc body inside it hid bash's), where bash ends it past the heredoc body
    (:func:`_reader_close`). Then each pipeline of the paren-walk reading that holds a
    command whose word starts (and, with *nested*, word ends), heredoc bodies or pipe
    this read's command at the same start lacks is listed after the line, so none is
    lost. The reads this one makes of a substitution body, and that close's own heredoc
    re-read, pass *_paren_close* and close with the paren walk alone, so the re-read
    never re-reads itself; that re-read is one flat pass, which also skips the
    substitutions in a body (*_body_reads*). *heredocs* reads past a live
    ``<<`` instead of stopping: each body goes to its command's :attr:`ShellCommand.heredocs`,
    and the substitutions in an unquoted body are read as commands of their own, listed
    after the line. With both, a ``$((…))`` / ``((…))`` span is tracked too: a ``<<`` in
    it is a shift, not a heredoc, once the span closes with ``))`` on the line of the
    ``<<``. Until then the ``<<`` is held as a heredoc, so a span that closes as two
    subshells, or is still open at the next newline, reads as if it were no span. The
    list is never empty: the last command holds whatever follows the last separator.
    """
    out: list[ShellCommand] = []
    steps: list[ShellStep] = []
    stop = ""
    in_redirect = False
    expansion: list[str] = []  # closers of open ``${…}`` / ``$[…]``
    pos, state = 0, 0
    pending: list[list] = []  # [owner index or None, tag, strip tabs, quoted] per ``<<``
    arith = track and heredocs
    frames: list[list] = []  # [kind, depth, held heredocs] per open paren
    fresh: "list | None" = None  # the frame the step before opened
    closing = odd_dollar = False
    budget = _REREAD_PER_CHAR * len(command) + _REREAD_FLOOR  # heredoc re-reads left
    moved = False  # a close past heredocs moved a substitution's end

    def cut(separator: str) -> None:
        nonlocal steps
        if not steps and separator in _DOUBLED and out and out[-1].separator == separator:
            out[-1] = out[-1]._replace(separator=separator * 2)
        else:
            out.append(ShellCommand(tuple(steps), separator))
        steps = []
        for doc in pending:
            doc[0] = len(out) - 1 if doc[0] is None else doc[0]

    while pos < len(command):
        text, resume, resume_state = command[pos:], len(command), 0
        dollars = 0  # live ``$`` run ending here: ``$$`` is the PID, never an opener
        for step in _shell._iter_shell_chars(text, state):
            at = _base + pos + step.offset
            dollars = dollars + 1 if step.active and step.char == "$" else 0
            if arith and not expansion and step.text != "\\\n":  # bash drops a continuation
                char, opened, fresh = (step.char if step.active else ""), fresh, None
                if closing:  # the ``)`` before closed the arithmetic's own depth
                    closing = False
                    held = frames.pop()[2]
                    if char == ")":
                        char = ""  # ``))`` ends it: its held ``<<`` were shifts
                        held_ids = {id(h) for h in held}
                        pending = [doc for doc in pending if id(doc) not in held_ids]
                    else:
                        frames.append(["(", 0, []])  # ``((a) …)``: two subshells
                top = frames[-1] if frames else ["", 0, []]
                if char == "(" and opened is not None:
                    opened[0] = "(("  # ``((`` or ``$((``
                elif char == "(" and (top[0] != "((" or odd_dollar):
                    frames.append(fresh := ["(", 0, []])
                elif char == "(":
                    top[1] += 1
                elif char == ")" and top[0] == "((":
                    top[1], closing = top[1] - bool(top[1]), not top[1]
                elif char == ")" and top[0] == "(" or char == "`" and top[0] == "`":
                    frames.pop()
                elif char == "`":
                    frames.append(["`", 0, []])
                odd_dollar = dollars % 2 == 1
            live_syntax = step.active and not expansion
            near = text[max(step.offset - 1, 0) : step.offset + 3]  # ``<<<`` takes one word
            if live_syntax and text.startswith("<<", step.offset) and "<<<" not in near:
                if not heredocs:
                    stop = "<<"
                    break
                pending.append([None, *_heredoc_tag(text, step.offset + 2)])
                if arith and frames and frames[-1][0] == "((":
                    frames[-1][2].append(pending[-1])  # a shift if the span closes first
            if live_syntax and step.char == "#" and _shell._opens_comment(text, step.offset):
                newline = text.find("\n", step.offset)  # a comment's quotes open nothing
                resume = len(command) if newline < 0 else pos + newline
                break
            if step.state == 2 and text.startswith("$(", step.offset):
                # bash reads "$(…)" from an unquoted start, then the double quote resumes
                body = text[step.offset + 2 :]
                close, proven = _shell._matching_close_paren(body, 0)
                if not _paren_close and not proven and budget > 0:
                    try:
                        past, past_proven, read = _reader_close(body)
                    except RecursionError:  # a caller already deep in the stack: the paren walk's
                        past, past_proven, read = close, False, budget
                    budget -= read
                    if past_proven:
                        close, proven, moved = past, True, True
                if nested:
                    inner = body[: close - 1 if proven else close]
                    out.extend(
                        read_commands(inner, track, at + 2, heredocs=heredocs, _paren_close=True)
                    )
                end = pos + step.offset + 2 + close
                steps.append(ShellStep(at, _base + end, SUBST, SUBST, 2, False, False))
                in_redirect = False
                resume, resume_state = end, 2
                break
            if step.state == 2 and step.char == "`" and len(step.text) == 1:
                # a backtick body in double quotes is read on its own, then the quote resumes
                closer = _shell._backtick_closer(text, step.offset + 1)
                closed = closer != -1
                end = closer + 1 if closed else len(text)
                if nested:
                    inner = text[step.offset + 1 : end - closed]
                    out.extend(
                        read_commands(inner, track, at + 1, heredocs=heredocs, _paren_close=True)
                    )
                steps.append(ShellStep(at, _base + pos + end, SUBST, SUBST, 2, False, False))
                in_redirect = False
                resume, resume_state = pos + end, 2
                break
            if track and dollars % 2 and text.startswith(("${", "$["), step.offset):
                expansion.append("}" if text[step.offset + 1] == "{" else "]")
            elif step.active and expansion and step.char == expansion[-1]:
                expansion.pop()
            redirect = False
            prev = steps[-1].char if steps else ""
            amp_opens = step.char == "&" and text.startswith(">", step.offset + 1)  # ``&>``
            if step.active and in_redirect and step.char + prev in ("&&", "&>", "&<", "|>"):
                pass  # ``2>&1`` duplicates, ``>|`` clobbers: one operator, no separator
            elif step.active and amp_opens and (steps or not out or out[-1].separator != "&"):
                redirect = in_redirect = True  # ``&>`` / ``&>>``; ``&&>`` stays a separator
            elif step.active and step.char in _CUT_CHARS:
                cut(step.char)
                in_redirect = False
                if step.char == "\n" and pending:  # the bodies start on the next line
                    # A ``<<`` still HELD in an open arithmetic span at this newline is
                    # a left shift the reader is about to read as a body only because
                    # the span never closed with ``))`` on the ``<<``'s line. Record
                    # which pending docs those are so the body-quote reset can skip
                    # them: escaping a quote inside such a fiction would reset a real
                    # command's quote after the arithmetic and over-refuse.
                    arith_held_ids = {id(doc) for frame in frames for doc in frame[2]}
                    for frame in frames:
                        frame[2] = []  # a held ``<<`` whose span is still open is a heredoc
                    resume = _read_bodies(
                        command,
                        pos + step.offset + 1,
                        pending,
                        out,
                        track,
                        _base,
                        arith_held_ids,
                        _body_reads,
                    )
                    pending = []
                    break
                continue
            elif step.active and step.char in "<>":
                redirect = not in_redirect  # a second operator char (``>>``) continues it
                in_redirect = True
            else:
                in_redirect = False  # past the operator, into the (glued) target or argv
            steps.append(
                ShellStep(
                    at, at + len(step.text), step.text, step.char, step.state, step.active, redirect
                )
            )
        pos, state = resume, resume_state
    out.append(ShellCommand(tuple(steps), stop))
    if moved:  # never read less than the paren walk alone: add what only that reading finds
        mine = {cmd.words[0].start: cmd for cmd in out if cmd.words}
        alone = read_commands(command, track, _base, nested, heredocs, _paren_close=True)
        for pipe in pipelines(alone):
            if any(
                cmd.words and not _covers(mine.get(cmd.words[0].start), cmd, nested) for cmd in pipe
            ):
                out += pipe
    return out


def _covers(mine: "ShellCommand | None", other: ShellCommand, ends: bool) -> bool:
    """*mine* has a word at each word start of *other* (with *ends*, also ending where it
    ends), each of its heredoc bodies, and its pipe if it has one."""
    if mine is None:
        return False
    words = {(word.start, word.end if ends else 0) for word in mine.words}
    docs = {(doc.start, doc.end) for doc in mine.heredocs}
    return (
        (mine.separator == "|" or other.separator != "|")
        and all((word.start, word.end if ends else 0) in words for word in other.words)
        and all((doc.start, doc.end) in docs for doc in other.heredocs)
    )


def _heredoc_tag(text: str, at: int) -> "tuple[str, bool, bool]":
    """``(tag, strip tabs, quoted)`` of the heredoc whose ``<<`` ends at *at*."""
    strip = text.startswith("-", at)
    at += strip
    while text[at : at + 1] in _BLANKS and at < len(text):
        at += 1
    end = at
    for ch in _shell._iter_shell_chars(text[at:]):
        if ch.active and (ch.char in _BLANKS or ch.char in _CUT_CHARS or ch.char in "<>"):
            break
        end = at + ch.offset + len(ch.text)
    raw = text[at:end]
    tokens = _shell._shell_tokens(raw)
    return (tokens[0] if tokens else ""), strip, any(c in raw for c in "'\"\\")


def _read_bodies(
    command: str,
    at: int,
    pending: "list[list]",
    out: "list[ShellCommand]",
    track: bool,
    base: int,
    arith_held_ids: "set[int] | None" = None,
    body_reads: bool = True,
) -> int:
    """Take each pending body from *at* up to its tag line, attach it to its command,
    read the substitutions of an unquoted one, and return the offset past the last tag line.

    *arith_held_ids* are the ``id()`` of the pending docs whose ``<<`` was a left shift
    held in an open arithmetic span (see the caller): their :class:`HereDoc` is marked
    ``arith_held`` so the body-quote reset skips the fiction."""
    for doc_entry in pending:
        owner, tag, strip, quoted = doc_entry
        held = arith_held_ids is not None and id(doc_entry) in arith_held_ids
        start = body_end = tail = at
        while at < len(command):
            newline = command.find("\n", at)
            end = len(command) if newline < 0 else newline
            line = command[at:end]
            while not quoted and newline >= 0 and (len(line) - len(line.rstrip("\\"))) % 2:
                newline = command.find("\n", end + 1)  # bash folds a backslash-newline first
                joined = len(command) if newline < 0 else newline
                line, end = line[:-1] + command[end + 1 : joined], joined
            if (line.lstrip("\t") if strip else line) == tag:
                body_end, tail, at = at, end, end + 1
                break
            at = end + 1
        else:
            body_end = tail = at = len(command)  # an unclosed body runs to the end, as in bash
        body = command[start:body_end]
        doc = HereDoc(body, base + start, base + body_end, quoted, base + tail, held)
        out[owner] = out[owner]._replace(heredocs=out[owner].heredocs + (doc,))
        if not quoted and body_reads:
            out.extend(_body_substitutions(body, base + start, track))
    return min(at, len(command))


def _body_substitutions(body: str, base: int, track: bool) -> "list[ShellCommand]":
    """The commands of each ``$(…)`` / backtick in an unquoted heredoc body, read once."""
    out: list[ShellCommand] = []
    for _start, _stop, inner_at, inner in _heredoc_body_substitutions(body):
        out.extend(read_commands(inner, track, base + inner_at, heredocs=True, _paren_close=True))
    return out


def _heredoc_body_substitutions(body: str) -> "list[tuple[int, int, int, str]]":
    """``(start, stop, inner_start, inner)`` of each ``$(…)`` / backtick in an unquoted
    heredoc body, in order; ``start:stop`` spans the opener to the closer. There a quote
    is a plain character and only a backslash escapes. The one scan of such a body: the
    ssh self-target floor (``argv_floor_ssh_bodies``) reads it too."""
    out: list[tuple[int, int, int, str]] = []
    i = 0
    while i < len(body):
        if body[i] == "\\":
            i += 2
        elif body.startswith("$(", i):
            rest = body[i + 2 :]  # the walk starts unquoted inside the substitution
            close, proven = _shell._matching_close_paren(rest, 0)
            out.append((i, i + 2 + close, i + 2, rest[: close - 1 if proven else close]))
            i += 2 + close
        elif body[i] == "`":
            closer = _shell._backtick_closer(body, i + 1)
            end = len(body) if closer < 0 else closer
            out.append((i, end + 1, i + 1, body[i + 1 : end]))
            i = end + 1
        else:
            i += 1
    return out


def pipelines(commands: "list[ShellCommand]") -> "list[list[ShellCommand]]":
    """*commands*, one :func:`read_commands` result, grouped into pipelines: a command joins
    the one before it when that one ended in ``|``, in ``|&`` (read as ``|`` then an empty
    ``&``), or opened the ``( … )`` group the pipe feeds (``| (sh)``)."""
    out: list[list[ShellCommand]] = []
    feeds = False
    for cmd in commands:
        if feeds:
            out[-1].append(cmd)
        else:
            out.append([cmd])
        feeds = cmd.separator == "|" or feeds and cmd.separator in ("&", "(") and not cmd.argv
    return out


def redirect_free_views(command: str) -> "list[str]":
    """Each command with a live redirection before an argv word, without its redirections:
    ``sh -c 2>/dev/null '<script>'`` runs ``<script>``. Read once per frame, without quoted
    substitution bodies (each is a frame of its own), and only when a ``<`` / ``>`` exists."""
    if "<" not in command and ">" not in command:
        return []
    folded = _shell._fold_line_continuations(command) if "\\\n" in command else command
    reads = [(folded, read_commands(folded, nested=False))]
    if any(cmd.separator == "(" for cmd in reads[0][1]):  # ``2>$(x)`` cut its command
        plain = without_substitutions(folded)
        reads.append((plain, read_commands(plain, nested=False)))
    return [
        " ".join(text[word.start : word.end] for word in argv)
        for text, commands in reads
        for argv, redirects in (cmd._parts() for cmd in commands)
        if redirects and argv and argv[-1].start > redirects[0][0].end
    ]


def redirect_hidden_payloads(command: str) -> "list[str]":
    """Each :func:`redirect_free_views` view's payloads, for a walk to add to its frame's."""
    cache = {} if (shared := _CALL_VIEWS.get()) is None else shared
    if command not in cache:
        views, nested = redirect_free_views(command), _shell._nested_shell_payloads
        cache[command] = [
            p for v in views for p in nested(_shell._shell_tokens(v), allow_join=False)
        ]
    return cache[command]


#: What closes each group opener: the separator ending ``( … )``, ``$( … )`` and a
#: backtick body, and the reserved word ending a ``{ …; }`` group or a compound command.
_GROUP_CLOSERS = {"(": ")", "`": "`", "{": "}", "if": "fi", "case": "esac"}
_GROUP_CLOSERS.update(dict.fromkeys(("for", "select", "while", "until"), "done"))


def xargs_pipelines(command: str) -> "list[tuple[str, str, int]]":
    """Each pipeline in *command*, cut out to be judged as a line: the text before its own
    first pipe, the text after it, and its number of pipes of its own. Whether it feeds
    ``xargs`` is the rebuild's to decide, on the words the shell would run.

    The xargs rebuild takes the piped words from the start of the text it reads, so a
    command chained in front (``echo x; echo <name> | xargs <kill>``) left the name out
    of the rebuilt argv. A pipeline is cut at the list separators of its own group, past
    the reserved words that keep command position (``then``, ``do``), so it reads as the
    line it would be typed alone; a compound command is one group, so its own separators
    end only the commands inside it, and its reserved words count only where a command
    starts; ``|&`` pipes like ``|``, and so does ``|`` before a newline. The text is read
    after the shell's line-continuation fold, so ``es\\`` + newline + ``ac`` is ``esac``.
    A pipeline nested more than ``_MAX_SUBSTITUTION_DEPTH`` groups deep is not cut: it
    is read only in the line around it, as before, so the cuts cost at most one more
    than that many times the line."""
    folded = _shell._fold_line_continuations(command) if "\\\n" in command else command
    views: list[tuple[str, str, int]] = []
    # per open group: item start, pipes, opener, 1st pipe, how many groups it is nested in
    groups: list[list] = [[-1, 0, "", 0, 0]]
    boundary = end = 0
    previous, branch_end = "", False  # the last separator; did it end a case branch (``;;``)

    def close(item: list) -> None:
        shallow = item[4] <= _MAX_SUBSTITUTION_DEPTH
        if item[1] and shallow and folded[item[0] : end].strip() != folded.strip():
            views.append((folded[item[0] : item[3]], folded[item[3] + 1 : end], item[1]))
        item[:2] = [-1, 0]

    unread: list[HereDoc] = []  # the unquoted bodies the next newline reads
    skip = 0  # the commands of their substitutions, which ``_read_bodies`` lists next
    for cmd in read_commands(folded, nested=False, heredocs=True):
        if skip:  # a command a heredoc body runs is not the next command of the line
            skip -= 1
            continue
        unread += [doc for doc in cmd.heredocs if not doc.quoted]
        if cmd.separator == "\n" and unread:
            skip = sum(len(_body_substitutions(d.body, d.start, True)) for d in unread)
            unread = []
        sep, at = cmd.separator, cmd.steps[-1].end if cmd.steps else boundary
        boundary = max(boundary, at + len(sep), *(doc.tail + 1 for doc in cmd.heredocs))
        if previous == "|" and sep in ("&", "\n") and not cmd.words:
            continue  # ``|&``, or the pipeline goes on past a newline
        last, after_branch = previous, branch_end
        previous, branch_end = sep, not cmd.words and last == sep == ";"
        piped = last == "|"
        for word in cmd.words:  # the leading words that open, close or keep a command
            # a compound keyword counts where a command starts, not past ``)`` (``$(date) for``)
            reserved = piped or groups[-1][0] < 0 or word.raw in ("{", "}")
            if reserved and word.raw == _GROUP_CLOSERS.get(groups[-1][2]):
                close(groups.pop())
            elif reserved and word.raw in _GROUP_CLOSERS:
                groups[-1][0] = word.start if groups[-1][0] < 0 else groups[-1][0]
                groups.append([-1, 0, word.raw, 0, len(groups)])
            elif groups[-1][0] >= 0 or word.raw not in _shell._KEEPS_COMMAND_POSITION:
                groups[-1][0] = word.start if groups[-1][0] < 0 else groups[-1][0]
                break
        end = at
        # a ``(`` right after ``in`` or ``;;`` opens a case pattern, not a subshell
        after_in = cmd.words[-1].raw == "in" if cmd.words else after_branch
        pattern = groups[-1][2] == "case" and after_in
        if sep == _GROUP_CLOSERS.get(groups[-1][2]):
            close(groups.pop())
        elif sep == "`" or sep == "(" and not pattern:
            groups[-1][0] = at if groups[-1][0] < 0 else groups[-1][0]
            groups.append([-1, 0, sep, 0, len(groups)])
        elif sep == "|":
            groups[-1][3] = groups[-1][3] if groups[-1][1] else at
            groups[-1][1] += 1
        else:
            close(groups[-1])
    return views


def xargs_handed_on(head: str) -> "list[str]":
    """The words of *head*, a cut pipeline's text before its own first pipe, as the line's
    own rebuild chain hands them to the ``xargs`` after it: past each pipe nested in it,
    only the arguments of the command its ``xargs`` runs (``(echo a | xargs echo <name>)``
    hands on ``(echo a <name>)``), and nothing past an ``xargs`` that runs no command."""
    words: list[str] = []
    past = 0  # 1: past a nested pipe, 2: past its xargs, before the program that runs
    for word in _shell._self_tokens(head):
        if "|" in word:
            if past == 2:
                break
            past = 1
        elif past == 1 and _shell._program_basename(word) == "xargs":
            past = 2
        elif past == 2 and not word.startswith("-"):
            past = 0  # the program itself is not handed on
        elif not past:
            words.append(word)
    return words


def xargs_cut_rebuilds(command: str, made: "dict[tuple[str, str], str]") -> "list[tuple[str, int]]":
    """The xargs rebuild of each pipeline :func:`xargs_pipelines` cuts out of *command*,
    made at its own first pipe from what its first command hands on, with the pipes left
    in it. *made* keeps each rebuild once per walk: every enclosing ``$( )`` cuts it again."""
    rebuilds: list[tuple[str, int]] = []
    for head, tail, pipes in xargs_pipelines(command):
        if (head, tail) not in made:
            words = xargs_handed_on(head) + ["|"] + _shell._self_tokens(tail)
            made[head, tail] = _shell._xargs_reconstructed_command(words)
        rebuilds.append((made[head, tail], pipes - 1))
    return rebuilds


def without_substitutions(command: str) -> str:
    """*command* with each unquoted ``$(…)`` / ``<(…)`` / ``>(…)`` as the word ``_``, which
    :func:`read_commands` would cut (``bash -c 2>$(x) '<script>'``)."""
    out: list[str] = []
    pos = 0
    quote_at: "dict[int, tuple[int, bool]] | None" = None
    while True:
        steps = _shell._iter_shell_chars(command, 0, False, pos)
        opens = (s.offset for s in steps if s.active and s.char in "$<>")
        hit = next((at for at in opens if command.startswith("(", at + 1)), None)
        if hit is None:
            return "".join(out) + command[pos:]
        out.append(command[pos:hit] + "_")
        quote_at = quote_at or _walk._quote_states(command)
        pos = _shell._matching_close_paren(command, hit + 2, quote_at[hit + 2])[0]


def substitutions_read_out(command: str) -> str:
    """:func:`_spans_read_out`, then each program word bare (:func:`_program_words_bare`)."""
    return _program_words_bare(_spans_read_out(command))


#: What bash removes or rewrites in a word before it runs it: a ``$(…)`` or backtick span
#: (its output may be empty), a parameter (unset is empty) and an ANSI-C ``$'…'`` quote.
_WORD_EXPANSION_RE = re.compile(
    r"\$\([^()]*\)|`[^`]*`|\$\{[^{}]*\}|\$[A-Za-z_]\w*|\$'((?:[^'\\]|\\.)*)'"
)


def _bare_word(word: str, quote_blind: bool = False) -> str:
    """*word* with each expansion bash may make empty dropped and each ``$'…'`` decoded.
    A single-quoted or escaped ``$`` / backtick is literal and stays, unless *quote_blind*
    (the rm prefilter, which also reads a nested script's spans)."""
    from .shell_normalizer_escapes import _decode_ansi_c_body

    def bare(m: "re.Match[str]") -> str:
        return _decode_ansi_c_body(m.group(1)) if m.group(1) is not None else ""

    if quote_blind:
        return _WORD_EXPANSION_RE.sub(bare, word)
    live = {
        step.offset
        for step in _shell._iter_shell_chars(word)
        if step.char in "$`" and len(step.text) == 1 and step.state != 1
    }
    out, pos = [], 0
    for m in _WORD_EXPANSION_RE.finditer(word):
        if m.start() in live:
            out.append(word[pos : m.start()] + bare(m))
            pos = m.end()
    return "".join(out) + word[pos:]


def _program_words_bare(command: str) -> str:
    """*command* with each command's program word (past assignments and the launchers the
    rm floor walks, ``rm_floor._launched``) and, after the product CLI, its two subcommand
    words read bare (:func:`_bare_word`): ``kiro${x}crew st${x}op`` is ``kirocrew stop``,
    ``r$'\\x6d' -rf ~`` is ``rm -rf ~``. A word that holds no expansion stays as written, so
    a floor reading this view as well as *command* only adds refusals. A shell's ``-c``
    script is a payload the walks read on their own."""
    if "$" not in command and "`" not in command:
        return command
    edits: list[tuple[int, int, str]] = []
    for cmd in read_commands(command):
        words = cmd.argv
        i = 0
        while i < len(words) and _ASSIGNMENT_START_RE.match(command, words[i].start):
            i += 1
        names = [_bare_word(command[w.start : w.end]).strip("'\"") for w in words[i:]]
        from .rm_floor import _launched, _wrappers  # the rm floor imports this module

        launched = _launched(names, _wrappers())
        if not launched:
            continue  # the launchers run no program
        if launched == names[len(names) - len(launched) :]:
            i += len(names) - len(launched)  # else ``env -S`` rebuilt the words: read the first
        targets = [words[i]]
        program = _bare_word(command[words[i].start : words[i].end]).strip("'\"")
        if _shell._program_basename(program).lower() in ("kirocrew", "kiro-crew"):
            targets += [w for w in words[i + 1 : i + 3]]
        for word in targets:
            raw = command[word.start : word.end]
            if raw.startswith("-") or not ("$" in raw or "`" in raw):
                continue  # an option's value is data, not a subcommand
            bare = _bare_word(raw)
            # a word that is only an expansion keeps it (it may print a program name), and
            # a bare word that holds shell syntax is not spliced back as new syntax
            if bare.strip("'\"") and not _SYNTAX_CHARS & set(bare):
                edits.append((word.start, word.end, bare))
    # a substitution's own command is listed too: keep only the outermost edit of a span
    out, pos = [], 0
    for start, end, text in sorted(edits):
        if start >= pos:
            out.append(command[pos:start] + text)
            pos = end
    return "".join(out) + command[pos:]


#: What a bare word may not hold to be spliced back: it would read as new shell syntax.
_SYNTAX_CHARS = frozenset(" \t\n;&|<>()`$")


def _spans_read_out(command: str) -> str:
    """*command* with each ``$(…)`` / backtick span whose output is known read as that
    output: an empty body, ``true`` or ``:`` prints nothing (``$HOME$()``), one ``echo`` of
    plain words prints them (``$(echo ~)``), and ``printf`` of one word prints it. A span in
    a command's program word, double-quoted too, is dropped whatever it runs
    (``r$(true; true)m``, ``r"$(true)"m``), since the word may then spell a program the
    floors read. Any other span stays as written (``$(go env GOCACHE)/*`` names a real
    folder), so a floor reading this view as well as *command* only adds refusals.
    """
    out: list[str] = []
    pos = 0
    quote_at: "dict[int, tuple[int, bool]] | None" = None
    # the word holding a span, read in one pass over the text between spans: where it
    # starts, and the last non-blank character before it
    scanned, word_start, before_word, last_mark = 0, 0, "", ""
    resume = 0  # the quote state past the last span: inside its double quotes, or none
    while True:
        steps = _shell._iter_shell_chars(command, resume, False, pos)
        hit = next(
            (
                s.offset
                for s in steps
                if (s.active or s.state == 2)
                and (s.char == "`" and s.active or command.startswith("$(", s.offset))
                and not command.startswith("$((", s.offset)  # arithmetic prints a number
            ),
            None,
        )
        if hit is None:
            return "".join(out) + command[pos:]
        quote_at = quote_at or _walk._quote_states(command)  # once per call
        for i in range(scanned, hit):
            ch = command[i]
            if ch in _WORD_ENDS:
                word_start, before_word = i + 1, last_mark if ch in " \t" else ch
            if ch not in " \t":
                last_mark = ch
        if command[hit] == "`":
            end = _shell._backtick_closer(command, hit + 1) + 1
            body = command[hit + 1 : end - 1]
        else:
            # bash reads a double-quoted ``"$(…)"`` from an unquoted start, as read_commands does
            at = (0, False) if quote_at[hit + 2][0] == 2 else quote_at[hit + 2]
            end, proven = _shell._matching_close_paren(command, hit + 2, at)
            end, body = (end, command[hit + 2 : end - 1]) if proven else (0, "")
        if end <= 0:  # no close: the rest is one open span, read as written
            return "".join(out) + command[pos:]
        quoted = quote_at.get(hit, (0, False))[0] == 2
        # shortcut: a span after a leading ``~`` is read out too, so ``~$(true)`` reads as
        # home although bash keeps that ``~`` literal; an over-refusal, kept on purpose
        printed = None if quoted else _printed_words(body)
        program_word = not before_word or before_word in _COMMAND_STARTS
        if printed is None and program_word and not _ASSIGNMENT_START_RE.match(command, word_start):
            printed = ""  # ``x=$(…)`` is an assignment, not the program word
        out.append(command[pos:hit] + (command[hit:end] if printed is None else printed))
        pos = scanned = end
        last_mark = command[end - 1]
        resume = 2 if quoted else 0


#: What ends a word, and what may sit before a command's program word ("" is the start).
_WORD_ENDS = frozenset(" \t\n;&|()")
_COMMAND_STARTS = frozenset("\n;&|(")


#: Plain word text an ``echo`` prints as written (no quote, glob or escape), which may
#: open with ``$HOME`` / ``${HOME}``: the read-out keeps it, and the floor reads it as home.
#: Any case, so a lower-cased walk reads the same frames as the line as written.
_PLAIN_WORD_RE = re.compile(r"(?=.)(?i:\$HOME(?!\w)|\$\{HOME\})?[~\w./@%+=:,-]*")


def _unquoted(word: str) -> "str | None":
    """*word* as the program receives it when it is plain, or one quoted plain word: a
    single-quoted one holding no ``~`` or ``$`` (literal text), a double-quoted one holding
    no ``~`` (bash expands no tilde there). Else None."""
    if len(word) > 1 and word[0] == word[-1] and word[0] in "'\"":
        inner = word[1:-1]
        if "~" in inner or word[0] == "'" and "$" in inner:
            return None
        word = inner
    return word if _PLAIN_WORD_RE.fullmatch(word) else None


def _printed_words(body: str) -> "str | None":
    """What a one-line substitution *body* prints when that is known, else None: nothing
    for an empty body, ``true``, ``:`` or ``printf ''``; the words of one ``echo`` of
    plain words; the word of ``printf <word>`` or ``printf %s <word>`` (no ``%`` in it).
    A word may be quoted (``printf '/'``, ``printf %s "$HOME"``) unless its quotes keep a
    ``~`` literal (a printed ``'~'`` is a folder named ``~``, not home)."""
    if "\n" in body.strip() or "\r" in body:
        return None  # a second command on the next line
    words = body.split()
    if not words or words in (["true"], [":"], ["printf", "''"], ["printf", '""']):
        return ""
    if words[0] == "printf" and len(words) in (2, 3):
        fmt = words[1][1:-1] if len(words) == 3 and words[1] in ("'%s'", '"%s"') else words[1]
        word = words[2] if len(words) == 3 and fmt == "%s" else words[1]
        if len(words) == 3 and fmt != "%s" or "%" in word:
            return None
        words = ["echo", word]
    plain = [_unquoted(w) for w in words[1:]]
    if words[0] != "echo" or any(w is None for w in plain):
        return None
    return None if any(w.startswith("-") for w in plain if w) else " ".join(map(str, plain))


#: Stand-ins for a quoted ``{`` ``}`` ``,``, which no brace expansion reads.
_BRACE_MASK = str.maketrans("{},", "\x03\x04\x05")
_BRACE_UNMASK = str.maketrans("\x03\x04\x05", "{},")
#: An assignment word: bash expands no brace group in its value.
_ASSIGNMENT_START_RE = re.compile(r"[A-Za-z_]\w*\+?=")


def brace_expanded(text: str, tokens_of: "Callable[[str], list[str]]") -> "list[str] | None":
    """The words *tokens_of* reads from *text*, each unquoted brace group expanded as bash
    does before any other expansion (``r{m,}`` is ``rm r``, ``{~,}`` is ``~``; an empty
    result is no word), or None when *text* holds no unquoted group. A quoted or escaped
    brace, or one in an assignment's value (``x=kiro{,}crew``, so not in what ``$x``
    reads either), stays literal, so a floor reading this view as well as the words as
    written only adds refusals."""
    if "{" not in text:
        return None
    parts: list[str] = []
    # an assignment is a word before the program word of its command (``a={1,2}`` after
    # it is an argument bash expands), so assignment position ends at the first other word
    word_start, in_assignment, leading = True, False, True
    for step in _shell._iter_shell_chars(text):
        edge = step.active and step.char in " \t\n;&|()"
        if edge:
            word_start, in_assignment = True, False
            leading = leading or step.char != " " and step.char != "\t"
        elif word_start:
            word_start = False
            in_assignment = leading and _ASSIGNMENT_START_RE.match(text, step.offset) is not None
            leading = in_assignment
        literal = not edge and (not step.active or in_assignment)
        parts.append(step.text.translate(_BRACE_MASK) if literal else step.text)
    masked = "".join(parts)
    if "{" not in masked:
        return None
    from .argv_floor_ssh_operand import _brace_expansions

    out: list[str] = []
    for word in tokens_of(masked):
        # shortcut: a word of many groups, or one whose expansion passes the cap, keeps its
        # literal reading, so a self floor or the rm floor does not read inside it
        many = "{" not in word or word.count("{") > _BRACE_GROUPS_READ
        expansions = (None if many else _brace_expansions(_deduped_groups(word))) or [word]
        out += [w for w in expansions if w] if expansions != [word] else [word]
    out = [word.translate(_BRACE_UNMASK) for word in out]
    return out if out != tokens_of(text) else None


#: The brace groups of one word the readers expand; past it the word stays literal.
_BRACE_GROUPS_READ = 64


def _deduped_groups(word: str) -> str:
    """*word* with each innermost brace group's repeated alternatives counted once, and a
    group left with one alternative replaced by it (``{~,}{,}{,}`` is ``{~,}``), so stacked
    repeats pass no expansion cap. The words it expands to are the same set."""
    from .argv_floor_ssh_operand import _BRACE_GROUP_RE

    def collapse(match: "re.Match[str]") -> str:
        if "," not in match.group(1):
            return match.group(0)
        alternatives = list(dict.fromkeys(match.group(1).split(",")))
        return alternatives[0] if len(alternatives) == 1 else "{" + ",".join(alternatives) + "}"

    for _ in range(8):  # shortcut: nesting past 8 levels keeps its repeats
        collapsed = _BRACE_GROUP_RE.sub(collapse, word)
        if collapsed == word:
            break
        word = collapsed
    return word


def _heredocs(text: str) -> "list[HereDoc]":
    """Each here-document body :func:`read_commands` finds in *text*."""
    if "<<" not in text:
        return []
    read = read_commands(text, heredocs=True, _paren_close=True)
    return [doc for cmd in read for doc in cmd.heredocs]


def _flat_heredocs(text: str) -> "list[HereDoc]":
    """The here-document bodies of *text*'s own commands: not those inside a quoted
    substitution or a substitution in a body, so one read of *text* stays one pass."""
    if "<<" not in text:
        return []
    read = read_commands(text, nested=False, heredocs=True, _paren_close=True, _body_reads=False)
    return [doc for cmd in read for doc in cmd.heredocs]


def heredoc_text_spans(text: str) -> "list[tuple[int, int]]":
    """Raw ``(start, end)`` of each here-document body :func:`read_commands` finds in *text*."""
    return [(doc.start, doc.end) for doc in _heredocs(text)]


def _close_past_heredocs(
    rest: str, heredocs_of: "Callable[[str], list[HereDoc]] | None" = None
) -> "tuple[int, bool, int]":
    """:func:`_matching_close_paren` of *rest* with each heredoc body blanked, read on a
    prefix that doubles until it is proven to give the same answer as the whole of *rest*;
    then the prefix's length.

    :func:`read_commands` reads left to right, and a body starts after the newline that ends
    its ``<<`` line. So in a prefix, every body that closes before the prefix ends is the
    body the whole text gives, and a ``<<`` on the prefix's last line has no body in it.
    A body that runs to the prefix's end may close later, so that prefix is not enough.
    A body counts as complete only when its tag line's newline is inside the prefix (a tag
    line cut at the prefix's end can read as the tag when the whole text does not). A close
    is taken from the prefix only when both walks of :func:`_matching_close_paren_reach`
    finished inside it, since a ``${...}`` walk that runs on can move the close later.
    Otherwise the prefix grows; at the whole of *rest* it is the answer.
    """
    size = 1024
    while True:
        part = rest[:size]
        whole = len(part) == len(rest)
        docs = (heredocs_of or _heredocs)(part)
        if whole or all(d.end < len(part) and d.tail < len(part) for d in docs):
            for doc in docs:
                part = (
                    part[: doc.start]
                    + re.sub("[^\n]", " ", part[doc.start : doc.end])
                    + part[doc.end :]
                )
            end, proven, reach = _walk._matching_close_paren_reach(part, 0)
            if whole or reach is not None and reach < len(part):
                return end, proven, len(part)
        size *= 2


def _substitution_close(
    rest: str, heredocs_of: "Callable[[str], list[HereDoc]] | None" = None
) -> "tuple[int, bool, int]":
    """:func:`_matching_close_paren` of the ``$(`` whose body starts *rest*, except that a
    quote or paren in a heredoc body inside the substitution does not move its close;
    then how many characters its walks and heredoc re-read took.

    A heredoc body starts after the newline that ends its ``<<`` line, so when the text
    the close walk read has no newline after its first ``<<`` (none at all, a ``<<<``
    here-string, a ``$(( 1 << n ))`` shift), no body can change that walk and the
    heredoc re-read is skipped. A body that does hold a heredoc before its close
    re-reads only a prefix of *rest* (:func:`_close_past_heredocs`).
    """
    end, proven, reach = _walk._matching_close_paren_reach(rest, 0)
    window = rest if reach is None else rest[:reach]
    k = window.find("<<")
    if k < 0 or "\n" not in window[k:]:
        return end, proven, len(window)
    end, proven, read = _close_past_heredocs(rest, heredocs_of)
    return end, proven, len(window) + read


@once_per_call()
def _reader_close(rest: str) -> "tuple[int, bool, int]":
    """:func:`_substitution_close` for :func:`read_commands`, its re-read one flat pass
    (:func:`_flat_heredocs`): a heredoc two quoted substitutions deep keeps the paren walk."""
    return _substitution_close(rest, _flat_heredocs)


def _double_quoted_substitution_spans(text: str) -> "list[tuple[int, int, bool]]":
    """``(start, end, proven)`` of each ``$(...)`` directly inside double quotes in *text*.

    *start* is the ``$``; *end* is just past the matching ``)`` when *proven*, else the end
    of *text*. A ``)`` in a heredoc body inside the substitution does not end it
    (:func:`_substitution_close`).
    """
    spans: "list[tuple[int, int, bool]]" = []
    i, state = 0, 0
    while i < len(text):
        dollars = 0
        for step in _shell._iter_shell_chars(text[i:], state):
            at = i + step.offset
            dollars = dollars + 1 if step.state == 2 and step.text == "$" else 0
            if dollars % 2 and text.startswith("(", at + 1):
                end, proven = _substitution_close(text[at + 2 :])[:2]
                spans.append((at, at + 2 + end if proven else len(text), proven))
                i, state = spans[-1][1], 2
                break
        else:
            break
    return spans


# Outside its double-quoted ``$( )`` bodies, a line the git-publish floor re-reads holds
# none of these: an expansion, substitution, other quote, escape, glob, brace, comment,
# redirect, pipe, or a character PowerShell or cmd reads as syntax (``@``, ``%``, ``^``, ``,``).
_NOT_PLAIN = frozenset("$`\\'{}()<>|!~*?[]#@%^,")


def _plain_line_split(text: str) -> "list[str] | None":
    """*text* with each double-quoted ``$( )`` body (:func:`_double_quoted_substitution_spans`)
    cut out, then each body, which bash runs as a command line of its own. None unless every
    body is proven and holds no quote or backslash, the rest is printable ASCII with
    nothing in ``_NOT_PLAIN``, and each body sits after the leading ``echo`` or ``git commit``
    of its own command (:func:`_bodies_sit_in_messages`): the git-publish floor re-reads only
    such a line, and any other line keeps the answer the shared walk gives."""
    spans = _double_quoted_substitution_spans(text)
    bodies = [text[at + 2 : end - 1] for at, end, _proven in spans]
    if not spans or not all(p for *_, p in spans) or any(set("'\"\\") & set(b) for b in bodies):
        return None
    starts, ends = [0] + [end for _at, end, _p in spans], [at for at, _e, _p in spans] + [len(text)]
    marked = "\0".join(text[s:e] for s, e in zip(starts, ends))
    if not all(" " <= c <= "~" and c not in _NOT_PLAIN for c in marked.replace("\0", "")):
        return None
    return [marked.replace("\0", ""), *bodies] if _bodies_sit_in_messages(marked) else None


def _bodies_sit_in_messages(marked: str) -> bool:
    """True when each ``\\0`` in *marked* (a cut body) sits in a command, split at ``;`` and
    ``&`` outside double quotes, whose words before it start with a bare ``echo`` or
    ``git commit``. A body in a push argument, a program word or any other command would
    change what that command runs, so cutting it out would hide it."""
    segments: "list[str]" = []
    current: "list[str]" = []
    quoted = False
    for c in marked + ";":
        quoted ^= c == '"'
        if c in ";&" and not quoted:
            segments.append("".join(current))
            current = []
        else:
            current.append(c)
    for segment in segments:
        if "\0" in segment:
            words = segment[: segment.index("\0")].split()
            if words[:1] != ["echo"] and words[:2] != ["git", "commit"]:
                return False
            if len(words) < 2 + (words[0] == "git"):  # glued to the program word
                return False
    return True


def _proven_body_spans(text: str) -> "dict[int, int]":
    """Start -> end of each proven double-quoted ``$( )`` body outside heredoc text."""
    if "$(" not in text:
        return {}
    docs = heredoc_text_spans(text)
    return {
        at: end
        for at, end, proven in _double_quoted_substitution_spans(text)
        if proven and not any(start <= at < stop for start, stop in docs)
    }


def _double_quoted_substitution_bodies(text: str, messages: bool = False) -> "list[str]":
    """The body of each ``$(...)`` that sits directly inside double quotes in *text*.

    :func:`_mask_quoted_separators` keeps double-quoted text as data, but bash runs
    such a body as a command line of its own, in a new quote context. Only an
    unpaired ``$`` opens one (``$$`` is the PID, ``\\$`` is text); the body ends at
    its own matching ``)``, or runs to the end of *text* when none is found. A ``)``
    in a heredoc body that :func:`read_commands` finds there does not end it. The
    text that a ``cat`` only prints from a quoted-tag heredoc is cut out of each
    body (:func:`_without_quoted_heredoc_text`); only with *messages* True, the ssh
    floor's opt-in, as on a message-flag line where the line is one.
    """
    spans = _double_quoted_substitution_spans(text)
    message = messages and _is_message_line(text, [(a, e) for a, e, _p in spans])
    return [
        _without_quoted_heredoc_text(text[a + 2 : e - (1 if p else 0)], message)
        for a, e, p in spans
    ]


def _is_message_line(text: str, spans: "list[tuple[int, int]]") -> bool:
    """True when *text*, with each ``(start, end)`` substitution span in *spans* read
    as one word, is one message-flag command
    (``shell_normalizer_walk._message_flag_command_shape``) and holds no other ``$``,
    backtick, ``#`` or ``<<``, the text that helper reads by bash's quoting alone."""
    parts, at = [], 0
    for start, end in sorted(spans):
        if start >= at:  # a span inside one already read is part of that word
            parts += [text[at:start], "_"]
            at = end
    flat = "".join(parts) + text[at:]
    return (
        not any(c in flat for c in "$`#")
        and "<<" not in flat
        and (_walk._message_flag_command_shape(flat) is not None)
    )


def _without_quoted_heredoc_text(body: str, message: bool = False) -> str:
    """*body* with the text of each quoted-tag heredoc that a ``cat`` only prints cut out.

    Bash expands nothing in such a text, and a ``cat`` that writes to no file and
    pipes to nothing only prints it. Every other heredoc keeps its text, so a shell
    fed one (``bash <<'EOF'``, ``cat <<'EOF' | sh``) is read as before.
    That ``cat`` is a bare one, or ``cat -``, ``cat --`` or ``cat -n`` when it is the
    only command in *body*, *body* holds no backslash (bash may un-escape it first),
    each of its tags is one ``'…'`` or ``"…"`` pair around a word with no quote, ``$``
    or backtick (so its text ends where bash ends it), each heredoc of that ``cat``
    closes inside *body* and no line of its text starts with its tag, and *message*
    says the line holding *body* is one message-flag command
    (:func:`_is_message_line`): the program stores the printed text as a message.
    """
    if "<<" not in body:
        return body
    cmds = read_commands(body, heredocs=True)
    heads = [cmd for cmd in cmds if cmd.argv]
    run = [[word.raw for word in cmd.argv] for cmd in heads]
    printers = [["cat"]]
    if (
        message
        and "\\" not in body
        and len(run) == 1
        and run[0] in (["cat", "-"], ["cat", "--"], ["cat", "-n"])
        and all(cmd.separator in ("", "\n") for cmd in cmds)
        and all(doc.tail > doc.end for doc in heads[0].heredocs)
        and not any(
            line.lstrip("\t").startswith(body[doc.end : doc.tail].lstrip("\t"))
            for doc in heads[0].heredocs
            for line in doc.body.split("\n")
        )
        and all(
            len(tag) > 1 and tag[0] == tag[-1] in "'\"" and not set(tag[1:-1]) & set("'\"$`")
            for tag in (t.raw if t else w.raw[2:].removeprefix("-") for w, t in heads[0].redirects)
        )
    ):
        printers.append(run[0])
    docs = [
        doc
        for cmd in cmds
        if [word.raw for word in cmd.argv] in printers
        and all(word.raw.startswith("<<") for word, _target in cmd.redirects)
        and not cmd.separator.startswith("|")
        for doc in cmd.heredocs
        if doc.quoted
    ]
    cut = len(body)
    for doc in sorted(docs, key=lambda doc: doc.start, reverse=True):
        if doc.end <= cut:
            body, cut = body[: doc.start] + body[doc.end :], doc.start
    return body
