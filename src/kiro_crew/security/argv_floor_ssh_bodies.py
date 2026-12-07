"""The ssh self-target floor's reading of substitution bodies: each one bash runs is judged.

A ``$( )`` or backtick body is a command line bash runs before the outer command, and
the static splice in ``argv_floor_ssh`` reads only its first command (``$(echo hi; ssh
<this host> id)`` splices to ``hi``). So each body bash runs -- unquoted, inside double
quotes, in an unquoted heredoc, nested, or inside a ``bash -c`` / ``sh -c`` / ``eval`` /
here-string payload -- is judged here as a command line of its own, with
``_is_ssh_to_self``. Quote state, comments and heredoc spans come from the shared shell
reader. This reading only adds refusals on top of the line's own verdict.

``kiro_crew.security.argv_floor`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`). This module reads the ssh floor in
``argv_floor_ssh`` and the frame walk in ``argv_floor_self``, both below it.
"""

from __future__ import annotations

import re

from .argv_floor_self import _heredoc_data_view, _quoted_assignment_scripts, _shell_payload_sources
from .argv_floor_ssh import (
    _EMPTY_EXPANSION_RE,
    _HEREDOC_RESET,
    _LITERAL_HOSTS,
    _MAIN_READING,
    _is_ssh_to_self,
    _may_name_ssh_verb,
    _resolve_line_assignments,
    _splice_static_substitutions,
    _ssh_reading_depth,
)
from .call_views import _CALL_VIEWS, once_per_call, sharing_views
from .shell_commands import (
    SUBST,
    _double_quoted_substitution_spans,
    _heredoc_body_substitutions,
    _is_message_line,
    _without_quoted_heredoc_text,
    read_commands,
)
from .shell_normalizer import (
    _backtick_closer,
    _cased_payload,
    _fold_line_continuations,
    _iter_shell_chars,
    _matching_close_paren,
    _modes_may_diverge,
    _nested_shell_payloads,
    _opens_comment,
    _self_tokens,
    _shell_tokens,
)
from .shell_normalizer_walk import _BACKTICK_BODY_ESCAPE_RE

_GLOB_META = set("*?[")


def _dequote(word: str) -> "tuple[str, set, bool]":
    """Shell quote removal on one word. Returns the literal text, the set of LIVE (unquoted)
    glob/brace metacharacters in it, and whether a LIVE ``$`` or backtick remains (a ``$``
    inside single quotes is dead). Quotes and backslashes never hide a letter, so a word
    that has no live metacharacter and no live substitution is a plain literal."""
    out: "list[str]" = []
    meta: set = set()
    live_subst = False
    quote = ""
    i = 0
    while i < len(word):
        c = word[i]
        if quote:
            if c == quote:
                quote = ""
            elif quote == '"' and c == "\\" and i + 1 < len(word):
                # Keep a double-quoted backslash unless before $ ` " \ newline (``"s\x73h"``).
                if word[i + 1] not in '$`"\\\n':
                    out.append(c)
                out.append(word[i + 1])
                i += 2
                continue
            else:
                if quote == '"' and c in "$`":
                    live_subst = True
                out.append(c)
            i += 1
            continue
        if c in "'\"":
            quote = c
        elif c == "\\" and i + 1 < len(word):
            out.append(word[i + 1])
            i += 2
            continue
        elif c in "$`":
            live_subst = True
            out.append(c)
            if c == "$" and i + 1 < len(word) and word[i + 1] == "{":
                # ``${...}`` is parameter expansion, not brace expansion: its braces are not
                # glob/brace meta. Consume the whole ``${...}`` so its braces never reach
                # ``meta`` (the live ``$`` is what the reading judges).
                depth = 0
                j = i + 1
                while j < len(word):
                    out.append(word[j])
                    if word[j] == "{":
                        depth += 1
                    elif word[j] == "}":
                        depth -= 1
                        if depth == 0:
                            j += 1
                            break
                    j += 1
                i = j
                continue
        else:
            if c in _GLOB_META or c in "{}":
                meta.add(c)
            out.append(c)
        i += 1
    return "".join(out), meta, live_subst


@once_per_call(fresh=list)  # type: ignore[arg-type]  # keyed on (text, preserve_structure)
def _leg_tokens(key: "tuple[str, bool]") -> "list[str]":
    """:func:`_self_tokens` for the two legs, read once per gate call: the second leg reuses
    the first leg's tokens."""
    text, preserve = key
    return _self_tokens(text, preserve_structure=True) if preserve else _self_tokens(text)


@once_per_call()  # type: ignore[arg-type]  # keyed on (frame, view, *reading state)
def _leg_judge(key: "tuple") -> bool:
    """:func:`_is_ssh_to_self` on one frame's view for the two legs, judged once per gate
    call. Keyed on the frame's own text, not the view alone: two nesting levels can reduce
    to the same view, and each level is still judged once, so the cost per level is even."""
    return _is_ssh_to_self(key[1], raw_text=key[2])


def _tokens(text: str, preserve: bool = False) -> "list[str]":
    preserve = preserve and _modes_may_diverge(text)  # quote-free text: one key, both legs
    return _leg_tokens((text, preserve))  # type: ignore[arg-type]


def _judged(frame: str, view: str, raw_text: "str | None" = None) -> bool:
    # The key holds every reading state ``_is_ssh_to_self`` keys its own verdict on.
    reading = (
        _MAIN_READING.get(),
        _LITERAL_HOSTS.get(),
        _HEREDOC_RESET.get(),
        _ssh_reading_depth.get(),
    )
    return _leg_judge((frame, view, raw_text, *reading))  # type: ignore[arg-type]


#: A ``<( )`` / ``>( )`` process-substitution opener whose ``(`` sits past a ``\``-newline
#: line continuation bash removes before parsing (``<``-``\``-newline-``(``). The adjacent
#: ``<(`` / ``>(`` spelling is caught by the literal checks in ``_substitution_reaches_self``.
_PROCSUB_CONTINUATION_RE = re.compile(r"[<>](?:\\\n)+\(")
#: ``$(cat <<'TAG'`` newline BODY newline ``TAG`` ``)``: a substitution whose output is the
#: quoted body as written.
_PRINTED_SCRIPT_RE = re.compile(r"\$\(\s*cat\s+<<-?\s*'(\w+)'\n(.*)\n\1\n?\s*\)", re.DOTALL)


@once_per_call(fresh=list)
def _live_substitutions(text: str) -> "list[tuple[int, int, str]]":
    """``(start, end, body)`` of each outermost ``$( )`` / backtick / ``<( )`` / ``>( )``
    substitution bash runs in *text*, in text order; ``start:end`` spans the opener to
    the closer.

    Unquoted or inside double quotes; never in single quotes, a comment, after an
    escape, as ``$$(`` or in a quoted heredoc. Heredoc bodies are blanked before the
    scan (as ``_double_quoted_substitution_bodies`` does), and the substitutions of an
    unquoted one come from ``shell_commands._heredoc_body_substitutions``, the scan
    ``read_commands`` reads them with.
    """
    subs: list[tuple[int, int, str]] = []
    scan = text
    if "<<" in text:
        for doc in [doc for cmd in read_commands(text, heredocs=True) for doc in cmd.heredocs]:
            blank = re.sub("[^\n]", " ", text[doc.start : doc.end])
            scan = scan[: doc.start] + blank + scan[doc.end :]
            if not doc.quoted:
                subs += [
                    (doc.start + s, doc.start + e, body)
                    for s, e, _at, body in _heredoc_body_substitutions(doc.body)
                ]
    i, state = 0, 0
    while i < len(scan):
        dollars = 0
        # Past the first pass, the scan resumes just after a substitution's closer
        # (or at a comment's newline, which is no ``#``). The closer is part of the
        # word, so a ``#`` right after it (``$(date)#$(...)``) is glued, not a
        # comment: one word character put in front of the rest tells the check so.
        rest = ("_" if i else "") + scan[i:]
        for step in _iter_shell_chars(scan[i:], state):
            at = i + step.offset
            dollars = dollars + 1 if step.state != 1 and step.text == "$" else 0
            if step.state == 0 and step.text == "#" and _opens_comment(rest, step.offset + (i > 0)):
                newline = scan.find("\n", at)
                i, state = (len(scan) if newline < 0 else newline), 0
                break
            if dollars % 2 and scan.startswith("(", at + 1) and not scan.startswith("((", at + 1):
                end, proven = _matching_close_paren(scan[at + 2 :], 0)
                stop = at + 2 + end if proven else len(scan)
                subs.append((at, stop, text[at + 2 : stop - proven]))
                i, state = stop, step.state
                break
            if step.state == 0 and step.text in "<>":
                # ``<( )`` / ``>( )`` process substitution: bash runs the inner command and
                # wires its output (or input) to a pipe, so the body is a command line of
                # its own, like ``$( )``. Only unquoted: bash opens no process substitution
                # inside double quotes. bash removes a ``\``-newline line continuation before
                # it parses, so ``<``-``\``-newline-``(`` is still an opener; skip the
                # continuation run to the ``(`` the way bash does, or the respelling escapes
                # the reading the adjacent form gets.
                paren = at + 1
                while scan.startswith("\\\n", paren):
                    paren += 2
                if scan.startswith("(", paren):
                    end, proven = _matching_close_paren(scan[paren + 1 :], 0)
                    stop = paren + 1 + end if proven else len(scan)
                    subs.append((at, stop, text[paren + 1 : stop - proven]))
                    i, state = stop, step.state
                    break
            if step.state != 1 and step.text == "`":
                closer = _backtick_closer(scan, at + 1)
                stop = closer + 1 if closer >= 0 else len(scan)
                subs.append((at, stop, text[at + 1 : stop - (closer >= 0)]))
                i, state = stop, step.state
                break
        else:
            break
    return sorted(set(subs))


def _line_may_name_ssh_verb(text_lower: str) -> bool:
    """The verb gate on the whole line, read both as written and statically spliced:
    the splice erases a list's later commands, and builds a verb glued from parts."""
    raw = _EMPTY_EXPANSION_RE.sub("", text_lower)
    spliced = _splice_static_substitutions(raw, escaped_too=True)
    return any(_may_name_ssh_verb(_resolve_line_assignments(t)) for t in (raw, spliced))


def _fold_outside_quoted_heredocs(text: str) -> str:
    """Fold ``\\``-newline line continuations the way bash does, in one heredoc-aware pass.

    bash folds a continuation while lexing -- so a split ``<<`` / ``<<-``, or a command
    word split before one, is seen whole -- and only THEN delimits a heredoc body, which
    for a quoted tag (``<<'EOF'``) it keeps literal. A ``<<`` is a heredoc only in a COMMAND
    context: at top level, in a ``$( )`` or backtick substitution or a ``( )`` subshell, or
    in such a substitution reopened inside double quotes. It is NOT one inside ``'...'``,
    directly inside ``"..."``, after a ``#`` comment, or in ``$(( ))`` / ``(( ))`` / ``${ }``.
    A context stack tracks exactly that. With no heredoc the output equals
    :func:`_fold_line_continuations`."""
    # A split operator (``<``-``\``-newline-``<``) has no literal ``<<``; test after dropping
    # continuations so the scanner still runs for it. A ``#`` sends text to the scanner too:
    # the plain fold is comment-unaware and would fold a ``\``-newline inside a ``# ...``
    # comment, which bash leaves literal, merging the comment into the next command.
    if "<<" not in text.replace("\\\n", "") and "#" not in text:
        return _fold_line_continuations(text)
    n = len(text)
    out: list[str] = []
    pending: "list[tuple[str, bool, bool]]" = []

    def _past(at: int) -> int:
        while text.startswith("\\\n", at):
            at += 2
        return at

    def _folded_delimiter(at: int) -> "tuple[str, bool, bool]":
        # Read ONLY the delimiter word, folding continuations, so each ``<<`` costs O(tag),
        # not O(rest-of-text). ``strip`` is a ``<<-``; ``quoted`` is a tag that carried a
        # quote or backslash (bash leaves such a body literal).
        j = _past(at)
        strip = j < n and text[j] == "-"
        if strip:
            j = _past(j + 1)
        while j < n and text[j] in " \t":
            j = _past(j + 1)
        raw: list[str] = []
        q: "str | None" = None
        while j < n:
            if q != "'" and text.startswith("\\\n", j):
                j += 2
                continue
            c = text[j]
            if q is None:
                if c in " \t\n" or c in "<>|&;()":
                    break
                if c in "'\"":
                    q = c
                elif c == "\\" and j + 1 < n:
                    raw.append(text[j : j + 2])
                    j += 2
                    continue
                raw.append(c)
                j += 1
            else:
                raw.append(c)
                j += 1
                if c == q:
                    q = None
        word = "".join(raw)
        tokens = _shell_tokens(word)
        return (tokens[0] if tokens else ""), strip, any(x in word for x in "'\"\\")

    def _consume_bodies(pos: int) -> int:
        nonlocal pending
        for tag, strip, quoted in pending:
            while pos < n:
                nl = text.find("\n", pos)
                end = n if nl < 0 else nl
                line = text[pos:end]
                while not quoted and nl >= 0 and (len(line) - len(line.rstrip("\\"))) % 2:
                    nl = text.find("\n", end + 1)
                    joined = n if nl < 0 else nl
                    line, end = line[:-1] + text[end + 1 : joined], joined
                seg = text[pos : end + 1] if nl >= 0 else text[pos:end]
                if (line.lstrip("\t") if strip else line) == tag:
                    out.append(seg)  # terminator line, as read
                    pos = end + 1 if nl >= 0 else n
                    break
                out.append(seg if quoted else _fold_line_continuations(seg))
                pos = end + 1 if nl >= 0 else n
            else:
                pos = n
        pending = []
        return pos

    # Each frame is [kind, closer, depth]. kind: cmd (heredocs live), dq, sq, ansi, skip
    # (``$(( ))`` / ``(( ))`` / ``${ }`` -- fold, no heredoc). closer pops the frame.
    stack: "list[list]" = [["cmd", None, 0]]
    last_paren_closed_subst = False
    i = 0
    while i < n:
        kind = stack[-1][0]
        if kind == "sq":  # single quote: literal, no fold, no nested anything
            if text[i] == "'":
                stack.pop()
            out.append(text[i])
            i += 1
            continue
        if kind == "ansi":  # $'...': backslash escapes, continuation literal
            if text[i] == "\\" and i + 1 < n:
                out.append(text[i : i + 2])
                i += 2
                continue
            if text[i] == "'":
                stack.pop()
            out.append(text[i])
            i += 1
            continue
        if text.startswith("\\\n", i):  # fold a continuation (cmd, dq, skip)
            i += 2
            continue
        if text[i] == "\\" and i + 1 < n:  # escape pair kept together
            out.append(text[i : i + 2])
            i += 2
            continue
        ch = text[i]
        # Substitution and quote openers, in any folding context:
        # A bare ``((`` is the arithmetic COMMAND, so it opens only in a command frame: in
        # ``"..."`` or ``${...}`` it is literal text, and opening a frame there would make
        # the closing ``"`` open a new string and hide every later comment and line.
        if text.startswith("$((", i) or (kind == "cmd" and text.startswith("((", i)):
            op = "$((" if text.startswith("$((", i) else "(("
            out.append(op)
            stack.append(["skip", "))", 2])
            i += len(op)
            continue
        if text.startswith("$(", i):
            out.append("$(")
            stack.append(["cmd", ")", 0, True])  # 4th slot: closes a $( substitution
            i += 2
            continue
        if text.startswith("${", i):
            out.append("${")
            stack.append(["skip", "}", 1])
            i += 2
            continue
        if ch == "`":
            if kind == "cmd" and stack[-1][1] == "`":
                stack.pop()
                last_paren_closed_subst = True  # a closed `...` is part of a word
            else:
                stack.append(["cmd", "`", 0])
                last_paren_closed_subst = False
            out.append("`")
            i += 1
            continue
        if ch == '"':
            if kind == "dq":
                stack.pop()
            else:
                stack.append(["dq", '"', 0])
            out.append('"')
            i += 1
            continue
        if kind != "dq" and ch == "'":
            stack.append(["sq", "'", 0])
            out.append("'")
            i += 1
            continue
        if kind != "dq" and text.startswith("$'", i):
            stack.append(["ansi", "'", 0])
            out.append("$'")
            i += 2
            continue
        if kind == "skip":  # arithmetic / parameter expansion: track nesting, no heredoc
            closer = stack[-1][1]
            if closer == "))":
                if ch == "(":
                    stack[-1][2] += 1
                elif ch == ")":
                    stack[-1][2] -= 1
                    if stack[-1][2] <= 0:
                        stack.pop()
                        last_paren_closed_subst = True  # a closed $(( )) is part of a word
            elif closer == "}":
                if ch == "{":
                    stack[-1][2] += 1
                elif ch == "}":
                    stack[-1][2] -= 1
                    if stack[-1][2] <= 0:
                        stack.pop()
            out.append(ch)
            i += 1
            continue
        if kind == "cmd":
            if ch == ")" and stack[-1][1] == ")":
                popped = stack.pop()
                out.append(")")
                # G2: a ``)`` that closed a ``$(`` is part of a word (``$(x)#`` is one word),
                # so a ``#`` glued after it is not a comment; a subshell ``)`` is an operator.
                last_paren_closed_subst = len(popped) > 3 and popped[3] is True
                i += 1
                continue
            if ch == "(":
                # A ``(`` glued to ``<`` / ``>`` (process substitution) or to an extglob
                # operator (``@ + ? * !``) opens a word-forming group: its ``)`` closes a
                # word, so a ``#`` right after it is not a comment.
                prior = out[-1][-1] if out and out[-1] else ""
                stack.append(["cmd", ")", 0, prior in "<>@+?*!" and prior != ""])
                out.append("(")
                i += 1
                continue
            last = out[-1] if out else "\n"
            # A ``\``-escaped character (``\ ``, ``\;``, ``\|``, ``\#`` ...) is part of the
            # current word, so a ``#`` right after it does not begin a word and is not a
            # comment: the escape pair counts as a word character here.
            prev = "w" if len(last) == 2 and last[0] == "\\" else (last[-1] if last else "\n")
            # ``#`` opens a comment after a separator, after a word-ending ``)`` (a subshell
            # close or a ``case`` pattern) -- but NOT after a ``$(`` close, which is a glued
            # word. G1: bash discards a comment, so DROP it instead of copying it; copying
            # left a ``\``-newline inside the comment for the comment-unaware line judge to
            # fold into the next command, hiding a self-ssh on that line.
            comment_here = prev in ("\n", " ", "\t", ";", "&", "|", "(") or (
                prev in (")", "`") and not last_paren_closed_subst
            )
            if ch == "#" and comment_here:
                nl = text.find("\n", i)
                i = n if nl < 0 else nl
                continue
            if ch == "\n":
                out.append("\n")
                i += 1
                if pending:
                    i = _consume_bodies(i)
                continue
            if ch == "<":
                s2 = _past(i + 1)
                if s2 < n and text[s2] == "<":
                    s3 = _past(s2 + 1)
                    if s3 < n and text[s3] == "<":
                        out.append("<<<")  # here-string, not a heredoc
                        i = s3 + 1
                        continue
                    out.append("<<")  # heredoc operator, seen whole across a continuation
                    pending.append(_folded_delimiter(s2 + 1))
                    i = s2 + 1
                    continue
            if ch == ")":
                last_paren_closed_subst = False  # a case pattern or base-frame ``)``
            out.append(ch)
            i += 1
            continue
        out.append(ch)  # dq: emit; openers above handled $( / ` / nested "
        i += 1
    return "".join(out)


#: Commands whose here-document body or here-string a shell never runs: the body is
#: printed or written as DATA. ``git commit`` reading its message from stdin is one too.
_NONSHELL_CONSUMER_HEADS = frozenset({"cat", "tee", "echo", "printf"})

#: Command heads that make a line more than a plain command list: a group / compound
#: command / coproc / ``time`` / ``!`` prefix / (with a trailing ``()``) a function body.
#: Their presence means a consumer's output can reach a shell, so the line is never cut.
_COMPOUND_HEADS = frozenset(
    {
        "{",
        "}",
        "if",
        "then",
        "elif",
        "else",
        "fi",
        "for",
        "while",
        "until",
        "do",
        "done",
        "case",
        "esac",
        "coproc",
        "function",
        "select",
        "time",
        "!",
    }
)


#: The long options ``git commit`` documents. git resolves a unique prefix of one of them
#: as that option, so an abbreviation is read through this table.
_GIT_COMMIT_LONG = frozenset(
    "all patch reuse-message reedit-message fixup squash reset-author short branch "
    "porcelain long null file author date message template signoff no-signoff trailer "
    "no-verify verify allow-empty allow-empty-message cleanup edit no-edit amend "
    "no-post-rewrite include only pathspec-from-file pathspec-file-nul untracked-files "
    "verbose quiet dry-run status no-status gpg-sign no-gpg-sign interactive".split()
)
#: The long options that leave the message as stdin text: none opens an editor, runs an
#: interactive prompt or reads a message from somewhere else. ``file`` and ``message``
#: take a value.
_GIT_COMMIT_DATA_LONG = frozenset(
    "file message allow-empty allow-empty-message no-edit quiet signoff no-verify all".split()
)
#: Short options of the same kind; ``F`` and ``m`` take a value. The floor reads the
#: lowered command, so ``-F`` arrives as ``-f``.
_GIT_COMMIT_DATA_SHORT = frozenset("aqsnfm")


def _commit_long_option(word: str) -> "str | None":
    """The ``git commit`` long option *word* (``--name`` or ``--name=value``) resolves to:
    an exact name, or the one documented option it is a unique prefix of; ``None`` when it
    is unknown or ambiguous."""
    name = word[2:].split("=", 1)[0]
    if name in _GIT_COMMIT_LONG:
        return name
    hits = [o for o in _GIT_COMMIT_LONG if o.startswith(name)] if name else []
    return hits[0] if len(hits) == 1 else None


def _commit_reads_its_message_from_stdin(words: "list[str]") -> bool:
    """True when ``git commit`` with *words* takes its message from stdin as text and
    nothing else: ``-F -`` / ``--file -`` / ``--file=-`` is given, and every other option is
    one that opens no editor (``-e``, ``--edit`` and every abbreviation of it, a short
    cluster holding ``e``, ``--reedit-message``, ``--template``, ``--interactive``, ...).
    An option that is unknown, ambiguous or not on the non-editing list fails closed."""
    stdin = False
    i = 0
    while i < len(words):
        w = words[i]
        if w == "--":
            break
        if w.startswith("--"):
            name = _commit_long_option(w)
            if name not in _GIT_COMMIT_DATA_LONG:
                return False
            if name in ("file", "message") and "=" not in w:
                value = words[i + 1 : i + 2]
                if not value:
                    return False
                stdin = stdin or (name == "file" and value == ["-"])
                i += 2
                continue
            stdin = stdin or (name == "file" and w.split("=", 1)[1:] == ["-"])
        elif w.startswith("-") and len(w) > 1:
            cluster = w[1:]
            for k, ch in enumerate(cluster):
                if ch not in _GIT_COMMIT_DATA_SHORT:
                    return False
                if ch in "fm":
                    glued = cluster[k + 1 :]
                    arg = glued if glued else (words[i + 1] if i + 1 < len(words) else None)
                    if arg is None:
                        return False
                    stdin = stdin or (ch == "f" and arg == "-")
                    if not glued:
                        i += 1
                    break
        i += 1
    return stdin


def _is_nonshell_consumer(argv: "tuple") -> bool:
    """True for a command whose here-doc body / here-string is DATA it prints or writes,
    never a script a shell runs: ``cat``, ``tee``, ``echo``, ``printf``, or ``git commit``
    taking its message from stdin (``-F -`` / ``--file -`` / ``--file=-``), or a ``gh`` pr/issue
    post reading its body from stdin (``--body-file -``)."""
    raws = [w.raw for w in argv]
    if not raws:
        return False
    if raws[0] in _NONSHELL_CONSUMER_HEADS:
        return True
    # Only a plain ``git commit``: a global option before it (``-c alias.x=!...``) can make
    # Git run a shell alias that reads stdin, so those are never exempt.
    if raws[0] == "git" and raws[1:2] == ["commit"]:
        return _commit_reads_its_message_from_stdin(raws[2:])
    # ``gh pr|issue comment|create|edit|review --body-file -`` posts stdin as text. Only these
    # built-in verbs: gh refuses an alias that shadows a built-in, so none of them runs stdin.
    gh = raws[1:]
    while (
        raws[0] == "gh"
        and gh[:1]
        and (gh[0] in ("-r", "-R", "--repo") or gh[0].startswith("--repo="))
    ):
        gh = gh[1:] if "=" in gh[0] else gh[2:]  # ``gh --repo o/r pr …`` names the repo first
    if raws[0] == "gh" and gh[:1] in (["pr"], ["issue"]):
        if gh[1:2] and gh[1] in ("comment", "create", "edit", "review"):
            for i, a in enumerate(raws):
                if a == "--body-file=-" or (
                    a in ("-f", "-F", "--body-file") and raws[i + 1 : i + 2] == ["-"]
                ):
                    return True
    return False


def _steps_expand_nothing(steps) -> bool:
    """The steps are a single-quoted literal: a single-quote is present, no double-quote
    context, and no live ``$`` or backtick -- so a shell expands nothing in them."""
    return (
        any(s.state == 1 for s in steps)
        and not any(s.state == 2 for s in steps)
        and not any(s.active and s.char in "$`" for s in steps)
    )


_PLAIN_WORD_RE = re.compile(r"[A-Za-z0-9_./:=,%+-]+")


def _unglued(payload: str) -> str:
    """*payload* without a trailing ``;`` the tokenizer glued onto it from outside its
    quotes (``bash -c '...EOF'; false`` reads as ``...EOF;``), which would hide a
    here-document's closing line. A trailing ``;`` is a no-op terminator inside a script
    too, so dropping it changes no command; an escaped ``\\;`` is kept."""
    return payload[:-1] if payload.endswith(";") and not payload.endswith("\\;") else payload


def _only_prints(text: str) -> bool:
    """True when every command on *text* is ``echo`` or ``printf`` with no substitution,
    pipe or process substitution anywhere: their arguments are printed or written as
    data (``echo bash -c '...' > notes.txt``), so no payload in them runs."""
    if any(op in text for op in ("$", "`", "<(", ">(")):
        return False
    try:
        cmds = [c for c in read_commands(text, heredocs=True, nested=False) if c.argv]
    except Exception:  # noqa: BLE001  # an unreadable frame is never proven print-only
        return False
    # The head is read literally: a command is print-only only when its first word AS WRITTEN
    # is ``echo`` or ``printf``. A normalized or resolved head never proves a command inert,
    # because the spelling that resolves to ``echo`` (a path, a wrapper, ``env -S``, a quoted
    # or escaped ``\(echo\)`` / ``"FOO=1"``) is one the agent controls: a frame whose head is
    # not literally ``echo`` / ``printf`` is not proven print-only, so the descent reads it.
    return bool(cmds) and all(
        c.argv[0].raw in ("echo", "printf") and c.separator not in ("|", "|&", "(") for c in cmds
    )


#: Words that read code into the running shell, run a line again, rebind a command name or
#: assign a variable from their arguments (``printf -v PS4 ...`` with a later ``set -x`` runs
#: what it assigned). On a line that holds one, a bare ``echo`` is not proven to only print.
_SHELL_STATE_WORDS = frozenset({".", "source", "eval", "enable", "fc", "hash", "printf", "trap"})


def _without_terminal_prints(text: str) -> str:
    """*text* without its ``echo`` commands, when what they print can only reach the
    terminal: ``cd /tmp; echo bash -c '...'`` prints a script that nothing runs, so the
    descent reads the line without it. That holds only when the reader shows, for the whole
    line, no substitution, pipe, redirect, here-document, group, subshell or compound
    command (so no command's output goes anywhere else), and every other command is plain
    words, none of them in :data:`_SHELL_STATE_WORDS`. Only ``echo`` is dropped: it has no
    option that assigns or formats, while ``printf`` does, so a line with a ``printf`` is
    read whole. The head is read as written, as in :func:`_only_prints`. Anything less
    certain returns *text* unchanged, so the descent reads every payload on it."""
    if any(op in text for op in ("$", "`", "<(", ">(")):
        return text
    try:
        cmds = read_commands(text, heredocs=True, nested=False)
    except Exception:  # noqa: BLE001  # an unreadable frame keeps every payload
        return text
    prints = []
    for c in cmds:
        if c.redirects or c.heredocs or c.separator not in ("", ";", "&", "&&", "||", "\n"):
            return text
        words = [w.raw for w in c.argv]
        if words[:1] and words[0] == "echo":
            prints.append(c)
        elif (
            words[:1]
            and words[0] in _COMPOUND_HEADS
            or any(w in _SHELL_STATE_WORDS or not _PLAIN_WORD_RE.fullmatch(w) for w in words)
        ):
            return text
    for c in reversed(prints):
        text = text[: c.argv[0].start] + text[c.steps[-1].end :]
    return text


#: An assignment prefix or ``env`` operand (``NAME=...``) whose NAME changes how a bare
#: command name resolves: a function exported through the environment (``BASH_FUNC_*``), a
#: startup file bash sources (``BASH_ENV`` for a non-interactive shell, ``ENV`` for sh), or a
#: search path (``PATH``, ``CDPATH``). A plain ``FOO=bar`` is not one, so an ordinary
#: variable leaves the body data.
#: Matched case-insensitively: the floor reads the lowered command text, so a name typed
#: ``BASH_FUNC_cat%%`` / ``PATH`` arrives here lowered.
_RESOLUTION_REDEF_RE = re.compile(r"^(?:bash_func_|(?:bash_env|env|path|cdpath)=)", re.IGNORECASE)


def _consumer_resolution_redefined(text: str) -> bool:
    """True when something on *text*'s command list can change what program a bare
    data-consumer name (``cat``, ``tee``, ``echo``, ...) runs before its body is read, so the
    data-body exemption must be withdrawn: an assignment prefix or ``env`` / ``export``
    operand setting ``BASH_FUNC_*`` / ``BASH_ENV`` / ``ENV`` / ``PATH`` / ``CDPATH`` (any
    position on the list, so a prefix on the launching command counts), or a function or
    ``alias`` definition earlier in the same script text. A plain ``env FOO=bar`` or
    ``FOO=bar cmd`` is not one of these. Fail closed: an ``env`` whose operands the reader
    cannot resolve (``env -S``, which embeds its own script) withdraws the exemption too, and
    an unreadable frame is treated as redefined."""
    try:
        cmds = read_commands(text, heredocs=True, nested=False)
    except Exception:  # noqa: BLE001
        return True
    for c in cmds:
        head = _dequote(c.argv[0].raw)[0].rsplit("/", 1)[-1] if c.argv else ""
        for w in c.argv:
            # A quoted ``env`` operand keeps its quotes in ``.raw`` (``'BASH_FUNC_cat%%=()
            # { bash; }'``), so match on the dequoted text.
            d = _dequote(w.raw)[0]
            # ``alias x=…``, ``function x`` or a ``name()`` definition rebinds a name.
            if d == "alias" or d == "function" or d.endswith("()"):
                return True
            if _RESOLUTION_REDEF_RE.match(d):
                return True
            # ``env -S'…'`` / ``env --split-string=…`` embeds a script this reader does not
            # parse; such an operand on an ``env`` command fails closed.
            if head == "env" and (d.startswith("-S") or d.startswith("--split-string")):
                return True
    return False


def _frame_output_may_run(text: str) -> bool:
    """True when what a frame's commands print or write can reach a program that runs it:
    a pipe into anything but a data consumer, a ``<(`` / ``>(``, or an output redirect on a
    list that also runs another command (``bash -c '...' > /tmp/x; bash /tmp/x``). A
    wrapper's own shape (``-l``, ``command``, a trailing ``; false``, a lone ``> file``)
    runs nothing it printed. Any doubt is True. A frame that can redefine how a consumer
    name resolves (:func:`_consumer_resolution_redefined`) may make a child run its body, so
    its children's bodies are not cut either."""
    if "<(" in text or ">(" in text:
        return True
    if _consumer_resolution_redefined(text):
        return True
    try:
        cmds = [c for c in read_commands(text, heredocs=True, nested=False) if c.argv]
    except Exception:  # noqa: BLE001
        return True
    for i, c in enumerate(cmds):
        if c.separator in ("|", "|&"):
            nxt = cmds[i + 1 : i + 2]
            if not nxt or not _is_nonshell_consumer(nxt[0].argv):
                return True
    writes = any(">" in word.raw for c in cmds for word, _target in c.redirects)
    if writes and len(cmds) > 1:
        return True
    # Any command beside the wrapper that can run a file (``bash -c 'cat > /tmp/x …';
    # bash /tmp/x``) could run what the wrapper wrote; ``true``/``false``/``:`` run nothing.
    return any(
        not (
            _is_nonshell_consumer(c.argv) or [w.raw for w in c.argv] in (["true"], ["false"], [":"])
        )
        for c in cmds[1:]
    )


def _is_inert_trailing_command(c, *, descended: bool) -> bool:
    """True for a command that runs nothing of its own: bare ``:`` or ``true`` (any frame),
    and bare ``exit`` / ``exit <decimal>`` only in a DESCENDED frame. ``exit`` is NOT inert
    at the top level: a login bash runs ``~/.bash_logout`` on ``exit``, so one top-level line
    could write that file and the trailing ``exit`` run it. The caller passes *descended*
    only for a frame where nothing can place bytes in a file (:func:`_frame_may_write`), so
    the write-then-exit shape cannot form there."""
    if c.redirects:
        return False
    words = [w.raw for w in c.argv]
    if words in ([":"], ["true"]):
        return True
    if not descended:
        return False
    if words == ["exit"]:
        return True
    return len(words) == 2 and words[0] == "exit" and words[1].isdigit()


def _frame_may_write(cmds) -> bool:
    """True unless nothing on the frame can place bytes in a file: no output redirect on any
    command, and every command is an allowlisted data consumer with no destination operand
    (``tee`` with any operand writes; so does ``crontab FILE``). A command of any other kind
    on the frame counts as a writer, whether or not its write is visible."""
    for c in cmds:
        if any(">" in word.raw for word, _target in c.redirects):
            return True
        words = [w.raw for w in c.argv]
        if not words or _is_inert_trailing_command(c, descended=True):
            continue
        if not _is_nonshell_consumer(c.argv) and words[0] != "crontab":
            return True
        if words[0] == "tee" and len(words) > 1:
            return True
        if words[0] == "crontab" and any(not w.startswith("-") for w in words[1:]):
            return True
    return False


def _list_may_run_a_body(text: str, cmds, *, descended: bool) -> bool:
    """True unless EVERY command on *cmds* is a bare data consumer (``cat``/``tee``/``echo``/
    ``printf``/``crontab``, or ``git commit -F -`` / ``gh … --body-file -`` reading stdin)
    with no runnable syntax anywhere on the list. The one rule both literal cuts apply: a
    body is data only when nothing on the whole list -- recognised or not -- can run what a
    consumer wrote. Any other command, a path/glob/expansion in command position, or a
    command substitution (``$(``, backtick, ``<(``/``>(``) anywhere -- in an argument, a
    redirect word or a redirect target, masked by the SUBST placeholder or not -- keeps the
    body. A consumer ARGUMENT merely NAMED like a runner (``echo bash``) is harmless: an
    argument is never run, so it does not keep the body."""
    if _live_substitutions(text):  # a substitution bash runs, wherever it sits on the list
        return True
    for c in cmds:
        words = list(c.argv) + [w for pair in c.redirects for w in pair if w is not None]
        if any(ch in w.raw for w in words for ch in ("$", "`", SUBST)) or any(
            s in w.raw for w in words for s in ("<(", ">(")
        ):
            return True
        if not c.argv:
            if c.redirects:  # a redirect-only command is still a command; fail closed
                return True
            continue  # the empty tail after the last separator
        head = c.argv[0].raw
        if head == "crontab":
            # ``crontab -`` (or no operand) installs from stdin, so a piped body is data;
            # ``crontab FILE`` installs a file a later write could fill, so it is a writer.
            if all(w.raw.startswith("-") for w in c.argv[1:]):
                continue
            return True
        if _is_nonshell_consumer(c.argv):
            continue
        if _is_inert_trailing_command(c, descended=descended):  # runs nothing of the body
            continue
        return True
    return False


def _cut_data_bodies(text: str, *, descended: bool = True) -> str:
    """Drop the here-document and single-quoted here-string bodies that a frame's first
    pipeline only feeds to data consumers, so a body nothing runs is not read as a script.
    The one cut, at the top level (*descended* False) and in every descended frame. A body
    stays when any command on the frame may run a shell (``bash <<EOF``, ``cat <<'EOF' |
    bash``, ``env bash``, a ``$var`` program), or when an unquoted body expands (``$`` or a
    backtick). Only the first pipeline is cut, because an earlier command can rebind a
    consumer's name (``alias``, ``hash -p``, a function); a group, compound command,
    subshell, substitution or ``<(`` / ``>(`` on the frame cuts nothing. In a descended
    frame an output redirect cuts nothing too, because there a trailing ``exit`` counts as
    inert. Removing text the scanner would otherwise read lowers only refusals this PR adds,
    never one origin/main's reading makes."""
    if "<<" not in text or ">(" in text or "<(" in text:
        return text
    if _consumer_resolution_redefined(text):  # the consumer may not be the real program
        return text
    cmds = read_commands(text, heredocs=True, nested=False)
    for c in cmds:
        if c.argv and (c.argv[0].raw in _COMPOUND_HEADS or c.argv[0].raw.endswith("()")):
            return text
        if c.separator in ("(", ")") or "`" in c.separator:
            return text
    # A trailing ``exit`` counts as inert only in a descended frame where nothing can place
    # bytes in a file (:func:`_frame_may_write`): otherwise ``exit`` could run a
    # ``~/.bash_logout`` the frame wrote, so it keeps the body there. A writing consumer
    # with no ``exit`` (``cat > f``, ``tee f``) still only writes data, so it cuts.
    if _list_may_run_a_body(text, cmds, descended=descended and not _frame_may_write(cmds)):
        return text
    first = []
    for c in cmds:
        first.append(c)
        if c.separator not in ("|", "|&"):
            break
    cuts: "list[tuple[int, int]]" = []
    for cmd in first:
        for doc in cmd.heredocs:
            if doc.quoted or not any(ch in text[doc.start : doc.end] for ch in "$`"):
                cuts.append((doc.start, doc.end))
        for word, target in cmd.redirects:
            if not word.raw.startswith("<<<"):
                continue
            op = len(word.raw) - len(word.raw.lstrip("<"))
            glued = [s for s in word.steps if s.start >= word.start + op]
            if glued and _steps_expand_nothing(glued):
                cuts.append((glued[0].start, word.end))
            elif not glued and target is not None and _steps_expand_nothing(target.steps):
                cuts.append((target.start, target.end))
    for start, end in sorted(cuts, reverse=True):
        text = text[:start] + text[end:]
    return text


def _carry_case(before: str, after: str, cased: "str | None") -> "str | None":
    """The as-typed twin of *after*, a transform of the lowered frame *before*, read off the
    as-typed frame *cased*. The scanner's frame transforms (the fold, the printed-script
    read, the data-body cut) only delete characters, so *after* is a subsequence of *before*
    and its twin is *cased* at the same indices: equal in length to *after*, and lowering to
    it. One pass, linear. ``None`` in, or an *after* that is not such a subsequence, gives
    ``None``, so the frame is judged lowered."""
    if cased is None or len(cased) != len(before):
        return None
    if after == before:
        return cased
    out: "list[str]" = []
    j = 0
    for ch in after:
        while j < len(before) and before[j] != ch:
            j += 1
        if j == len(before):
            return None
        out.append(cased[j])
        j += 1
    return "".join(out)


def _cased_body(text: str, cased: "str | None", start: int, end: int, body: str) -> "str | None":
    """The as-typed text of the substitution *body* found in ``text[start:end]``, read from
    *cased* by the same span; ``None`` when there is no as-typed frame."""
    if cased is None:
        return None
    at = text.find(body, start, end)
    if at < 0:
        return None
    found = cased[at : at + len(body)]
    return found if found.lower() == body else None


def _without_escaped_opener_spans(text: str) -> str:
    """*text* with each escaped-opener span blanked, for the scanner leg's line judgement.

    An escaped ``\\$(`` or ``\\``` is found by the test main's ``_substitution_reaches_self``
    uses to unescape one level down, read by :func:`_iter_shell_chars`. Where the escape
    stands, bash reads it as literal text (``echo \\$(x)`` prints ``$`` then meets a bare
    ``(``), so nothing in the span runs at this level; whether it runs one level down is main's
    reading's decision. The span runs from the escaped ``\\$(`` to the unquoted, unescaped
    ``)`` that closes it at the same depth, or from an escaped backtick to the next escaped
    backtick. A span opened inside a double-quoted string ends at that string's closing quote;
    if the string never closes, the span is left unblanked. An unterminated span outside
    quotes runs to the end of *text*. Each span character becomes a blank (a newline stays a
    newline), so the length and the text outside every span are unchanged."""
    if "\\$(" not in text and "\\`" not in text:
        return text
    out = list(text)
    opener = None  # ("paren", depth) or ("tick", 0) while inside a span
    start = quoted = 0
    for step in _iter_shell_chars(text):
        if opener is None:
            if step.text == "\\`" and step.state == 2:
                # Outside double quotes an escaped backtick is one literal character and
                # delimits nothing, so it opens no span there.
                opener, start, quoted = ("tick", 0), step.offset, True
            elif step.text == "\\$" and text.startswith("\\$(", step.offset):
                opener, start, quoted = ("paren", 0), step.offset, step.state == 2
            continue
        kind, depth = opener
        end = None
        if quoted and step.state != 2:
            # An escape inside double quotes is literal only to the closing quote: the
            # span ends there, and the text after it is judged as before.
            end = step.offset
        elif kind == "tick" and step.text == "\\`":
            end = step.offset + len(step.text)
        elif kind == "paren" and step.offset > start + 2 and step.text in ("(", ")"):
            if not quoted and not step.active:
                continue
            depth += 1 if step.text == "(" else -1
            if depth < 0:
                end = step.offset + 1
            opener = (kind, depth)
        if end is not None:
            for i in range(start, end):
                out[i] = "\n" if text[i] == "\n" else " "
            opener = None
    if opener is not None and not quoted:
        # Unterminated outside quotes: the escape stands for the rest of the text. Inside a
        # double-quoted string that never closes, the span is left unblanked and judged.
        for i in range(start, len(text)):
            out[i] = "\n" if text[i] == "\n" else " "
    return "".join(out)


def _folded_scanner_reaches_self(
    text_lower: str, raw_text: "str | None" = None, *, own_line: bool = False
) -> bool:
    """The fold scanner leg: fold ``\\``-newline continuations, descend into every executed
    shell-script payload, and judge each line with :func:`_is_ssh_to_self`. This runs
    ALONGSIDE :func:`_substitution_reaches_self` (origin/main's reading, sharing its reads);
    ``_reaches_self_over_ssh`` refuses if either refuses, so this leg only ADDS refusals
    and can never lose one main's reading makes.

    Each body is judged one level at a time: a nested body that the static splice can
    never resolve (one holding ``$``, a backtick or a paren) is replaced by one word,
    and is judged on its own when its turn comes. So each level is read once, and the
    work grows linearly with the nesting depth.
    """
    # Prefilter, widened for the fold: short-circuit only a line that names NO ssh verb AND
    # carries no ``\``-newline continuation. A split verb (``s?``-``\``-newline-``h``) is
    # hidden on the unfolded line and inside the outer ``'...'``, so a plain verb prefilter
    # would short-circuit a line the fold-and-judge would refuse; admitting any line with a
    # continuation lets the split verb reach the fold, while a data-consumer argv with no
    # continuation and no ssh verb still short-circuits here -- so the descent is not run
    # per payload and the argv sweep stays linear.
    # The as-typed twin, built before the descent so each substitution body is read with its
    # words as typed, as main's reading judges it.
    cased0 = raw_text if raw_text is not None and raw_text.lower() == text_lower else None
    if not (_line_may_name_ssh_verb(text_lower) or "\\\n" in text_lower):
        return False
    seen: set[tuple[str, bool]] = set()
    # (text, as typed, judge it, allow join, data cut allowed): the caller judged the line
    # itself. The as-typed twin rides beside each frame through the fold, the printed-script
    # read and the cut (:func:`_carry_case`), and each substitution body is read off it by
    # the same span, so a body is judged with its words as typed, as main's reading judges it.
    work: "list[tuple[str, str | None, bool, bool, bool]]" = [
        (text_lower, cased0, False, True, True)
    ]
    while work:
        text, cased, judge, allow_join, cut_ok = work.pop()
        # bash removes a ``\``-newline line continuation while reading a script, before it
        # tokenizes, so fold each frame the way bash runs it: a verb split across a
        # continuation (``s?\``-newline-``h``) is read whole, and a continuation is never
        # mistaken for a command separator. Continuations still inside single quotes are
        # left to the level that strips those quotes, and a quoted heredoc body is left
        # literal, as bash leaves it.
        folded = _fold_outside_quoted_heredocs(text)
        cased, text = _carry_case(text, folded, cased), folded
        # A frame that is exactly ``$(cat <<'TAG' … TAG)`` runs what cat prints: the quoted
        # body, word for word. Read that body as the frame, so ``echo ssh localhost`` in it
        # is an echo and ``ssh localhost id`` in it is a connection.
        printed = _PRINTED_SCRIPT_RE.fullmatch(text)
        if printed is not None:
            cased = None if cased is None else cased[printed.start(2) : printed.end(2)]
            text = printed.group(2)
        # A frame's children may drop a data body unless something above them can run
        # what they print or write; the wrapper's own shape does not matter.
        child_cut_ok = cut_ok and not _frame_output_may_run(text)
        if judge and cut_ok:  # a body only a data consumer reads, and nothing can run, is data
            cut = _cut_data_bodies(text)
            cased, text = _carry_case(text, cut, cased), cut
        live = any(op in text for op in ("$(", "`", "<(", ">(")) or bool(
            _PROCSUB_CONTINUATION_RE.search(text)
        )
        subs = _live_substitutions(text) if live else []
        view, cased_view = text, cased
        for start, end, body in reversed(subs):
            if any(c in body for c in "$`()"):
                view = view[:start] + "_" + view[end:]
                if cased_view is not None:
                    cased_view = cased_view[:start] + "_" + cased_view[end:]
            elif _without_quoted_heredoc_text(body) != body:
                # The text a bare ``cat`` prints from a quoted heredoc inside a substitution
                # is data, as main's substitution reading cuts it; the body is judged there.
                view = view[:start] + "_" + view[end:]
                if cased_view is not None:
                    cased_view = cased_view[:start] + "_" + cased_view[end:]
        # An escaped opener is text at this level. Whether it runs one level down is main's
        # reading's decision, taken first; when main's reading allows, the frame is judged
        # without the escaped-opener spans. The descent below reads the payload as written.
        if judge and ("\\$(" in text or "\\`" in text):
            if _substitution_reaches_self(text, cased):
                return True
            view = _without_escaped_opener_spans(view)
            if cased_view is not None:
                cased_view = _without_escaped_opener_spans(cased_view)
        # A body holding ``<<`` gets no here-document data view, as in main's reading.
        if judge and _judged(text, view, None if "<<" in view else cased_view):
            return True
        # Descend into every executable shell-script payload the text carries (``bash -c``
        # / ``sh -c`` / ``eval`` / ``env -S`` / here-string), at any depth, and JUDGE each
        # as a command line of its own. A self-ssh on a later line of a ``bash -c`` script,
        # a line a ``;`` ``&`` ``|`` separator hides from the line read, or in a heredoc that
        # script's shell runs, is not visible on the line itself: the whole-line separator
        # mask turns the script's own separators into data, so the line read never sees the
        # second command. The payload, read whole with its separators live, does. A printed
        # payload (``echo bash -c '...'``) is judged too, but the line read already refuses a
        # printed self-ssh, so this adds no allowed case; and a heredoc body a shell runs is
        # read, which is the goal, while a data reader's body the shell only prints is the
        # floor's documented over-refusal, as on the line itself. A joined frame must not
        # re-join the same words into shrinking suffixes.
        joined_here: set[str] = set()
        # A body a program runs is a script; a body nothing runs is data, cut at the top
        # level and in every descended frame by ``_cut_data_bodies`` (a scheduler body is
        # not read here -- that reading is deferred to the follow-up).
        # The print-only exemption suppresses descent only when it was inherited clean: the
        # frame's data bodies were cuttable (``cut_ok``) and nothing on it can change what a
        # bare consumer name runs. A frame that redefines ``echo`` to execute its arguments
        # (an exported function, an ``alias``, a ``PATH`` swap) still reads as all-``echo``
        # here, so without this guard its payload would be dropped as printed while the real
        # consumer runs it.
        # On the submitted line (*own_line*, its top frame) that holds other commands too, an
        # ``echo`` whose output can only reach the terminal is dropped the same way, under the
        # same two conditions, and the rest is read. A script or a descended frame is read
        # whole: where its output goes is decided by the line around it.
        descent = text if judge else _cut_data_bodies(text, descended=False)
        if own_line and not judge and cut_ok and "echo" in descent:
            trimmed = _without_terminal_prints(descent)
            if trimmed != descent and not _consumer_resolution_redefined(text):
                descent = trimmed
        nested = (
            []
            if _only_prints(text) and cut_ok and not _consumer_resolution_redefined(text)
            else _nested_shell_payloads(
                _tokens(descent, preserve=True),
                allow_join=allow_join,
                joined_out=joined_here,
            )
        )
        # Admit each distinct payload once, updating ``seen`` as it is admitted: a frame
        # can hand back the SAME body many times (``bash bash ... -c 'echo x x ...; ssh'``),
        # and queuing each copy would re-tokenize one body over and over -- quadratic work
        # for one verdict. The per-call memo already serves a repeat read, but not queuing
        # the repeat at all keeps the descent linear in the distinct bodies.
        # Key the dedup on the CUT STATE the payload is admitted with, not its text alone: a
        # frame can carry the same body twice, once under a clean parent (``cut_ok=True``) and
        # once under a parent that runs its output (``child_cut_ok=False``). Keying on text
        # alone drops the dirty copy onto the clean one; the clean copy then reads as print-only
        # and stops the descent, defeating the F1 guard. The dirty reading descends strictly
        # more, so distinct keys only collapse clean-onto-clean or dirty-onto-dirty.
        fresh: list[str] = []
        for p in map(_unglued, nested):
            if (p, child_cut_ok) not in seen:
                seen.add((p, child_cut_ok))
                fresh.append(p)
        # The one drop point of the as-typed twin: a nested shell payload is a dequoted
        # token string with no offsets into the frame, so it is judged lowered, exactly as
        # main's substitution reading judges a shell payload.
        work += [(p, None, True, p not in joined_here, child_cut_ok) for p in fresh]
        message = bool(subs) and _is_message_line(text, [(s, e) for s, e, _b in subs])
        for start, end, body in subs:
            cased_body = _cased_body(text, cased, start, end, body)
            body = _without_quoted_heredoc_text(body, message)
            if cased_body is not None:
                cased_body = _without_quoted_heredoc_text(cased_body, message)
                if cased_body.lower() != body:
                    cased_body = None
            if (body, False) not in seen:
                seen.add((body, False))
                work.append((body, cased_body, True, True, False))
    return False


def _substitution_reaches_self(text_lower: str, raw_text: "str | None" = None) -> bool:
    """True if a substitution body that bash runs in *text_lower* reaches this host,
    judged as a command line of its own.

    Each body is judged one level at a time: a nested body that the static splice can
    never resolve (one holding ``$``, a backtick or a paren) is replaced by one word,
    and is judged on its own when its turn comes. So each level is read once, and the
    work grows linearly with the nesting depth.

    *raw_text* is *text_lower* as written. A body is judged with its words as written,
    as the line itself is (``sudo -H`` takes no value, ``sudo -h`` does), where they
    read to the same spans and bodies; elsewhere, in a shell payload, and when it holds
    ``<<``, it is judged lowered.
    """
    if not _line_may_name_ssh_verb(text_lower):
        return False
    seen: "set[tuple[str, str | None, bool]]" = set()
    # (text, as written, judge it, allow join): the caller judged the line itself.
    work: "list[tuple[str, str | None, bool, bool]]" = [(text_lower, raw_text, False, True)]
    while work:
        text, cased, judge, allow_join = work.pop()
        live = "$(" in text or "`" in text
        subs = _live_substitutions(text) if live else []
        written = subs if not live or cased is None or cased == text else _live_substitutions(cased)
        if cased is not None and (
            cased.lower() != text or [(s, e, b.lower()) for s, e, b in written] != subs
        ):
            cased, written = None, subs
        view, cased_view = text, cased
        for start, end, body in reversed(subs):
            if any(c in body for c in "$`()"):
                view = view[:start] + "_" + view[end:]
                if cased_view is not None:
                    cased_view = cased_view[:start] + "_" + cased_view[end:]
        # What a body prints is the line's to run (``eval "$(cat <<EOF ...)"``), so a
        # body holding ``<<`` gets no here-document data view.
        if judge and _judged(text, view, None if "<<" in view else cased_view):
            return True
        if live:
            # A payload with no substitution opener holds no body; the line's own
            # frame walk already judges the payload itself.
            # A joined frame must not re-join the same words into shrinking suffixes.
            joined_here: set[str] = set()
            nested = _nested_shell_payloads(
                _tokens(text), allow_join=allow_join, joined_out=joined_here
            )
            fresh = [p for p in nested if (p, None, False) not in seen]
            seen.update((p, None, False) for p in fresh)
            work += [(p, None, False, p not in joined_here) for p in fresh]
            # One quoting level down, a payload read from double quotes runs with its
            # escaped openers live (``eval "echo \$(...)"``), and no frame walk judges it:
            # read the text again with each escaped ``$(`` or backtick opener inside double
            # quotes unescaped, as bash hands it on. Single-quoted and ANSI-C text keeps its
            # backslashes, and so does a heredoc body, blanked out of the walk as in
            # ``_live_substitutions``.
            if "\\$(" in text or "\\`" in text:
                scan = text
                docs = read_commands(text, heredocs=True) if "<<" in text else []
                for doc in [doc for cmd in docs for doc in cmd.heredocs]:
                    blank = "".join(c if c == "\n" else " " for c in text[doc.start : doc.end])
                    scan = scan[: doc.start] + blank + scan[doc.end :]
                down = "".join(
                    (
                        step.char
                        if step.state == 2
                        and (step.text == "\\`" or scan.startswith("\\$(", step.offset))
                        else text[step.offset : step.offset + len(step.text)]
                    )
                    for step in _iter_shell_chars(scan)
                )
                joined_down: set[str] = set()
                for p in _nested_shell_payloads(
                    _self_tokens(down), allow_join=allow_join, joined_out=joined_down
                ):
                    # As in a body, the text a ``cat`` prints from a quoted heredoc is data.
                    cut = _without_quoted_heredoc_text(p)
                    if p not in nested and (cut, None, True) not in seen:
                        seen.add((cut, None, True))
                        work.append((cut, None, True, p not in joined_down))
        message = bool(subs) and _is_message_line(text, [(s, e) for s, e, _b in subs])
        for (start, _end, body), (_s, _e, cased_body) in zip(subs, written):
            body = _without_quoted_heredoc_text(body, message)
            kept = None if cased is None else _without_quoted_heredoc_text(cased_body, message)
            bodies = [(body, kept)]
            if text[start] == "`" and "\\" in body:
                # Bash removes the backslash before ``$``, a backtick or ``\`` in a
                # backtick body before it reads the body, wherever it sits there.
                unescaped = [_BACKTICK_BODY_ESCAPE_RE.sub(r"\1", t) for t in (body, kept or "")]
                bodies.append((unescaped[0], None if kept is None else unescaped[1]))
            for item in bodies:
                if (*item, True) not in seen:
                    seen.add((*item, True))
                    work.append((*item, True, True))
    return False


# A backslash before a path-name character: on Windows PowerShell runs the line, and
# there it separates path components (``C:\Windows\System32\OpenSSH\ssh.exe``,
# ``.\ssh.exe``) instead of escaping the next character as POSIX shell rules do.
_PATH_SEPARATOR_BACKSLASH_RE = re.compile(r"\\(?=[\w.?*\[-])")
# The word at a command start, past a PowerShell call operator ``&``. A quoted word is
# taken whole (it may hold blanks).
_PROGRAM_WORD_RE = re.compile(r"""[ \t]*(?:&[ \t]*)?('[^']*'|"[^"]*"|[^\s;&|()<>'"]+)""")
_COMMAND_SEPARATORS = frozenset(";&|\n(")


def _with_backslash_path_separators(text: str) -> str:
    """*text* with each backslash before a path-name character read as ``/``, in the
    word where each command starts.

    The tokenizer drops an unquoted backslash and keeps a quoted one, and the program
    basename splits on ``/`` only, so neither reading isolates ``ssh.exe`` at the end of
    a Windows path. A backslash before a quote, a blank, a separator or another
    backslash is left as written, so the quoting the tokenizer reads is unchanged. An
    argument keeps its POSIX reading, so a file operand (``git add tools\\ssh.exe``) is
    not read as a program. A command starts at the line's start or after an unquoted,
    unescaped ``; & | ( newline``, so a separator inside a quoted argument
    (``git commit -m 'a; C:\\x\\ssh.exe'``) starts nothing. One pass, linear in *text*.
    """
    out: list[str] = []
    i, n, quote, at_start = 0, len(text), "", True
    while i < n:
        if at_start:
            at_start = False
            match = _PROGRAM_WORD_RE.match(text, i)
            if match is not None:
                word = match.group(1)
                out.append(text[i : match.start(1)])
                out.append(_PATH_SEPARATOR_BACKSLASH_RE.sub("/", word))
                i = match.end()
                continue
        ch = text[i]
        if quote == '"' and ch == "\\":
            out.append(text[i : i + 2])
            i += 2
            continue
        if quote:
            quote = "" if ch == quote else quote
        elif ch == "\\":
            out.append(text[i : i + 2])
            i += 2
            continue
        elif ch in "'\"":
            quote = ch
        elif ch in _COMMAND_SEPARATORS:
            at_start = True
        out.append(ch)
        i += 1
    return "".join(out)


def _reaches_self_over_ssh(text_lower: str, raw_text: "str | None" = None) -> bool:
    """:func:`_is_ssh_to_self` on *text_lower*, on each quoted assignment script in it,
    read whole (the separator mask would turn a script's own separators into data),
    and on each substitution body bash runs in it or in those scripts. Either the
    quote-aware reading or main's splice reading (*_MAIN_READING*) of the line refusing
    refuses, and so does the line read with Windows path backslashes as ``/``
    (:func:`_with_backslash_path_separators`); the bodies are judged once, in the
    quote-aware reading. *raw_text* is the command as submitted, for the wrapper option
    words of the line and its bodies."""
    if _CALL_VIEWS.get() is None:  # one memo for both legs, also outside a gate call
        return sharing_views(_reaches_self_over_ssh)(text_lower, raw_text)
    scripts = _quoted_assignment_scripts(text_lower)
    if _is_ssh_to_self(text_lower, own_line=True, raw_text=raw_text) or any(
        map(_is_ssh_to_self, scripts)
    ):
        return True
    # Belt by construction: origin/main's own substitution reading, unedited except that its
    # two reads go through the per-call reads both legs share (pinned), runs as one leg; the folding, script-descending scanner runs as the other. Refuse
    # if EITHER refuses, so the fold can only ADD refusals and never lose one main makes.
    if _substitution_reaches_self(text_lower, raw_text) or any(
        map(_substitution_reaches_self, scripts)
    ):
        return True
    # A ``\``-newline continuation inside a command word (``s?\``-newline-``h``) folds to a
    # glob that fnmatches the ssh binary's name, which the unfolded line reading above misses.
    # Read the FOLDED line through the own-line reading, which glob-matches a command word
    # against the ssh verbs; it only ADDS a refusal where folding exposes such a word.
    folded = _fold_outside_quoted_heredocs(text_lower)
    if (
        folded != text_lower
        and _line_may_name_ssh_verb(folded)
        and not _line_may_name_ssh_verb(text_lower)
        and _is_ssh_to_self(folded, own_line=True)
    ):
        return True
    # Extra pass, ADDED to the readings above: escape the quote an own-line body
    # leaves open so the text after the closing line reads unquoted, catching a
    # self-ssh a pairing quote would otherwise bury. Run only when a here-document
    # is present; the readings above and the main reading below keep a body's
    # quotes as origin/main read them, so this pass only adds a denial.
    if "<<" in text_lower:
        token = _HEREDOC_RESET.set(True)
        try:
            if _is_ssh_to_self(text_lower, own_line=True, raw_text=raw_text) or any(
                map(_is_ssh_to_self, scripts)
            ):
                return True
        finally:
            _HEREDOC_RESET.reset(token)
    # Extra pass, ADDED to the readings above: a nested shell payload that spans
    # lines is read as a command line of its own. The line's frame walk reads the
    # payload from text whose quoted newlines are masked to data, so a command on a
    # later line of the payload, or one bash runs from a here-document the payload
    # opens, is not seen there. As for a substitution body, the text of a quoted-tag
    # body a bare ``cat`` prints is cut first; the rest is found on the words as
    # written, so a body no program runs stays data. The payloads are found in the
    # self floor's here-document data view, under the guards ``_is_ssh_to_self``
    # takes it with, so a payload written in a body no program runs is not read.
    if "\n" in text_lower:
        cased = raw_text if raw_text is not None and raw_text.lower() == text_lower else None
        view = text_lower
        if (
            cased is not None
            and "\r" not in text_lower
            and not any("<<" in ln and ln.endswith("\\") for ln in text_lower.split("\n"))
        ):
            view = _heredoc_data_view(cased).lower()
        # Body bounds are found on the words as written (bash closes a heredoc only on its
        # tag with case); a message line's body is read to its ``)`` when the flag cuts text.
        same = cased if cased is not None and len(cased) == len(text_lower) else None
        spans = _double_quoted_substitution_spans(same) if same else []
        message = bool(spans) and _is_message_line(text_lower, [(a, e) for a, e, _p in spans])
        bounds = {a + 2: e - p for a, e, p in spans if message}
        for source in _shell_payload_sources(view):
            if source == view or "\n" not in source:
                continue
            at = len(text_lower) - len(source)
            body = text_lower[at : bounds.get(at, at)] if text_lower.endswith(source) else ""
            if _without_quoted_heredoc_text(body, True) != _without_quoted_heredoc_text(body):
                source = body
            payload_cased = _cased_payload(cased, text_lower, source)
            if payload_cased is not None:
                payload_cased = _without_quoted_heredoc_text(payload_cased)
            payload = _without_quoted_heredoc_text(source)
            if _is_ssh_to_self(payload, raw_text=payload_cased):
                return True
    # A line that only prints (``echo x='bash -c …' > notes.txt``) runs none of its
    # quoted assignment scripts, so the scanner leg reads none of them -- unless the line can
    # redefine what the bare consumer runs (``env PATH=… echo …``), when the print is not a
    # proven print and the scripts are read.
    printed_only = _only_prints(text_lower) and not _consumer_resolution_redefined(text_lower)
    # Each quoted assignment script is judged FOLDED as well as by the fold-aware scanner: the
    # scanner does not judge a top frame it is handed (its premise is that the caller judged the
    # line), and the caller judged the script only unfolded, so a verb split by a ``\``-newline
    # on a later line of the script -- behind a leading assignment that made the payload
    # resolver hand the script over as its own frame -- is read whole here.
    if _folded_scanner_reaches_self(text_lower, raw_text, own_line=True) or any(
        _folded_scanner_reaches_self(s) or _is_ssh_to_self(_fold_outside_quoted_heredocs(s))
        for s in (() if printed_only else scripts)
    ):
        return True
    token = _MAIN_READING.set(True)
    try:
        if _is_ssh_to_self(text_lower, own_line=True, raw_text=raw_text) or any(
            map(_is_ssh_to_self, scripts)
        ):
            return True
    finally:
        _MAIN_READING.reset(token)
    # shortcut: only a command's first word and only the line itself get the path reading,
    # not an argument (``cmd /c C:\\...\\ssh.exe``), a quoted script or a substitution body;
    # widen it if a Windows path there is reported.
    path_text = _with_backslash_path_separators(text_lower)
    if path_text == text_lower:
        return False
    path_raw = None if raw_text is None else _with_backslash_path_separators(raw_text)
    return _is_ssh_to_self(path_text, own_line=True, raw_text=path_raw)
