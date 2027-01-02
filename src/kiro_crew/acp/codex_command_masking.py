"""Codex's masked copy of a command, read back against the command it masks.

Codex shows a command in its thread item with each span its secret patterns match
replaced by ``[REDACTED_SECRET]``, and it asks approval for the exact command
(Codex app-server: ``CommandExecutionPresentation::from_raw`` applies
``codex_secrets::redact_secrets`` to the item; ``bespoke_event_handling.rs``: "Approval
requests retain the exact command; only history is redacted"). codex-acp puts the
item's ``{command, cwd}`` on the call's ``tool_call`` frame and the approval's on its
permission request, so the two commands differ for every command with a match.

:func:`is_codex_masked_copy` says that one command is exactly the other as Codex masks
it, and that each span the mask hides is plain secret data where its reader takes it as
data. It never says the masked copy can be judged: only the exact command is. The
person who approves reads the masked copy, so a span is accepted only where hiding it
cannot hide what runs:

- Characters. The span, read without an earlier pass's mask, is letters, digits and
  ``_.+=-``, and it does not start with ``-`` or ``=``. So it is never an option, a path,
  an ``@file``, a glob, a quote, a ``$`` or another character the shell reads.
- Position, in the script the POSIX shell runs: the command itself, the script of a
  whole ``sh|bash|zsh -c|-lc`` line, or the script a command states as one shell-quoted
  word. The span is one of two things. It is the value of a ``NAME=value`` word that
  the shell assigns, before the program or after ``export`` (``TOKEN=<span>``). ``NAME``
  holds ``key``, ``token``, ``secret``, ``pass``, ``cred`` or ``auth`` in any case, and
  it is not a variable that the shell reads by itself, so ``cd`` cannot read a hidden
  ``HOME``, ``CDPATH`` or ``OLDPWD`` as a path. Or it is
  the value of a header that ``curl -H`` or ``curl --header`` sends, after the visible
  ``Name: `` or ``Name: Bearer `` head (``-H 'Authorization: Bearer <span>'``). Any other
  argument is refused, because its program can read it as code: ``git -c alias.x=<span>``
  names a subcommand and ``python3 -c "x: <span>"`` is Python.
- Reads through the shell. No span is accepted in a script that can read a hidden
  value back and use it as a file or a command, as ``rm "${_#*=}"`` does after
  ``export TOKEN=<span>``. The scan must read the whole script. The script, in any
  quoting, has no ``$`` and no backquote, so it expands no parameter and substitutes no
  command. It defines no function, assigns no array and no ``PATH``, and has no ``((``
  or ``[[``. It has no ``eval``, ``let``, ``declare``, ``typeset``, ``local``,
  ``nameref``, ``printenv``, ``set`` with no option, and no ``env`` or ``export`` with
  no assignment after it. A builtin or reserved word in the program's place is one of a
  short list that reads no variable, script text, job or history: ``cd``, ``echo``,
  ``export``, ``printf``, ``test``, ``if`` and ``while`` among them. So ``alias``,
  ``trap``, ``fc``, ``history``, ``jobs`` and ``source`` refuse every span. ``set``
  takes only ``-e``, ``-u`` and ``-o pipefail``, so ``set -x`` cannot print the script.
- Reads of the variable. A span in a ``NAME=value`` word is also refused when the
  script names the variable again, in any spelling of any word (``rm "$password"``).
- Shell. A command that runs in PowerShell, or names PowerShell or ``cmd.exe``, is never
  a masked copy: its grammar is not the one read here.

The position comes from a scan of quote state and word starts (:func:`_layout`), not a
shell parser. The scan stops at the first construct it does not model, and then no span
in the script is accepted. Every other request keeps the reuse refusal.

A program that gets the value, from its environment or as a header, can still use it as
it wants. Any program can also read the shell's command line, which holds each hidden
value, from the process table. The card shows each program and its visible arguments.
The scan does not follow a name that code builds at run time, such as
``'pass' + 'word'`` in a Python string, or the output of a program the script then
reads, such as ``curl -v``, which prints the headers it sends. A function or alias that
the user's own startup files define is outside the script, so the scan does not see it.
The check reads each script once, in time linear in its length.
"""

from __future__ import annotations

import bisect
import json
import re
from collections.abc import Iterable
from typing import Any, NamedTuple

from kiro_crew.security.paths import MAX_SCANNABLE_COMMAND_CHARS

#: The text Codex writes in place of a span its patterns match.
CODEX_SECRET_MASK = "[REDACTED_SECRET]"

# The four patterns of ``redact_secrets`` (codex-rs/secrets/src/sanitizer.rs, Codex CLI
# 0.179.0), applied in its order. A copy matches only when they turn the request's own
# command into the frame's command exactly, so a frame that shows any other text never
# matches. A Codex release that masks differently makes the copies stop matching, and
# those requests are refused again. Each pattern ends with the group it hides.
_BEARER_TOKEN = re.compile(r"(?i:\bBearer)[ \t]+([A-Za-z0-9._~+/-]{16,}=*)")
_OPENAI_KEY = re.compile(r"sk-[A-Za-z0-9]{20,}")
_AWS_ACCESS_KEY_ID = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_SECRET_ASSIGNMENT = re.compile(
    r"""(?i)\b(api[_-]?key|token|secret|password)\b(\s*[:=]\s*)(["']?)([^\s"']{8,})"""
)
#: What Codex writes before a bearer token's mask, whatever case and blanks it had.
_BEARER_SHOWN = "Bearer "

#: The characters of a hidden span: a token, a key or a password.
_SECRET_DATA = re.compile(r"[A-Za-z0-9_.+=-]+")
#: The visible head of a shell word: ``NAME=``, ``--option=``, ``name:``. Its body holds
#: no ``=`` or ``:``, so a word has at most one.
_NAMED_HEAD = re.compile(r"(?:--?[A-Za-z0-9]|[A-Za-z0-9_])[A-Za-z0-9_.-]*[=:]")
#: The visible head of a quoted header value that a span may follow: ``Name: `` or
#: ``Name: Bearer ``, in any case and with the blanks Codex's bearer pattern reads.
_HEADER_HEAD = re.compile(r"[A-Za-z0-9_-]+: (?:(?i:bearer)[ \t]+)?")
#: A word the shell reads as ``NAME=value`` when it comes before the program.
_ASSIGNMENT_WORD = re.compile(r"""[A-Za-z_][A-Za-z0-9_]*(?:\[[^]\s'"\\;&|()<>`]*\])?\+?=""")
#: A word in the name of a variable that holds a secret. Of the variables that bash or
#: zsh reads by itself, such as ``HOME``, ``CDPATH`` and ``IFS``, only
#: :data:`_SHELL_NAMES_WITH_A_SECRET_WORD` have a name with such a word.
_SECRET_NAME = re.compile(r"(?i)key|token|secret|pass|cred|auth")
_SHELL_NAMES_WITH_A_SECRET_WORD = frozenset(
    "comp_key key keyboard_hack keymap keymaps keys keys_queued_count keysyms keytimeout"
    " zcurses_keycodes".split()
)
#: Text with which a script can read a hidden value back through the shell, in any
#: quoting: a ``$`` or a backquote (any expansion or substitution, ``$_`` and
#: ``$BASH_COMMAND`` included), a function definition, an array assignment, a word that
#: prints every variable or evaluates a value as code or arithmetic.
_SHELL_READS = re.compile(
    r"[$`]|\(\s*\)|=\(|\(\(|\[\["
    r"|(?<![A-Za-z0-9_-])(?:compgen|declare|eval|float|integer|let|local|nameref|printenv"
    r"|readonly|typeset)(?![A-Za-z0-9_-])"
    r"|(?<![A-Za-z0-9_-])set(?![A-Za-z0-9_-])(?![ \t]+[-+])"
    r"|(?<![A-Za-z0-9_-])(?:env|export)(?![A-Za-z0-9_-])(?![ \t]+[A-Za-z_][A-Za-z0-9_]*=)"
)
#: The builtins and reserved words of bash and zsh.
_SHELL_WORDS = frozenset(
    "! - . : [ [[ ]] { } alias autoload bg bind bindkey break builtin bye caller cap case"
    " cd chdir clone command compadd compcall compctl compdescribe compfiles compgen"
    " complete compopt compquote compset comptags comptry compvalues continue coproc"
    " declare dirs disable disown do done echo echotc echoti elif else emulate enable end"
    " esac eval exec exit export false fc fg fi float for foreach function functions"
    " getcap getln getopts hash help history if in integer jobs kill let limit local log"
    " logout mapfile nameref nocorrect noglob popd print printf private pushd pushln pwd r"
    " read readarray readonly rehash repeat return sched select set setcap setopt shift"
    " shopt source suspend test then time times trap true ttyctl type typeset ulimit umask"
    " unalias unfunction unhash unlimit unset unsetopt until vared wait whence where which"
    " while zcompile zformat zftp zle zmodload zparseopts zprof zpty zregexparse zsocket"
    " zstat zstyle ztcp".split()
)
#: The shell words that can be the program of a script with a hidden value: none of
#: them reads a variable, the script's text, a job or the history.
_PLAIN_SHELL_WORDS = frozenset(
    "! - : [ { } builtin cd command do done echo elif else exec exit export false fi if"
    " nocorrect noglob printf pwd set test then time true unset until wait while".split()
)
#: The arguments of ``set`` that change no output: exit on error, unset names, pipefail.
_PLAIN_SET_ARGUMENT = re.compile(r"[-+][eou]+|(?i:pipefail|errexit|nounset)")
#: The options with which ``curl`` takes the next word as a header to send.
_CURL_HEADER_OPTIONS = frozenset({"-H", "--header"})

# How the scan reads a script.
_BLANKS = " \t"
_WORD_ENDS = frozenset(" \t\n;&|()<>")
#: Constructs the scan does not model; it stops at the first one.
_UNMODELLED_OPERATORS = ("<<", "<(", ">(", "((")
_UNMODELLED_IN_WORD = ("`", "$(", "${", "$[", "$'", '$"')
_UNMODELLED_IN_DOUBLE_QUOTES = ("`", "$(", "${", "$[")
#: Unquoted characters that make the shell expand a word (parameter, glob, brace).
_EXPANDS = frozenset("$*?[{")
#: Words after which a command starts again: reserved words, and the commands that
#: run the command their arguments name after any ``NAME=value`` words.
_COMMAND_LEADS = frozenset(
    "! { } [[ ]] case coproc do done elif else end env esac eval fi for foreach function"
    " if in repeat select sudo then time until while".split()
)
#: Words whose next word is the program itself, with no ``NAME=value`` before it.
_PROGRAM_LEADS = frozenset("- builtin command doas exec nocorrect noglob nohup xargs".split())
#: Shells whose grammar the scan does not read.
_OTHER_SHELLS = frozenset({"cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe"})

# A word's place in its simple command.
_ARG, _ASSIGN, _PROGRAM, _TARGET = range(4)
# What the next word of a simple command can be.
_OPEN, _STRICT, _CLOSED = range(3)


def _mask_pass(
    pattern: re.Pattern[str],
    group: int,
    text: str,
    origin: list[int | None],
    spans: list[str],
    hidden: list[int],
    shown_head: str | None = None,
) -> tuple[str, list[int | None]]:
    """One pattern's pass of the mask over *text*, with *origin* kept beside it.

    Each match keeps its own text up to *group*, or shows *shown_head* there when the
    two differ, then the mask over *group*, which ends the match. *origin* gives, for
    each character, the index of the command's character it shows, or ``None`` for text
    the mask wrote; a shown character keeps its index through each later pass. The
    index of each command character that *group* covers goes on *hidden*. A head that
    the mask writes again, such as ``bearer\\t`` shown as ``Bearer``, hides nothing.
    """
    parts: list[str] = []
    moved: list[int | None] = []
    end = 0
    for m in pattern.finditer(text):
        start, cut = m.start(), m.start(group)
        parts.append(text[end:start])
        moved.extend(origin[end:start])
        head = text[start:cut]
        if shown_head is None or head == shown_head:
            parts.append(head)
            moved.extend(origin[start:cut])
        else:
            parts.append(shown_head)
            moved.extend([None] * len(shown_head))
        spans.append(m.group(group))
        hidden.extend(k for k in origin[cut : m.end()] if k is not None)
        parts.append(CODEX_SECRET_MASK)
        moved.extend([None] * len(CODEX_SECRET_MASK))
        end = m.end()
    parts.append(text[end:])
    moved.extend(origin[end:])
    return "".join(parts), moved


def _mask_passes(command: str, *, aws_key_ids: bool = True) -> tuple[str, list[str], list[int]]:
    """*command* as Codex's ``redact_secrets`` shows it, each span the mask hides, and
    the ascending index in *command* of each character the mask hides.

    With *aws_key_ids* false, the pass over AWS access key ids is left out. Crew's own
    redactor shows those ids, so its display text keeps them.
    """
    spans: list[str] = []
    hidden: list[int] = []
    origin: list[int | None] = list(range(len(command)))
    text, origin = _mask_pass(_BEARER_TOKEN, 1, command, origin, spans, hidden, _BEARER_SHOWN)
    text, origin = _mask_pass(_OPENAI_KEY, 0, text, origin, spans, hidden)
    if aws_key_ids:
        text, origin = _mask_pass(_AWS_ACCESS_KEY_ID, 0, text, origin, spans, hidden)
    text, origin = _mask_pass(_SECRET_ASSIGNMENT, 4, text, origin, spans, hidden)
    return text, spans, sorted(set(hidden))


def _masked_with_spans(command: str, *, aws_key_ids: bool = True) -> tuple[str, list[str]]:
    """*command* as Codex's ``redact_secrets`` shows it, and each span the mask hides."""
    masked, spans, _hidden = _mask_passes(command, aws_key_ids=aws_key_ids)
    return masked, spans


def codex_masked(command: str) -> str:
    """*command* as Codex's ``redact_secrets`` shows it."""
    return _mask_passes(command)[0]


class _Word(NamedTuple):
    """One shell word of a script."""

    role: int
    #: The index in the script of each character of the word's value, in order.
    values: list[int]
    #: The word's value: its text with quotes and escapes removed.
    text: str
    #: How much of the value is a ``NAME=``, ``--option=`` or ``name:`` head, or -1.
    head: int
    #: Whether an unquoted ``$``, glob or brace makes the shell expand it.
    expands: bool


class _Layout(NamedTuple):
    """Where each character of a script sits, up to the first construct not modelled."""

    end: int
    #: Per character before ``end``: the index of its word, or -1 between words.
    word: list[int]
    #: Per character before ``end``: the index of the quote that opens the quoted
    #: string holding it, or -1 outside quotes.
    quote: list[int]
    words: list[_Word]


def _layout(script: str) -> _Layout:
    """Read *script* as a POSIX shell does, as far as quotes, word starts and simple
    commands go.

    A word is ``NAME=value`` only before the program, and the program is the first other
    word of a simple command, after a separator, a newline, a parenthesis or a reserved
    word in the program's place. A redirection's file descriptor leaves the program to
    the next word. So does a word that the shell may expand to nothing, and the next
    word is then never ``NAME=value``. ``#`` at a word start begins a
    comment, and a backslash before a newline joins the lines. The scan stops at command
    or arithmetic substitution, ``${``, ``$'``, ``$"``, a here-document or here-string,
    process substitution, ``((`` and a quote that does not close.
    """
    n = len(script)
    word, quote = [-1] * n, [-1] * n
    words: list[_Word] = []
    slot, target, i = _OPEN, False, 0
    while i < n:
        c = script[i]
        if c in _BLANKS:
            i += 1
        elif c == "\n":
            slot, target, i = _OPEN, False, i + 1
        elif script.startswith("\\\n", i):
            i += 2
        elif c == "#":
            newline = script.find("\n", i)
            i = n if newline < 0 else newline
        elif script.startswith(_UNMODELLED_OPERATORS, i):
            return _Layout(i, word, quote, words)
        elif c in "<>" or script.startswith("&>", i):
            i += 2 if c == "&" else 1
            for _ in range(2):
                if i < n and script[i] in "<>|&":
                    i += 1
            target = True
        elif c in ";&|()":
            slot, target, i = _OPEN, False, i + 1
        else:
            values: list[int] = []
            index, start, expands, stop = len(words), i, False, -1
            while i < n and script[i] not in _WORD_ENDS:
                c = script[i]
                if c == "\\":
                    if i + 1 >= n:
                        stop = i
                        break
                    word[i] = word[i + 1] = index
                    if script[i + 1] != "\n":
                        values.append(i + 1)
                    i += 2
                elif c == "'":
                    close = script.find("'", i + 1)
                    if close < 0:
                        stop = i
                        break
                    word[i] = word[close] = index
                    for k in range(i + 1, close):
                        word[k], quote[k] = index, i
                        values.append(k)
                    i = close + 1
                elif c == '"':
                    word[i], j = index, i + 1
                    while j < n and script[j] != '"':
                        if script.startswith(_UNMODELLED_IN_DOUBLE_QUOTES, j):
                            stop = j
                            break
                        word[j], quote[j] = index, i
                        if script[j] == "\\" and j + 1 < n and script[j + 1] in '$`"\\\n':
                            word[j + 1], quote[j + 1] = index, i
                            if script[j + 1] != "\n":
                                values.append(j + 1)
                            j += 2
                        else:
                            values.append(j)
                            j += 1
                    if stop < 0 and j >= n:
                        stop = i
                    if stop >= 0:
                        break
                    word[j] = index
                    i = j + 1
                elif script.startswith(_UNMODELLED_IN_WORD, i):
                    stop = i
                    break
                else:
                    expands = expands or c in _EXPANDS
                    word[i] = index
                    values.append(i)
                    i += 1
            text = "".join(script[k] for k in values)
            if target:
                role, target = _TARGET, False
            elif slot == _CLOSED:
                role = _ARG
            elif slot == _OPEN and _ASSIGNMENT_WORD.match(script, start):
                role = _ASSIGN
            else:
                role = _PROGRAM
                if expands:
                    # The word can expand to nothing, but the shell read the words
                    # after it as arguments, never as NAME=value words.
                    slot = _STRICT
                elif not (i < n and script[i] in "<>"):
                    slot = _CLOSED
            if role == _PROGRAM and text in _COMMAND_LEADS:
                slot = _OPEN
            elif role == _PROGRAM and text in _PROGRAM_LEADS:
                slot = _STRICT
            head = _NAMED_HEAD.match(text)
            words.append(_Word(role, values, text, -1 if head is None else head.end(), expands))
            if stop >= 0:
                return _Layout(stop, word, quote, words)
    return _Layout(n, word, quote, words)


def _shell_script(command: str, *, spelled: bool) -> tuple[str, list[int]] | None:
    """The script a POSIX shell runs for *command*, and the index in *command* of each
    of its characters, or ``None`` when no POSIX shell runs it as read here.

    The script is *command* itself, or the script word of a whole ``sh|bash|zsh -c|-lc``
    line, or, when *command* is an approval's own (*spelled*), the one shell-quoted word
    it is. The words :func:`_layout` reads must then be the words ``shlex`` reads for the
    reuse check. A PowerShell line, the reuse check's other spelling, runs no POSIX script.
    """
    # Imported at the call: the permission builder imports this module at its call.
    from kiro_crew.acp._dispatch_parts.permission_requests import (
        _approved_script,
        _posix_wrapped_script,
        _shell_words,
    )

    words = _shell_words(command)
    whole = command, list(range(len(command)))
    if not words or (len(words) == 1 and not spelled):
        return whole
    if len(words) > 1 and _posix_wrapped_script(command) is None:
        return None if _approved_script(command) is not None else whole
    layout = _layout(command)
    if layout.end != len(command) or [w.text for w in layout.words] != words:
        return None
    return layout.words[-1].text, layout.words[-1].values


def _is_secret_text(text: str) -> bool:
    return _SECRET_DATA.fullmatch(text) is not None and text[0] not in "-="


def _runs(indices: list[int]) -> list[tuple[int, int]]:
    """Ascending *indices* as ``(start, end)`` runs of consecutive indices."""
    runs: list[tuple[int, int]] = []
    for k in indices:
        if runs and runs[-1][1] == k:
            runs[-1] = (runs[-1][0], k + 1)
        else:
            runs.append((k, k + 1))
    return runs


#: A run of the characters of a shell name.
_NAME_RUN = re.compile(r"[A-Za-z0-9_]+")


class _Script(NamedTuple):
    """A script and what the checks of each hidden span read in it, found in one pass."""

    text: str
    layout: _Layout
    #: Per word: the index of the program word of its simple command, or -1.
    program: list[int]
    #: Per word: whether it follows an ``export`` that has only ``NAME=value`` arguments
    #: before it.
    exported: list[bool]
    #: Each name in lower case, and the index of each word it is in; -1 stands for text
    #: that no word the scan read holds.
    names: dict[str, set[int]]
    #: Whether the script can read a hidden value back through the shell.
    reads: bool


def _read_script(script: str) -> _Script:
    """*script* read once for :func:`_sits_as_secret_data`, in time linear in its length."""
    layout = _layout(script)
    words = layout.words
    program: list[int] = []
    exported: list[bool] = []
    # owner: the last program or NAME=value word, the one a walk back would stop at.
    owner, last_program, only_assignments = -1, -1, False
    for k, word in enumerate(words):
        program.append(owner if owner >= 0 and words[owner].role == _PROGRAM else -1)
        exported.append(only_assignments and words[last_program].text == "export")
        if word.role in (_PROGRAM, _ASSIGN):
            owner = k
        if word.role == _PROGRAM:
            last_program, only_assignments = k, True
        else:
            only_assignments = (
                only_assignments
                and word.role == _ARG
                and _ASSIGNMENT_WORD.match(word.text) is not None
            )
    names: dict[str, set[int]] = {}
    for m in _NAME_RUN.finditer(script):
        names.setdefault(m.group().lower(), set()).add(layout.word[m.start()])
    for k, word in enumerate(words):
        for m in _NAME_RUN.finditer(word.text):
            names.setdefault(m.group().lower(), set()).add(k)
    return _Script(script, layout, program, exported, names, _shell_reads(script, layout, program))


def _shell_reads(script: str, layout: _Layout, program: list[int]) -> bool:
    """Whether *script* can read a hidden value back through the shell, by the module
    docstring's rule, so that no span in it is accepted."""
    if layout.end != len(script) or _SHELL_READS.search(script):
        return True
    words = layout.words
    for k, word in enumerate(words):
        assignment = _ASSIGNMENT_WORD.match(word.text)
        if assignment is not None and (
            "[" in assignment.group() or assignment.group().rstrip("+=").lower() == "path"
        ):
            return True
        if word.role == _PROGRAM:
            if word.text in _SHELL_WORDS and word.text not in _PLAIN_SHELL_WORDS:
                return True
        elif (
            word.role == _ARG
            and program[k] >= 0
            and words[program[k]].text == "set"
            and _PLAIN_SET_ARGUMENT.fullmatch(word.text) is None
        ):
            return True
    return False


def _is_assigned_value(script: _Script, index: int) -> bool:
    """Whether word *index* is a ``NAME=value`` word that the shell assigns: before the
    program, or an argument of an ``export`` that has only such arguments before it."""
    word = script.layout.words[index]
    assignment = _ASSIGNMENT_WORD.match(word.text)
    if assignment is None or assignment.end() != word.head:
        return False
    return word.role == _ASSIGN or (word.role == _ARG and script.exported[index])


def _variable_is_read(script: _Script, index: int) -> bool:
    """Whether the script names the variable that word *index* assigns again, in the raw
    script or in the value of another word, so that it can read the value other than
    through the environment of its program."""
    word = script.layout.words[index]
    places = script.names.get(word.text[: word.head - 1].lower(), set())
    return len(places) > 1 or index not in places


def _is_curl_header(script: _Script, index: int) -> bool:
    """Whether argument word *index* is the header that ``curl -H`` or ``--header`` sends."""
    words = script.layout.words
    if index < 1 or words[index].role != _ARG:
        return False
    option = words[index - 1]
    if option.role != _ARG or option.text not in _CURL_HEADER_OPTIONS:
        return False
    return script.program[index] >= 0 and words[script.program[index]].text == "curl"


def _sits_as_secret_data(script: _Script, start: int, end: int, headers: dict[int, int]) -> bool:
    """Whether ``script.text[start:end]``, hidden, is secret data where the module
    docstring allows it. *headers* caches each quoted string's visible header head."""
    layout = script.layout
    if script.reads or end > layout.end or not _is_secret_text(script.text[start:end]):
        return False
    index, opened = layout.word[start], layout.quote[start]
    if index < 0 or any(
        layout.word[k] != index or layout.quote[k] != opened for k in range(start, end)
    ):
        return False
    word = layout.words[index]
    if word.expands:
        return False
    after_head = word.head > 0 and bisect.bisect_left(word.values, start) == word.head
    if _is_assigned_value(script, index):
        name = word.text[: word.head - 1]
        return (
            after_head
            and _SECRET_NAME.search(name) is not None
            and name.lower() not in _SHELL_NAMES_WITH_A_SECRET_WORD
            and not _variable_is_read(script, index)
        )
    if not _is_curl_header(script, index):
        return False
    if after_head:
        return True
    if opened < 0:
        return False
    if opened not in headers:
        header = _HEADER_HEAD.match(script.text, opened + 1)
        headers[opened] = -1 if header is None else header.end()
    return headers[opened] == start


def _hides_only_secret_data(
    command: str, spans: list[str], hidden: list[int], *, spelled: bool
) -> bool:
    """Whether each span the mask hides in *command* is secret data where its reader
    takes it as data, by the module docstring's rule.

    *spans* and *hidden* are :func:`_mask_passes` of *command*. Each run of hidden
    characters is judged where it sits in the script the shell runs; one outside that
    script is not accepted.
    """
    if not all(_is_secret_text(s.replace(CODEX_SECRET_MASK, "")) for s in spans):
        return False
    if not hidden:
        return True
    found = _shell_script(command, spelled=spelled)
    if found is None:
        return False
    script, at = found
    hidden_set = set(hidden)
    in_script = [j for j, k in enumerate(at) if k in hidden_set]
    if len(in_script) != len(hidden):
        return False
    read = _read_script(script)
    if any(re.split(r"[\\/]", w.text)[-1].lower() in _OTHER_SHELLS for w in read.layout.words):
        return False
    headers: dict[int, int] = {}
    return all(_sits_as_secret_data(read, start, end, headers) for start, end in _runs(in_script))


def codex_masked_title(title: str, commands: Iterable[str]) -> str | None:
    """*title* with Codex's mask over its own matches, or ``None`` when it cannot be shown.

    The mask leaves AWS access key ids shown, as the Crew redactor does.

    ``None`` when *title* is over the scan ceiling, when its own mask hides text that
    :func:`is_codex_masked_copy` would not accept as secret data (the title read as the
    command it may quote), or when a piece of a span the mask hides in any of *commands*
    (each spelling of the request's command) is still in it. A title can quote the
    command in a spelling where the patterns read other context, such as ``'"'"'``
    before a value. The caller then shows the request's command with the hidden spans
    masked. Each piece is only looked up, never replaced, so the title never grows. The
    cost is at most one search per piece over the title, and both are under the scan
    ceiling.
    """
    if len(title) > MAX_SCANNABLE_COMMAND_CHARS:
        return None
    shown, own_spans, hidden = _mask_passes(title, aws_key_ids=False)
    if not _hides_only_secret_data(title, own_spans, hidden, spelled=True):
        return None
    pieces = {
        p
        for c in commands
        for span in _masked_with_spans(c, aws_key_ids=False)[1]
        for p in span.split(CODEX_SECRET_MASK)
    }
    return None if any(p and p in shown for p in pieces) else shown


def _is_masked_copy(own: str, cached: str, *, spelled: bool) -> bool:
    if own == cached or CODEX_SECRET_MASK not in cached:
        return False
    if len(own) > MAX_SCANNABLE_COMMAND_CHARS:
        return False
    masked, spans, hidden = _mask_passes(own)
    return masked == cached and _hides_only_secret_data(own, spans, hidden, spelled=spelled)


def is_codex_masked_copy(own: str, cached: str) -> bool:
    """Whether *cached* is *own* with Codex's mask over at least one span, each of them
    secret data in an argument of a POSIX command (the module docstring's rule).

    *own* is read as an approval's ``command``: one shell-quoted word is the script it
    quotes. Equal commands are not a masked copy. A command over the scan ceiling is not
    compared. A span that holds a path, an ``@file``, a glob or a shell character, that
    names the program, an option or a redirection's file, or that sits in PowerShell, is
    not secret data, so the request stays refused as a reused call id.
    """
    return _is_masked_copy(own, cached, spelled=True)


def is_masked_copy_in_any_spelling(own: str, cached: str) -> bool:
    """:func:`is_codex_masked_copy` for each POSIX spelling of one script codex-acp sends.

    The same spellings the reuse check reads as one call (``_is_cached_command``): the
    script itself, the script as one shell-quoted word (``_approved_script``), and the
    ``zsh -c "<script>"`` line codex ran (``_posix_wrapped_script``). The approval and
    the frame can each carry any of them. The reuse check's PowerShell spelling is never
    a masked copy: the script runs in PowerShell, whose grammar is not read here.

    Equal commands, a frame with no mask and a command over the scan ceiling return
    False before either is split: ``shlex.split`` takes time quadratic in the length
    of one word, and this runs on the event loop for each codex command approval.
    """
    if own == cached or CODEX_SECRET_MASK not in cached:
        return False
    if max(len(own), len(cached)) > MAX_SCANNABLE_COMMAND_CHARS:
        return False
    # Imported at the call: the permission builder imports this module at its call.
    from kiro_crew.acp._dispatch_parts.permission_requests import (
        _approved_script,
        _posix_wrapped_script,
        _shell_words,
    )

    script = _approved_script(own)
    if script is not None and len(_shell_words(own) or ()) > 1:
        return False
    # The script a quoted word states is already the script, so it is not unquoted again.
    stated = [(own, True)] + ([(script, False)] if script is not None and script != own else [])
    # Only the script word of a wrapped frame is compared, so a frame with a mask in its
    # shell word or flag has text that no rule examined, and it is not that spelling.
    shown = [cached] + [
        s
        for s in (_posix_wrapped_script(cached),)
        if s is not None and s.count(CODEX_SECRET_MASK) == cached.count(CODEX_SECRET_MASK)
    ]
    return any(_is_masked_copy(a, b, spelled=spelled) for a, spelled in stated for b in shown)


def only_the_mask_differs(own: object, cached: object) -> bool:
    """Whether a request's own arguments are the cached ones but for Codex's mask.

    Both are dicts whose ``command`` strings are a masked copy in a spelling codex-acp
    sends (:func:`is_masked_copy_in_any_spelling`), and whose other keys and values are
    equal. A key only one side states, such as an ``additionalPermissions`` ask, is a
    difference the mask does not explain.
    """
    if not (isinstance(own, dict) and isinstance(cached, dict)):
        return False
    command, shown = own.get("command"), cached.get("command")
    if not (isinstance(command, str) and isinstance(shown, str)):
        return False
    if not is_masked_copy_in_any_spelling(command, shown):
        return False
    rest_own = {k: v for k, v in own.items() if k != "command"}
    rest_cached = {k: v for k, v in cached.items() if k != "command"}
    return rest_own == rest_cached


_PLAIN_OPTION_LABEL = {
    "allow_once": "Allow once",
    "allow_always": "Allow always",
    "reject_once": "Reject once",
    "reject_always": "Reject always",
}


def _mask_hidden_values(text: str, hidden_values: tuple[str, ...]) -> str:
    """Replace each complete value hidden by the Codex mask in *text*."""
    for value in sorted(set(hidden_values), key=len, reverse=True):
        text = text.replace(value, CODEX_SECRET_MASK)
    return text


def _codex_masked_rendering(
    stated_args: dict[str, Any], shown_args: object
) -> tuple[str, str, tuple[str, ...]] | None:
    """Render a masked Codex request from its own arguments.

    Returns the card body, the fallback title and the values to mask in display text.
    The body keeps the request's command spelling. Codex's matching spelling
    identifies the hidden values. A value repeated outside those hidden runs,
    added by a wrapper, or present in another stated argument refuses the request.
    Crew's normal redactor removes its own credential and URL shapes after the
    verified hidden runs are masked. An AWS access key id stays shown, as the Crew
    redactor leaves it.
    """
    # Imported at the call: the permission builder imports this module at its call.
    from kiro_crew.acp._dispatch_parts.permission_requests import (
        _posix_wrapped_script,
        _stated_command_spellings,
    )
    from kiro_crew.acp._dispatch_parts.surfaced_text import redact_text

    command = stated_args.get("command")
    shown_command = shown_args.get("command") if isinstance(shown_args, dict) else None
    if not isinstance(command, str) or not isinstance(shown_command, str):
        return None
    stated_spellings = _stated_command_spellings(command)
    shown_spellings = tuple(
        dict.fromkeys(
            spelling
            for spelling in (shown_command, _posix_wrapped_script(shown_command))
            if spelling
            and spelling.count(CODEX_SECRET_MASK) == shown_command.count(CODEX_SECRET_MASK)
        )
    )
    matched: tuple[str, list[int]] | None = None
    for spelling in stated_spellings:
        masked, _spans, hidden = _mask_passes(spelling)
        if masked in shown_spellings:
            matched = spelling, hidden
            break
    if matched is None:
        return None
    spelling, hidden = matched
    hidden_runs = [(start, end, spelling[start:end]) for start, end in _runs(hidden)]
    hidden_tuple = tuple(dict.fromkeys(value for _start, _end, value in hidden_runs))
    if not hidden_tuple or any("\0" in value for value in hidden_tuple):
        return None

    visible_spelling = list(spelling)
    for run_start, run_end, _value in hidden_runs:
        visible_spelling[run_start:run_end] = "\0" * (run_end - run_start)
    visible_text = "".join(visible_spelling)
    if any(value in visible_text for value in hidden_tuple):
        return None

    # One string of the runs, split by a character no hidden value holds, so each value
    # is counted in one C-level search.
    joined_runs = "\0".join(value for _start, _end, value in hidden_runs)
    if any(command.count(value) != joined_runs.count(value) for value in hidden_tuple):
        return None

    rest = {key: value for key, value in stated_args.items() if key != "command"}
    try:
        rest_text = json.dumps(rest)
    except (RecursionError, TypeError, ValueError):
        return None
    if any(value in rest_text for value in hidden_tuple):
        return None

    shown_values = tuple(v for v in hidden_tuple if _AWS_ACCESS_KEY_ID.fullmatch(v) is None)
    masked_command = _mask_hidden_values(command, shown_values)
    try:
        body = json.dumps({**stated_args, "command": masked_command}, indent=2)
    except (RecursionError, TypeError, ValueError):
        return None
    body = _mask_hidden_values(redact_text(body), shown_values)
    fallback_title = _mask_hidden_values(redact_text(masked_command), shown_values)
    if any(value in body or value in fallback_title for value in shown_values):
        return None
    return body, fallback_title, shown_values


def _mask_codex_option_labels(
    options: list[dict[str, str]],
    engine_options: list[dict[str, str | None]],
    hidden_values: tuple[str, ...],
) -> None:
    """Replace a label that repeats hidden command data with its fixed kind label.

    When the request offered no option the builder can read, *options* holds the
    builder's own fixed labels and *engine_options* is empty, so nothing is replaced.
    """
    # Imported at the call: the permission builder imports this module at its call.
    from kiro_crew.acp._dispatch_parts.permission_requests import _LEGACY_OPTION_KIND

    if len(options) != len(engine_options):
        return
    for option, offered in zip(options, engine_options, strict=True):
        if not any(value in option["label"] for value in hidden_values):
            continue
        kind = offered.get("kind") or offered.get("read_as")
        if not kind:
            kind = _LEGACY_OPTION_KIND.get(option["id"].lower(), "")
        label = _PLAIN_OPTION_LABEL.get(kind, "Option")
        option["label"] = label
        offered["label"] = label
