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

from typing import NamedTuple

from . import shell_normalizer as _shell
from . import shell_normalizer_walk as _walk

# One gate call's payloads per frame text are kept in ``_CALL_VIEWS`` under the plain
# text; ``shell_normalizer._shell_payload_walk`` keeps its frames there under tuple keys.
from .call_views import _CALL_VIEWS, sharing_views  # noqa: F401  (also served to importers)
from .deny_gate_nesting import _MAX_SUBSTITUTION_DEPTH

#: The step standing for a substitution read on its own: it may expand to nothing.
SUBST = "\1"
#: Live characters that end a command: ``;`` ``&`` ``|`` newline, a backtick or a paren.
_CUT_CHARS = frozenset(";&|\n`()")
#: Doubled, these end one command as one operator (``&&``, ``||``).
_DOUBLED = frozenset("&|")
_BLANKS = frozenset(" \t")
#: The first prefix a substitution's close is read on; it doubles until it is enough.
_FIRST_PREFIX = 64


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


def _live_arithmetic_frames(
    text: str, lead: "int | None" = None
) -> "tuple[set[tuple[int, int]], set[int], set[int]]":
    """Closed arithmetic spans, their shifts, and shifts still held at text's end.

    *lead* stops the walk once the span that opens at offset *lead* is decided (it either
    closes as arithmetic or its frame is gone), so :func:`_live_arithmetic_span` costs
    about the length of that one span, not the whole of *text*. It is the offset of the
    leading ``((``: ``0`` for a bare ``((`` suffix, ``1`` for a ``$((`` suffix. ``None``
    walks the whole text, for the callers that read every span.
    """
    spans: set[tuple[int, int]] = set()
    shifts: set[int] = set()
    expansion: list[str] = []
    frames: list[list] = []  # [kind, depth, held shift offsets, opener]
    fresh: "list | None" = None
    closing = odd_dollar = seen_lead = False
    comment_end = 0
    dollars = 0
    for step in _shell._iter_shell_chars(text):
        if step.offset < comment_end:
            continue
        if step.text == "\\\n":
            continue  # the shell folds a line continuation away before it reads ``((``
        # A ``#`` opens no comment inside an arithmetic ``((`` span: bash does not honour one
        # there, so a ``$((`` whose close needs a ``#`` read past is a command substitution
        # bash reparses, whose command (``$(( a #)\n rm … ))``) must still be read.
        if (
            step.active
            and step.char == "#"
            and not (frames and frames[-1][0] == "((")
            and _shell._opens_comment(text, step.offset)
        ):
            newline = text.find("\n", step.offset)
            comment_end = len(text) if newline < 0 else newline
            continue
        dollars = dollars + 1 if step.active and step.char == "$" else 0
        if step.active and dollars % 2 and text.startswith(("${", "$["), step.offset):
            expansion.append("}" if text[step.offset + 1] == "{" else "]")
        elif step.active and expansion and step.char == expansion[-1]:
            expansion.pop()
        char, opened, fresh = (step.char if step.active and not expansion else ""), fresh, None
        if closing:
            closing = False
            held, opener = frames.pop()[2:]
            if char == ")":
                spans.add((opener, step.offset + len(step.text)))
                shifts.update(held)
                char = ""
            else:
                frames.append(["(", 0, [], opener])
        top = frames[-1] if frames else ["", 0, [], -1]
        if char == "(" and opened is not None:
            opened[0] = "(("
        elif char == "(" and (top[0] != "((" or odd_dollar):
            frames.append(fresh := ["(", 0, [], step.offset])
        elif char == "(":
            top[1] += 1
        elif char == ")" and top[0] == "((":
            top[1], closing = top[1] - bool(top[1]), not top[1]
        elif char == ")" and top[0] == "(" or char == "`" and top[0] == "`":
            frames.pop()
        elif char == "`":
            frames.append(["`", 0, [], step.offset])
        odd_dollar = dollars % 2 == 1
        near = text[max(step.offset - 1, 0) : step.offset + 3]
        if (
            step.active
            and not expansion
            and text.startswith("<<", step.offset)
            and "<<<" not in near
        ):
            if frames and frames[-1][0] == "((":
                frames[-1][2].append(step.offset)
        if lead is not None:
            seen_lead = seen_lead or any(frame[3] == lead for frame in frames)
            lead_open = any(frame[3] == lead for frame in frames)
            if seen_lead and not closing and (not lead_open or any(s == lead for s, _e in spans)):
                break
    held = {shift for frame in frames if frame[0] == "((" for shift in frame[2]}
    return spans, shifts, held


def _live_arithmetic_span(suffix: str) -> "int | None":
    """End offset of the live arithmetic span that opens at the start of *suffix* (a
    ``$((`` or a bare ``((``), or ``None`` when it is not arithmetic: a ``$((`` bash
    reparses as ``$( (…) )``, or a ``((`` that never closes with ``))``. A line
    continuation the shell folds away (``$(\\``-newline-``((``) is read through, so the
    opener is recognised the way bash reads it."""
    head = suffix[:16]
    if "\\" in head:
        head = _shell._fold_line_continuations(head)
    if head.startswith("$(("):
        lead = 1
    elif head.startswith("(("):
        lead = 0
    else:
        return None
    for start, end in _live_arithmetic_frames(suffix, lead=lead)[0]:
        if start == lead:
            return end
    return None


def _mask_arith_spans(text: str) -> str:
    """*text* with each live ``((…))`` / ``$((…))`` arithmetic span blanked to spaces
    (newlines kept). A ``)``, ``#`` or ``<<`` inside an arithmetic span is inert to a
    paren or heredoc walk, so blanking the span lets :func:`_substitution_close` end a
    ``$(`` at its own ``)`` the way :func:`read_commands` reads the span as one token:
    the one arithmetic walk decides each span once, for both."""
    spans = _live_arithmetic_frames(text)[0]
    if not spans:
        return text
    chars = list(text)
    for start, end in spans:
        for index in range(start, end):
            if chars[index] != "\n":
                chars[index] = " "
    return "".join(chars)


def read_commands(
    command: str,
    track: bool = True,
    _base: int = 0,
    nested: bool = True,
    heredocs: bool = False,
    _paren_closes: bool = False,
) -> "list[ShellCommand]":
    """*command* as the commands a shell would run, in reading order.

    *track* follows open ``${…}`` / ``$[…]`` spans (opened by an odd run of live
    ``$``), inside which a ``#`` or ``<<`` is data; a caller that cannot trust that
    tracking reads the text both ways; *nested* False skips the commands of a quoted
    substitution body (its :data:`SUBST` step stays). *heredocs* reads past a live
    ``<<`` instead of stopping: each body goes to its command's :attr:`ShellCommand.heredocs`,
    and the substitutions in an unquoted body are read as commands of their own, listed
    after the line. A live ``$((…))`` / ``((…))`` arithmetic span is read as ONE opaque
    token (:func:`_live_arithmetic_span`), so a quote, ``#``, ``))`` or ``<<`` inside it
    cannot change the reading around it; a ``$((`` bash reparses as ``$( (…) )`` is not a
    span and is read as a substitution. The list is never empty: the last command holds
    whatever follows the last separator.

    A double-quoted ``$(…)`` ends at its own ``)``, past any heredoc body inside it
    (:func:`_substitution_close`); *_paren_closes* ends it where
    :func:`_matching_close_paren` does instead, for :func:`_heredocs` and for the
    commands read inside a substitution. shortcut: a body two quoted substitutions deep
    keeps the paren-only close, so each read re-reads the text for heredocs once and
    the walks over nested bodies stay linear in calls; read deeper bodies the same way
    if a caller needs the commands after such a body.
    """
    out: list[ShellCommand] = []
    steps: list[ShellStep] = []
    stop = ""
    in_redirect = False
    expansion: list[str] = []  # closers of open ``${…}`` / ``$[…]``
    pos, state = 0, 0
    pending: list[list] = []  # [owner index or None, tag, strip tabs, quoted] per ``<<``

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
            live_syntax = step.active and not expansion
            if (
                step.char == "$"
                and (step.state == 2 or step.active and dollars % 2)
                or step.char == "("
                and step.state == 0
                and step.active
                and not expansion
            ):
                # A live ``$((…))`` / ``((…))`` arithmetic span is read as ONE opaque token:
                # the one arithmetic walk finds its end, so a quote, ``#``, ``))`` or ``<<``
                # inside it cannot change the reading around it. A ``$((`` bash reparses as
                # ``$( (…) )`` is not a span (``_live_arithmetic_span`` returns ``None``) and
                # falls through to the substitution path below, so its command is still read.
                span = _live_arithmetic_span(text[step.offset :])
                if span is not None:
                    end = pos + step.offset + span
                    if nested:
                        # Read the span's own text for commands, as a substitution body is
                        # read: a command base surfaces inside a ``((…))`` (bash parses it
                        # as arithmetic, so a ``#`` reparse or a bare ``((`` subshell can
                        # still carry one) stays seen, while the span is one token outside.
                        lead = 3 if text.startswith("$((", step.offset) else 2
                        inner = text[step.offset + lead : step.offset + span - 2]
                        out.extend(read_commands(inner, track, at + lead, True, heredocs, True))
                    steps.append(
                        ShellStep(
                            at,
                            _base + end,
                            text[step.offset : step.offset + span],
                            "(",
                            step.state,
                            False,
                            False,
                        )
                    )
                    in_redirect = False
                    resume, resume_state = end, step.state
                    break
            near = text[max(step.offset - 1, 0) : step.offset + 3]  # ``<<<`` takes one word
            if live_syntax and text.startswith("<<", step.offset) and "<<<" not in near:
                if not heredocs:
                    stop = "<<"
                    break
                pending.append([None, *_heredoc_tag(text, step.offset + 2)])
            if live_syntax and step.char == "#" and _shell._opens_comment(text, step.offset):
                newline = text.find("\n", step.offset)  # a comment's quotes open nothing
                resume = len(command) if newline < 0 else pos + newline
                break
            if step.state == 2 and text.startswith("$(", step.offset):
                # bash reads "$(…)" from an unquoted start, then the double quote resumes
                body = text[step.offset + 2 :]
                close, proven = _substitution_close(body, _paren_closes)
                if nested:
                    inner = body[: close - 1 if proven else close]
                    out.extend(read_commands(inner, track, at + 2, True, heredocs, True))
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
                    out.extend(read_commands(inner, track, at + 1, True, heredocs, True))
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
                    resume = _read_bodies(
                        command, pos + step.offset + 1, pending, out, track, _base, _paren_closes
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
    return out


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
    paren_closes: bool = False,
) -> int:
    """Take each pending body from *at* up to its tag line, attach it to its command,
    read the substitutions of an unquoted one, and return the offset past the last tag line.

    A ``<<`` inside an arithmetic span never reaches here, because :func:`read_commands`
    reads the span as one opaque token, so every body taken here is a real here-document.
    A tag line ending in a carriage return (a here-document written with CRLF endings)
    closes its body the way bash closes it: the trailing ``\\r`` is dropped before the
    tag is matched, so the ``$(`` or command after the body is read, not swallowed."""
    for owner, tag, strip, quoted in pending:
        start = body_end = tail = at
        while at < len(command):
            newline = command.find("\n", at)
            end = len(command) if newline < 0 else newline
            line = command[at:end]
            while not quoted and newline >= 0 and (len(line) - len(line.rstrip("\\"))) % 2:
                newline = command.find("\n", end + 1)  # bash folds a backslash-newline first
                joined = len(command) if newline < 0 else newline
                line, end = line[:-1] + command[end + 1 : joined], joined
            delim = line[:-1] if line.endswith("\r") else line
            if (delim.lstrip("\t") if strip else delim) == tag:
                body_end, tail, at = at, end, end + 1
                break
            at = end + 1
        else:
            body_end = tail = at = len(command)  # an unclosed body runs to the end, as in bash
        body = command[start:body_end]
        doc = HereDoc(body, base + start, base + body_end, quoted, base + tail)
        out[owner] = out[owner]._replace(heredocs=out[owner].heredocs + (doc,))
        if not quoted:
            out.extend(_body_substitutions(body, base + start, track, paren_closes))
    return min(at, len(command))


def _body_substitutions(
    body: str, base: int, track: bool, paren_closes: bool = False
) -> "list[ShellCommand]":
    """The commands of each ``$(…)`` / backtick in an unquoted heredoc body, read once."""
    out: list[ShellCommand] = []
    for _start, _stop, inner_at, inner in _heredoc_body_substitutions(body, paren_closes):
        out.extend(read_commands(inner, track, base + inner_at, True, True, True))
    return out


def _heredoc_body_substitutions(
    body: str, paren_closes: bool = False
) -> "list[tuple[int, int, int, str]]":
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
            close, proven = _substitution_close(rest, paren_closes)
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


def _heredocs(text: str) -> "list[HereDoc]":
    """Each here-document body :func:`read_commands` finds in *text*."""
    if "<<" not in text:
        return []
    # Each ``$(`` closes where ``_matching_close_paren`` closes it, so a re-read of
    # ``_close_past_heredocs`` starts no further re-read for a ``$(`` inside it.
    commands = read_commands(text, heredocs=True, _paren_closes=True)
    return [doc for cmd in commands for doc in cmd.heredocs]


def heredoc_text_spans(text: str) -> "list[tuple[int, int]]":
    """Raw ``(start, end)`` of each here-document body :func:`read_commands` finds in *text*."""
    return [(doc.start, doc.end) for doc in _heredocs(text)]


def _close_past_heredocs(rest: str, size: int = _FIRST_PREFIX) -> "tuple[int, bool]":
    """:func:`_matching_close_paren` of *rest* with each heredoc body blanked, read on a
    prefix that doubles until it is proven to give the same answer as the whole of *rest*.

    :func:`read_commands` reads left to right, and a body starts after the newline that ends
    its ``<<`` line. A prefix ends at a newline, so no line of it is cut (an arithmetic
    ``))`` or a tag word reads on to its line's end). Only what starts before the close
    can move it, and each such thing must end inside the prefix the way the whole text
    ends it: a body whose tag line's newline is inside the prefix, and a quoted
    substitution that :func:`_settled_in` the prefix. A close is taken from the prefix
    only when both walks of :func:`_matching_close_paren_reach` finished inside it, since
    a ``${...}`` walk that runs on can move the close later. Otherwise the prefix grows;
    at the whole of *rest* it is the answer. The first prefix is *size*, so a
    substitution re-reads about its own length and a line of them reads in linear time.
    """
    while True:
        cut = rest.find("\n", size - 1)
        part = rest if cut < 0 else rest[: cut + 1]
        whole = len(part) == len(rest)
        read = read_commands(part, heredocs=True, _paren_closes=True) if "<<" in part else []
        docs = [doc for cmd in read for doc in cmd.heredocs]
        blank = bytearray(len(part))
        for doc in docs:
            blank[doc.start : doc.end] = b"\1" * (doc.end - doc.start)
        text = "".join(" " if b and c != "\n" else c for b, c in zip(blank, part))
        end, proven, reach = _walk._matching_close_paren_reach(text, 0)
        if whole:
            return end, proven
        # Only what starts before the close can move it.
        if (
            reach is not None
            and reach < len(part)
            and all(d.tail < len(part) for d in docs if d.start < reach)
            and all(
                _settled_in(part, step)
                for cmd in read
                for step in cmd.steps
                if step.text == SUBST and step.start < reach
            )
        ):
            return end, proven
        size *= 2


def _settled_in(part: str, step: ShellStep) -> bool:
    """Whether the whole text gives the :data:`SUBST` *step* of a read of its prefix *part*
    the same end: it closes inside *part*, and for a ``$(`` holding a ``{`` both walks of
    :func:`_matching_close_paren_reach` finished there (a ``${...}`` walk that runs on can
    move the close later)."""
    if step.end >= len(part):
        return False
    if not part.startswith("$(", step.start) or "{" not in part[step.start : step.end]:
        return True
    return _walk._matching_close_paren_reach(part[step.start + 2 :], 0)[2] is not None


def _substitution_close(
    rest: str, paren_closes: bool = False, arithmetic: bool = True
) -> "tuple[int, bool]":
    """``(end, proven)`` of the ``)`` that closes the ``$(`` *rest* follows, read from an
    unquoted start. A ``)`` or quote in a heredoc body inside it is data.

    A heredoc body starts after the newline that ends its ``<<`` line, so when the text
    the close walk read has no newline after its first ``<<`` (none at all, a ``<<<``
    here-string, a ``$(( 1 << n ))`` shift), no body can change that walk and the
    heredoc re-read is skipped. Otherwise only a prefix of *rest* is re-read
    (:func:`_close_past_heredocs`). The walk itself reads a prefix that doubles: one
    whose walks all finish inside it gives the whole text's close, and one whose walk
    runs on is part of the whole text's walk, so a ``<<`` line in it re-reads.
    """
    if paren_closes:
        return _shell._matching_close_paren(rest, 0)
    size = _FIRST_PREFIX
    while True:
        part = rest[:size]
        # Blank each ``((…))`` arithmetic span so a ``)`` or ``#`` inside it cannot move
        # the ``$(`` close: read_commands reads such a span as one opaque token, and this
        # close reads it the same way, from the one arithmetic walk.
        probe = _mask_arith_spans(part) if arithmetic and "((" in part else part
        end, proven, reach = _walk._matching_close_paren_reach(probe, 0)
        window = part if reach is None else part[:reach]
        _spans, shifts, held = _live_arithmetic_frames(window)
        k = window.find("<<")
        needs_more = False
        while k >= 0:
            if "\n" in window[k:]:
                if arithmetic and k in shifts:
                    k = window.find("<<", k + 2)
                    continue
                if arithmetic and k in held:
                    needs_more = True
                else:
                    return _close_past_heredocs(rest, size)
            k = window.find("<<", k + 2)
        if needs_more:
            if len(part) == len(rest):
                return _close_past_heredocs(rest, size)
            size *= 2
            continue
        if len(part) == len(rest) or reach is not None and reach < len(part):
            return end, proven
        size *= 2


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
                end, proven = _substitution_close(text[at + 2 :], arithmetic=False)
                spans.append((at, at + 2 + end if proven else len(text), proven))
                i, state = spans[-1][1], 2
                break
        else:
            break
    return spans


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
