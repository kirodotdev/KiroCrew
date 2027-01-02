"""Recursive-force ``rm`` seatbelt behind the two ``local-destructive-rm-rf-*`` rows.

Refuses the common respellings of ``rm -rf /`` and ``rm -rf ~`` the rows miss, nested
shells included. A seatbelt, not a parser: other shapes stay with the rows and the sandbox.
"""

from __future__ import annotations

import bisect
import re

from .. import platform_compat
from ..trust_patterns import ENV_ASSIGNMENT_RE
from . import shell_commands as _commands
from . import shell_normalizer as _shell
from .denied_rules import BUILTIN_DENIED_RULES
from .shell_normalizer_escapes import _ANSI_C_QUOTE_RE

_RM_FLOOR_RULE_IDS = {
    "root": "local-destructive-rm-rf-root",
    "home": "local-destructive-rm-rf-home",
}
_RM_FLOOR_BY_KIND: dict[str, tuple[str, str]] = {
    kind: (rule.id, rule.pattern)
    for kind, rule_id in _RM_FLOOR_RULE_IDS.items()
    for rule in BUILTIN_DENIED_RULES
    if rule.id == rule_id
}
#: The always-on floor's own ids: recursive force deletion of the root or the home
#: directory itself is refused with no row turned on and no opt-out. They are not
#: catalog ids, so turning the two rows off cannot reach them.
RM_UNGATED_FLOOR_IDS: dict[str, str] = {
    "root": "local-destructive-rm-wipe-root",
    "home": "local-destructive-rm-wipe-home",
}
_RM_UNGATED_FLOOR_NOTE = (
    "Matched on the rm flags and target: recursive and force against the filesystem root "
    "or the home directory itself. This floor has no catalog row and no opt-out."
)
_RM_FLOOR_UNREAD_NOTE = "Refused because the rm check could not read this command. Simplify it."
_CAN_FIRE_RE = re.compile(r"(?i)r[^\w\s]*m")  # a literal rm, quote splices allowed
_RM_WORD_RE = re.compile(r"(?<![\w.-])r[^\w\s/]*m(?![\w.-])")  # rm as its own word
_EXPANDED_HOME = "\2"  # a ``$HOME`` its carrier expands: home whatever quotes the payload adds

#: A redirection is one word, not the program: an optional ``{fd}`` or fd number,
#: a redirection operator (``>``, ``>>``, ``<``, ``<>``, ``&>``, ``2>&`` …) and any
#: glued target. bash applies a leading redirection before running the command, so
#: one must be stepped over (with its target) exactly as a ``VAR=val`` assignment is.
#: :func:`shell_normalizer._push_token_redirection` is the shared recognizer that
#: reports ``(is_redirection, consumes_next_word)``; it reads a WHOLE token, so
#: :func:`_segments` keeps a redirection and its fd prefix in one word (below).
_HOME_WORDS = frozenset({"~", "$HOME", "${HOME}", _EXPANDED_HOME})
#: Windows only. PowerShell's own names for the profile folder, upper-cased as
#: :func:`_ps_target_kind` reads a ``$`` word, each also braced (``${env:HOME}``).
_PS_HOME_WORDS = frozenset(
    {"$ENV:USERPROFILE", "${ENV:USERPROFILE}", "$ENV:HOME", "${ENV:HOME}"}
    | {
        d + p
        for d in ("$ENV:HOMEDRIVE", "${ENV:HOMEDRIVE}")
        for p in ("$ENV:HOMEPATH", "${ENV:HOMEPATH}")
    }
)
#: Windows only. cmd's names for the profile folder, upper-cased.
_CMD_HOME_WORDS = frozenset({"%USERPROFILE%", "%HOMEDRIVE%%HOMEPATH%"})
_LITERAL_SHELLS = _shell._NESTED_SHELL_PROGRAMS - {"busybox"}  # busybox's next word is the applet
_PRINTERS = frozenset({"echo", "printf"})  # a pipe stage whose own words are what it prints
_SUBST = _commands.SUBST  # a substitution: may expand to nothing, unlike a literal ``\0``
#: an unquoted parameter (``$x``, ``${…}``, ``$1``): an unset one expands to nothing
_PARAM_RE = re.compile(r"\$(?:\{[^}]*\}|[A-Za-z_]\w*|[0-9@*#?$!-])")


def _pull_trailing_fd_prefix(seg: "list[str]") -> str:
    """Remove and return a standalone fd prefix at the end of *seg*, else ``""``.

    Keeps ``2>``/``{fd}>`` as one redirection word rather than splitting the fd
    number off as its own word (which would be read as the program). It counts only
    as a whole word (the ``2`` in ``/tmp/2>x`` is part of the path), so only the last
    word is read and a segment of many redirections stays linear.
    """
    end, head = len(seg), ""
    while end:
        text = seg[end - 1]
        cut = len(text)
        while cut and not (text[cut - 1].isspace() or text[cut - 1] == "\x00"):
            cut -= 1
        if cut:
            head = text[cut:]
            break
        end -= 1
    word = head + "".join(seg[end:])
    name = word[1:-1] if word[:1] == "{" and word[-1:] == "}" else ""  # ``{fd}``
    if not word.isdecimal() and not (
        name[:1].isascii()
        and (name[:1].isalpha() or name[:1] == "_")
        and all(c.isalnum() or c == "_" for c in name)
    ):
        return ""
    del seg[end:]
    if head:
        seg[end - 1] = text[:cut]
    return word


def _can_fire(command: str) -> bool:
    # on Windows also with cmd's and PowerShell's escapes applied: ``r^d`` runs ``rd``
    for text in dict.fromkeys((command, _windows_escapes_applied(command))):
        if platform_compat.IS_WINDOWS and _WINDOWS_CAN_FIRE_RE.search(text):
            return True
        if _CAN_FIRE_RE.search(text):
            return True
        # A shell folds ``\`` + newline first, so ``r\`` + newline + ``m -rf ~`` runs rm.
        if "\\\n" in text and _CAN_FIRE_RE.search(_shell._fold_line_continuations(text)):
            return True
    # a substitution in the program word, or one that prints nothing, splits no word
    # (``r$(true)m -rf ~``), and an unset parameter expands to nothing (``r${x}m``)
    if "$" in command or "`" in command:
        try:
            read_out = _commands.substitutions_read_out(command)
        except Exception:  # incl. RecursionError: the floor's own read fails closed
            return True
        # a nested script's own spans too (``sh -c 'r"$(true)"m -rf ~'``), read quote-blind
        views = (
            read_out,
            _PARAM_RE.sub("", read_out),
            _commands._bare_word(command, quote_blind=True),
        )
        return any(_CAN_FIRE_RE.search(t) for t in views)
    return False


def _windows_escapes_applied(command: str) -> str:
    """*command* with cmd's ``^`` and PowerShell's backtick escapes applied, on Windows
    only: each mark is dropped and the character after it kept (``r^d`` runs ``rd``), and
    a ``^`` before a newline joins the two lines (one at the end is dropped). A backtick
    before a newline stays for the continuation reading (:data:`_PS_CONTINUATION_RE`),
    and a backtick before a backtick, ``$`` or a double quotation mark is read as a plain ``_``:
    PowerShell reads that pair as the literal mark (``"`$HOME"`` names a folder called
    ``$HOME``). Elsewhere *command* itself."""
    if not platform_compat.IS_WINDOWS:
        return command
    return _WINDOWS_ESCAPE_RE.sub(lambda m: "_" if m[1] else m[2] or "", command)


#: The scratch roots whose direct entries an ``rm`` may remove without the rm rows asking.
_SCRATCH_ROOTS = frozenset({"/tmp", "/var/tmp", "~/.cache"})
#: Characters that make a word more than its literal text (expansion, glob, brace, tilde).
_NOT_LITERAL = frozenset("$`*?[]{}~\\'\"()")
#: What may sit right before or after a plain command: nothing, a blank or a separator.
#: A backtick or paren there means bash glues other text onto the first or last word.
_COMMAND_EDGE = frozenset(" \t\n;&|")
#: Separators that end a plain command (the shared reader's ``ShellCommand.separator``).
_PLAIN_SEPARATORS = frozenset({"", ";", "&", "&&", "|", "||", "\n"})
#: kiro-cli's display prefix on a shell call's title (``Running: rm -rf /tmp/x``).
_TITLE_PREFIX = "Running:"
_RM_WORDS = frozenset({"rm", "rm.exe", "rm.cmd", "rm.bat"})  # Windows spellings of rm
#: Windows only. PowerShell's Remove-Item and its built-in aliases, read for ``-Recurse``.
#: Its ``rm`` alias is read only with both ``-Recurse`` and ``-Force`` (see below).
_PS_REMOVE_WORDS = frozenset({"remove-item", "ri", "del", "erase", "rd", "rmdir"})
#: Windows only. Remove-Item's parameters and the common ones, by how their word binds: a
#: ``path`` value is a delete target, a ``value`` one (``-Exclude ~``) is not, a switch
#: takes none. All are listed so a prefix binds only where PowerShell's would.
_PS_PARAMS = {
    **dict.fromkeys(("path", "literalpath"), "path"),
    **dict.fromkeys(
        "filter include exclude credential stream erroraction warningaction informationaction"
        " progressaction errorvariable warningvariable informationvariable outvariable"
        " outbuffer pipelinevariable".split(),
        "value",
    ),
    **dict.fromkeys("recurse whatif force confirm verbose debug".split(), "switch"),
}
_PS_ALIASES = dict(
    pair.split("=")
    for pair in "pspath=literalpath lp=literalpath wi=whatif cf=confirm vb=verbose db=debug"
    " ea=erroraction wa=warningaction infa=informationaction proga=progressaction"
    " ev=errorvariable wv=warningvariable iv=informationvariable ov=outvariable"
    " ob=outbuffer pv=pipelinevariable".split()
)
#: Windows only. cmd deletes whose ``/s`` recurses: rd/rmdir the tree, del/erase its files.
_CMD_REMOVE_WORDS = frozenset({"rd", "rmdir", "del", "erase"})
_WINDOWS_CAN_FIRE_RE = re.compile(r"(?i)remove-item|\b(?:ri|rd|del|erase)\b")
#: A cmd switch word: ``/s``, ``/Q``, ``/s/q``, ``/a:h``. A bare ``/`` is an operand.
_CMD_SWITCH_RE = re.compile(r"(?:/[A-Za-z?][-:A-Za-z]*)+")
#: Windows only. A drive root: ``C:/``, ``C:\``, ``C:\*``, any letter. A bare ``C:`` or
#: ``C:*`` is drive-relative (the current folder on drive C), so the colon needs a
#: separator; an unquoted ``C:\*`` reaches it as ``C:/*`` through the Windows view.
_DRIVE_ROOT_RE = re.compile(r"[A-Za-z]:[\\/]+\*?")
#: Windows only. The ``\`` right after a drive letter or a leading home word (``~\*``,
#: ``$HOME\``), read as ``/`` for the Windows view. A ``\`` before a newline is a bash
#: line continuation (``~\`` + newline + ``/.cache`` is ``~/.cache``) and stays.
#: shortcut: a PowerShell line ending in ``~\`` with more lines after it is not read as
#: home, because bash would fold it; reading it needs to know which shell runs the text.
_ROOT_BACKSLASH_RE = re.compile(r"(?<![\w\\])([A-Za-z]:|~|(?i:\$HOME|\$\{HOME\}))\\(?!\n)")
#: Windows only. The same, also after a profile variable (``$env:USERPROFILE\``,
#: ``%USERPROFILE%\``), for one more view: the first view keeps its reading of that ``\``.
_PROFILE_BACKSLASH_RE = re.compile(
    r"(?<![\w\\])([A-Za-z]:|~|(?i:\$HOME|\$\{HOME\}|"
    + "|".join(map(re.escape, sorted(_PS_HOME_WORDS | _CMD_HOME_WORDS)))
    + r"))\\(?!\n)"
)
#: Windows only. PowerShell's line continuation: a backtick right before a newline (LF or
#: CRLF), which joins the two lines into one command.
_PS_CONTINUATION_RE = re.compile(r"`\r?\n")
#: Windows only. An escape the floor applies (:func:`_windows_escapes_applied`): a ``^``
#: before a newline or at the end, or a ``^`` or backtick before any other character
#: (group 2); a backtick before a backtick, ``$`` or a double quotation mark is a literal (group 1).
_WINDOWS_ESCAPE_RE = re.compile(r"(`[`$\"])|\^(?:\r?\n|\Z)|[\^`]([^\r\n])")
#: Windows only. Where a PowerShell comment (``#`` or ``<#``) may start: right after one of
#: these. Glued to the word before it, ``<#`` is part of that word (``-Recurse<##>-Force``);
#: one more reading also starts one right after a ``,`` or a parameter's ``:``.
_PS_TOKEN_ENDS = ("", " ", "\t", "\r", "\n", ";", "|", "&", "(", ")", "{", "}")
#: Windows only. PowerShell's other quotation marks, each as the ASCII quote of its family.
_PS_QUOTE_FAMILY = str.maketrans("\u2018\u2019\u201a\u201b\u201c\u201d\u201e", "''''\"\"\"")
#: Windows only. The PowerShell keywords that run the command after them.
_PS_LEADS = frozenset({"return ", "throw ", "exit "})
#: Windows only. The text of a PowerShell string as part of one bare word. Its ``\`` is a
#: separator there, and bash would read one outside quotes as an escape.
_PS_BARE = str.maketrans(
    {
        **dict.fromkeys([*" \t\r\n;|&(){}<>#,`'\"", *map(chr, _PS_QUOTE_FAMILY)], "_"),
        "\\": "/",
    }
)
#: Windows only. What ends a PowerShell parameter word before its ``:`` (a quote makes the
#: word an argument), so a ``:`` after one of these is not a parameter's.
_PS_PARAMETER_STOPS = frozenset(" \t\r\n;|&(){},.[:'\"").union(map(chr, _PS_QUOTE_FAMILY))
#: A word GNU rm reads as short options only: every letter one of its own (``-rf``,
#: ``-Rfv``). Any other letter makes it refuse the whole command (``-filter``, ``-fo``).
_GNU_RM_SHORT_RE = re.compile(r"-[dfiIrRv]+")
#: The glued values that turn a PowerShell switch on: ``-WhatIf:$true``, ``-WhatIf:1``.
_PS_TRUE_VALUES = frozenset({"$true", "1"})


def _ps_here_string_at(plain: str, i: int) -> bool:
    """*plain*[i] opens a PowerShell here-string: ``@'`` or ``@"``, then blanks to the line end."""
    if not plain.startswith(("@'", '@"'), i):
        return False
    j = i + 2
    while plain[j : j + 1] in (" ", "\t"):
        j += 1
    return plain[j : j + 1] in ("\r", "\n")


def _ps_parameter_colon(out: "list[str]") -> bool:
    """*out*, the text read so far, ends in the ``:`` that closes a PowerShell parameter
    word (``-Path:``): a ``-`` at a token start, then a letter, ``_`` or ``?``. PowerShell
    starts a new token right after that ``:``."""
    k = len(out) - 1
    while k and len(out[k - 1]) == 1 and out[k - 1] not in _PS_PARAMETER_STOPS:
        k -= 1
    word, before = "".join(out[k:-1]), out[k - 1][-1:] if k else ""
    return (
        word[:1] == "-"
        and (word[1:2].isalpha() or word[1:2] in ("_", "?"))
        and before in _PS_TOKEN_ENDS
    )


def _ps_token_start(out: "list[str]", before: str, glued: bool) -> bool:
    """PowerShell starts a token after *out*, the text read so far, which ends in *before*:
    after one of ``_PS_TOKEN_ENDS`` or, with *glued*, after a ``,`` or a parameter's ``:``."""
    return before in _PS_TOKEN_ENDS or (
        glued and (out[-1] == "," or (out[-1] == ":" and _ps_parameter_colon(out)))
    )


class _PsStatement:
    """The PowerShell statement :func:`_ps_without_block_comments` is in, with *starts*."""

    def __init__(self, in_hash: bool = False, key: bool = False) -> None:
        self.in_hash, self.key = in_hash, key  # in a hash table; a key may come next
        self.head = ""  # its first word, cut at 7 characters, with a blank once it has ended
        self.block = -1  # where in the output its first ``{ }`` or ``( )`` starts
        self.words: list[str] = []  # its text from there on, each of those as ``_``
        self.leads = True  # one of ``_PS_LEADS`` is a keyword: not in a plain ``( )``

    def end(self, out: "list[str]", key: bool = False) -> "_PsStatement":
        """The statement after it. What a block or group cut off is put before it too, so the
        command around it is read with all its words (``… {x} ~ -WhatIf``)."""
        if self.block >= 0:
            out[self.block] = "".join(self.words) + " ;" + out[self.block]
        return _PsStatement(self.in_hash, key and self.in_hash)


def _ps_without_block_comments(text: str, glued: bool = False, starts: bool = False) -> str:
    """*text* with each PowerShell block comment ``<# … #>`` blanked (*glued*: any comment cut).

    Only a comment PowerShell reads counts: none inside ``'…'`` (literal, ``''`` is a
    quote), ``"…"`` (a backtick escapes, a ``$( )`` body is code again), a here-string,
    ``${…}`` or a ``#`` line comment, nor one glued to the word before it; the typographic
    quotes count as quotes. Block comments do not nest, so the first ``#>`` ends one, and
    an unterminated ``<#`` hides the rest of the text. With *glued*, the token starts right
    after a ``,`` and a parameter's ``:`` (``-Path:<# #>~``) count too, for a ``<#`` and a
    ``#`` line comment alike, and nothing replaces a comment of either kind (a line comment's
    newline stays), so it reads as the text without its comments: ``-WhatIf:<##>$true``
    as ``-WhatIf:$true``, as PowerShell binds it.

    With *starts* (and *glued*) the text is also cut where PowerShell starts a command and
    bash does not: after an assignment's ``=``, a hash key's ``=`` or one of ``_PS_LEADS``,
    and in a ``{ }`` block. A ``#`` or ``<# #>`` glued to the text before it becomes ``_``:
    whether it is a comment or part of a word, PowerShell reads the line on past it, where
    bash's reader stops.
    """
    out: list[str] = []
    frames = [("code", 0)]  # code with its open ``(`` count, or an open ``'`` / ``"`` string
    plain = text.translate(_PS_QUOTE_FAMILY)  # read for quotes only; the output keeps text's
    i, n = 0, len(text)
    now, around, close = _PsStatement(), [], 0  # *starts*: also those around it, the next ``#>``
    while i < n:
        ch, quote, (kind, depth) = text[i], plain[i], frames[-1]
        before = out[-1][-1:] if out else ""  # a removed comment's blank ends a token too
        step = 1
        if ch == "`" and kind != "'":
            step = 2  # a backtick escapes the next character
        elif kind != "code":
            if quote == kind and plain[i + 1 : i + 2] == kind:
                step = 2  # a doubled quote is the quote character itself
            elif quote == kind:
                frames.pop()
            elif kind == '"' and text.startswith("$(", i):
                frames.append(("code", 0))
                step = 2
        elif text.startswith("<#", i) and _ps_token_start(out, before, glued):
            end = text.find("#>", i + 2)
            out.append("" if glued else " ")
            i = n if end < 0 else end + 2
            continue
        elif _ps_here_string_at(plain, i) or (ch == "#" and _ps_token_start(out, before, glued)):
            mark = "\n" if ch == "#" else "\n" + plain[i + 1] + "@"
            end = plain.find(mark, i + 1)
            step = (n if end < 0 else end + len(mark)) - i
            if glued and ch == "#":  # *glued*: a line comment goes too; its newline stays
                i += step - (end >= 0)
                continue
        elif quote in "'\"":
            frames.append((quote, 0))
        elif text.startswith("${", i):
            step = (text.find("}", i) + 1 or n) - i
        elif ch == "(":
            frames[-1] = (kind, depth + 1)
        elif ch == ")" and depth:
            frames[-1] = (kind, depth - 1)
        elif ch == ")" and len(frames) > 1:
            frames.pop()  # the end of a ``$( )`` body inside double quotes
        piece = text[i : i + step]
        if starts:
            inside = now
            if kind != "'" and (fold := _PS_CONTINUATION_RE.match(text, i)):
                ch, piece, step = " ", " ", fold.end() - i
            elif ch == "@":  # in a here-string as well, where bash would open a backtick span
                piece = _PS_CONTINUATION_RE.sub(" ", piece)
            elif kind == '"' and ch == "`":  # the same for an escape in a string
                piece = _windows_escapes_applied(piece).translate(_PS_BARE)
            if kind != "code" and piece == "$(":
                around.append(now)
                now = _PsStatement()
            elif kind != "code" or len(piece) > 1:
                now.head = now.head or piece[:1]
            elif ch == "#" or text.startswith("<#", i):
                if ch == "<" and close < i + 2:  # looked up once per ``#>``
                    close = text.find("#>", i + 2) % (n + 1)  # ``n`` when there is none
                if ch == "#" or close < n:
                    piece, step = "_", close + 2 - i if ch == "<" else 1
            elif ch in "({":
                if now.block < 0:
                    now.block = len(out)
                around.append(now)
                now = _PsStatement(*[ch == "{" and before == "@"] * 2)
                now.leads = ch == "{" or before in ("$", "@")
                piece = ch if ch == "(" else "{;"
            elif ch in ")}":
                now.end(out)
                now = around.pop() if around else _PsStatement()
                now.words.append("_")
                piece = ch if ch == ")" else ";}"
            elif ch == "=" and (now.key or now.head[:1] in ("$", "[")):
                now, piece = now.end(out), "=;"
            elif ch in " \t" and now.leads and (now.head + " ").lower() in _PS_LEADS:
                now, piece = now.end(out), ch + ";"
            elif ch in ";|\n" or (ch == "&" and now.head and before != ">"):  # else a call
                now = now.end(out, key=ch in ";\n")
            elif now.head[-1:] != " " and (now.head or ch not in " \t\r"):
                now.head = (now.head + (" " if ch in " \t\r" else ch))[:7]
            if now is inside and now.block >= 0:
                copied = _windows_escapes_applied(piece) if ch == "`" else piece
                if kind != "code" or quote in "'\"" or ch in "`@":
                    copied = copied.translate(_PS_BARE)
                if quote in "'\"" and "code" in (kind, frames[-1][0]):
                    # a string's own quotes go: bash's around the copy stay paired
                    copied = "_" if kind != "code" and now.words[-1:] == [""] else ""
                now.words.append(copied.replace("$", "\0") if kind == "'" else copied)
        out.append(piece)
        i += step
    for statement in (*around, now):
        statement.end(out)
    return "".join(out)


def _is_scratch_entry(word: str) -> bool:
    """*word* is ``<root>/<name>``: ONE component directly under a scratch root. With no
    folder below the root, no symlink an earlier command plants there can redirect the
    delete, and no trailing ``/`` follows a link at ``<name>`` itself."""
    root, _, name = word.rpartition("/")
    return root in _SCRATCH_ROOTS and name not in ("", ".", "..")


def scratch_rm_view(command: str) -> "str | None":
    """*command* with the words of each plain ``rm`` whose every operand is a scratch
    entry blanked, or ``None`` when there is none. Only the two ``local-destructive-rm-rf-*``
    rows read this view: their patterns match any ``rm -rf /…`` or ``rm -rf ~…``, and
    ``rm -rf /tmp/build`` is not the root. The ``rm`` must be the program word itself,
    unquoted, with literal words only (a leading ``~/`` aside), no ``--``, and nothing
    glued on either edge; its redirections stay in the text, and anything else stays
    for the rows to judge."""
    if "rm" not in command:
        return None
    try:
        commands = _commands.read_commands(command, heredocs=True)
    except Exception:  # noqa: BLE001 - an unreadable command keeps the row's reading
        return None
    spans: "list[tuple[int, int]]" = []
    prev_separator = ""
    for cmd in commands:
        # A command cut at a backtick or paren, or one that starts right after such a
        # cut, shares its words with a substitution bash splices in: not plain.
        cut = {prev_separator, cmd.separator} - _PLAIN_SEPARATORS
        prev_separator = cmd.separator
        argv = list(cmd.argv)
        if argv and argv[0].start == 0 and argv[0].raw == _TITLE_PREFIX:
            argv = argv[1:]
        if not argv or argv[0].raw not in _RM_WORDS or cmd.heredocs or cut:
            continue
        before, after = argv[0].start - 1, argv[-1].end
        if before >= 0 and command[before] not in _COMMAND_EDGE:
            continue
        if after < len(command) and command[after] not in _COMMAND_EDGE:
            continue
        words = [w.raw for w in argv[1:]]
        operands = [w for w in words if not w.startswith("-")]
        literal = not any(set(w.removeprefix("~/")) & _NOT_LITERAL for w in words)
        if not operands or "--" in words or not literal:
            continue
        if all(_is_scratch_entry(w) for w in operands):
            spans.extend((w.start, w.end) for w in argv)
    if not spans:
        return None
    out = list(command)
    for start, end in spans:
        out[start:end] = " " * (end - start)
    return "".join(out)


def _names_rm_word(command: str) -> bool:
    """``rm`` as its own word in *command*, once ``${X:-…}`` defaults are resolved, or
    once unquoted parameters are dropped (an unset ``$1`` glued to ``rm`` runs ``rm``)."""
    # the shell folds ``r\`` + newline + ``m`` into ``rm`` first; folded once, since a
    # quoted backslash-newline survives the fold
    folded = _shell._fold_line_continuations(command) if "\\\n" in command else command
    texts = dict.fromkeys((command, folded))
    views = [view for text in texts for view in (text, _shell._resolve_param_defaults(text))]
    return any(_RM_WORD_RE.search(v) for t in texts for v in (*views, _PARAM_RE.sub("", t)))


def _is_drive_root(word: str) -> bool:
    """*word* is a drive root on Windows (:data:`_DRIVE_ROOT_RE`)."""
    return platform_compat.IS_WINDOWS and _DRIVE_ROOT_RE.fullmatch(word) is not None


def _target_kind(
    word: str, git_bash: bool = True, home_words: "frozenset[str]" = _HOME_WORDS
) -> "str | None":
    """``root`` / ``home`` when *word* is that dir itself, with an optional ``/`` or ``/*``.
    On Windows a drive root counts as ``root``, and with *git_bash* so does ``/c``, which
    only a Git Bash ``rm`` spells that way (PowerShell and cmd read it as a folder).
    *home_words* are the spellings of home the reading shell expands."""
    if _is_drive_root(word):
        return "root"
    base = word[:-2] if word.endswith("/*") else word
    base = base.rstrip("/") if base.strip("/") else ""
    if word.startswith("/") and base == "":
        return "root"
    drive = len(base) == 2 and base[0] == "/" and base[1].isascii() and base[1].isalpha()
    if drive and git_bash and platform_compat.IS_WINDOWS:
        return "root"
    return "home" if base in home_words else None


def _segments(command: str, track: bool = True) -> "list[str]":
    """*command* as the shared reader's commands, each rendered as one segment string.

    A live redirection starts its own word with its fd prefix and operator kept
    together, and an escaped or single-quoted ``$`` or any quoted ``~`` is a literal
    ``\\0`` so it can never read as ``$HOME`` or ``~``.
    """
    return _render_segments(command, track, quoted_tilde=False)


def _render_segments(
    command: str, track: bool, quoted_tilde: bool, also_dropped: bool = False
) -> "list[str]":
    """:func:`_segments`; with *quoted_tilde* a quoted ``~`` stays ``~``, because
    PowerShell resolves ``"~"`` in a path to home. With *also_dropped* each command
    with a live redirection is rendered once more from the same read, that
    redirection and its target left out, as bash removes it before it runs the
    program."""
    out = []
    # ``&>`` is one redirect in bash but a background ``&`` then ``>`` in dash
    for text in dict.fromkeys((command, command.replace("&>", "& >"))):
        for cmd in _commands.read_commands(text, track, heredocs=True):
            out.append(_render_command(cmd, quoted_tilde, []))
            dropped = (
                sorted((op.start, (target or op).end) for op, target in cmd._parts()[1])
                if also_dropped
                else []
            )
            if dropped:
                out.append(_render_command(cmd, quoted_tilde, dropped))
    return out


def _render_command(
    cmd: _commands.ShellCommand, quoted_tilde: bool, dropped: "list[tuple[int, int]]"
) -> str:
    """One reader command as a segment string, the steps inside the ordered, disjoint
    spans of *dropped* left out."""
    starts = [start for start, _end in dropped]
    seg: list[str] = []
    for step in cmd.steps:
        k = bisect.bisect_right(starts, step.start) - 1
        if k >= 0 and step.start < dropped[k][1]:
            continue
        if step.redirect:
            seg.append(" " + _pull_trailing_fd_prefix(seg) + step.text)
        elif step.char in "$~" and (
            len(step.text) == 2
            or (step.state == 1 if step.char == "$" else step.state and not quoted_tilde)
        ):
            seg.append("\0")
        else:
            seg.append(step.text)
    return "".join(seg)


def _program_words(words: "list[str]") -> "list[str]":
    """*words* from the program word: leading assignments, reserved words that keep
    command position, leading redirections and words that may expand to nothing are
    stepped over, so this only adds refusals."""
    while words:
        if ENV_ASSIGNMENT_RE.match(words[0]) or words[0] in _shell._KEEPS_COMMAND_POSITION:
            # ``then`` / ``do`` / ``!`` / ``time`` … leave the next word the program
            words = words[2:] if words[0] == "time" and words[1:2] == ["-p"] else words[1:]
            continue
        is_redirection, consumes_next = _shell._push_token_redirection(words[0])
        if is_redirection:
            # a leading redirection runs before the command; drop its word, and
            # its separate target word too when the operator did not glue one on
            words = words[1:]
            if consumes_next and words:
                words = words[1:]
            continue
        if _SUBST in words[0]:
            # a substitution in command position may expand to nothing
            bare = words[0].replace(_SUBST, "")
            words = [bare, *words[1:]] if bare else words[1:]
            continue
        bare = _PARAM_RE.sub("", words[0])
        if bare != words[0] and _shell._program_basename(words[0]) != "rm":
            # ``${x}rm`` runs ``rm`` when ``x`` is unset; a word already read
            # as ``rm`` keeps that reading, so this only adds refusals
            words = [bare, *words[1:]] if bare else words[1:]
            continue
        break
    return words


def _past_wrappers(words: "list[str]") -> "list[str]":
    """*words* from the program a launcher such as ``sudo``, ``env`` or ``timeout`` runs.

    Each launcher's options are read with the argv rules' table of which take a value,
    so ``sudo rm -rf /`` is read as the ``rm`` it runs. A word list that starts with
    no wrapper, or names no program after its launchers, comes back unchanged; one
    whose launcher runs nothing (``sudo -l``, ``command -v``) comes back empty.
    """
    if not words or _shell._program_basename(words[0]).lower() not in _wrappers():
        return words
    launched = _launched(words, _wrappers())
    return [] if launched is None else launched or words


def _wrappers() -> "dict[str, tuple[frozenset[str], int]]":
    from .argv_rules import _WRAPPERS  # argv_rules imports this module

    return _WRAPPERS


def _launched(
    words: "list[str]", wrappers: "dict[str, tuple[frozenset[str], int]]"
) -> "list[str] | None":
    """The argv *words* runs past its launchers: ``None`` when a launcher option runs
    no program, and empty when no program word is found.

    An option that takes a value skips it, ``--`` ends the options, and a bundle of
    short options is read letter by letter as getopt does: ``sudo -iu root rm`` gives
    ``-u`` the next word and ``nice -n5 rm`` the rest of its own. ``env -S`` /
    ``--split-string`` (bundled or glued too) runs its value split into words, so
    ``env -iS'rm -rf ~'`` is read as that ``rm``. An option in :data:`_RUNS_NOTHING`,
    alone or bundled, means no program runs, so ``sudo -u root -l …`` and
    ``env sudo -l …`` are found and ``sudo -p -l rm …`` (a prompt of ``-l``) is not.
    """
    i = 0
    while i < len(words):
        word = words[i]
        # any case, as ``RM`` (``SUDO rm``); an option word keeps its case (``-l``, not ``-L``)
        program = _shell._program_basename(word).lower()
        keyword = word in _shell._KEEPS_COMMAND_POSITION and program not in wrappers
        if not word or ENV_ASSIGNMENT_RE.match(word) or keyword:  # ``env A=1 sudo …``
            i += 1
            continue
        if program not in wrappers:
            return words[i:]
        value_opts, positionals = wrappers[program]
        value_opts = value_opts | _MORE_VALUE_OPTIONS.get(program, frozenset())
        nothing = _RUNS_NOTHING.get(program, frozenset())
        split = program == "env"
        i += 1
        # ``env -`` is ``env -i``: a bare ``-`` is an option there, an operand elsewhere
        while i < len(words) and words[i].startswith("-") and (words[i] != "-" or split):
            option = _long_option(
                words[i], value_opts | nothing | (_SPLIT_STRING if split else frozenset())
            )
            i += 1
            script = None
            if option == "--":
                break
            if option in nothing:
                return None
            if split and option.partition("=")[0] == "--split-string":
                script = option.partition("=")[2] if "=" in option else words[i : i + 1]
            elif option in value_opts:
                i += 1
            elif not option.startswith("--"):
                for at, letter in enumerate(option[1:], 1):
                    if f"-{letter}" in nothing:
                        return None
                    if split and letter == "S":
                        script = option[at + 1 :] or words[i : i + 1]
                        break
                    if f"-{letter}" in value_opts:
                        i += 1 if at == len(option) - 1 else 0  # else its value is glued on
                        break
            if script is not None:
                if isinstance(script, list):  # the value is the next word
                    i += len(script)
                    script = script[0] if script else ""
                # env reads options inside the split value too (``env -S'-i rm -rf ~'``)
                # ``\_``, ``\t`` and the like separate words inside the value, as env reads it
                script = _ENV_SPLIT_BLANK_RE.sub(" ", script)
                return _launched(["env", *_shell._shell_tokens(script), *words[i:]], wrappers)
        i += positionals
    return []


_SPLIT_STRING = frozenset({"--split-string"})
#: The escapes GNU ``env -S`` reads as a blank between words.
_ENV_SPLIT_BLANK_RE = re.compile(r"\\[_tnvfr]")
#: Value options the argv rules' table leaves out and this floor reads too:
#: GNU env's ``-a`` / ``--argv0`` names the program's argv[0] (``env -a x rm -rf ~``),
#: and BSD / macOS env's ``-P`` names the search path and ``-L`` the login class.
_MORE_VALUE_OPTIONS = {"env": frozenset({"-a", "--argv0", "-P", "-L"})}


def _long_option(option: str, names: "frozenset[str]") -> str:
    """*option* with a ``--`` name that uniquely starts one of *names* spelled out, as
    getopt_long reads an abbreviation (``env --u X`` is ``--unset X``); its ``=value``
    stays on. Any other word comes back unchanged."""
    name, eq, value = option.partition("=")
    if not name.startswith("--") or name == "--" or name in names:
        return option
    hits = [known for known in names if known.startswith(name)]
    return hits[0] + eq + value if len(hits) == 1 else option


#: A launcher's option that makes it run nothing (it lists, looks up or edits).
#: Only options that never run the command belong here: ``sudo -k <cmd>`` drops the
#: cached credentials and still runs it, so ``-k`` is read past like any other option.
_RUNS_NOTHING: dict[str, frozenset[str]] = {
    "command": frozenset({"-v", "-V"}),
    "sudo": frozenset({"-l", "--list", "-e", "--edit"}),
}


def _rm_wipe_targets(command: str, starts: bool = True) -> "set[str]":
    """The targets (``root`` / ``home``) a recursive-force ``rm`` in *command* wipes. Without
    *starts*, *command* is no PowerShell text: its ``$( )`` spans are read out, and a path that
    held one (``"$x/$(y)"``) may be left as ``/``."""
    kinds: set[str] = set()
    # read with and without ``${…}`` tracking: the untracked reading is the
    # base one, so tracking can only add refusals
    # each segment with whether the rm reading reads it too (the Windows reader reads all;
    # ``None``: only for a Windows spelling of rm, see below)
    # Bash drops a redirection anywhere in a command before it runs the program, so
    # ``sudo 2>/dev/null rm -rf /`` runs the same ``rm`` as ``sudo rm -rf /``: each
    # command with one is also rendered without the live redirections the reader
    # found, so a quoted ``'>'`` stays a word. The reading as written still stands.
    segments: "list[tuple[str, bool | None]]" = [
        (s, True)
        for track in (True, False)
        for s in _render_segments(command, track, quoted_tilde=False, also_dropped=True)
    ]
    escaped_segments: "list[tuple[str, bool | None]]" = []  # read after the others, see below
    if platform_compat.IS_WINDOWS:
        # PowerShell joins a line that ends in a backtick to the next one, so
        # ``Remove-Item -Recurse -Force `` + backtick-newline + ``~`` is one command; the
        # shared reader splits it at the newline, so the joined text is read as well.
        joined = _PS_CONTINUATION_RE.sub(" ", command)
        # PowerShell reads a block comment ``<# … #>`` as a blank and runs what follows it,
        # while the shared reader ends the line at its ``#``; that text is read as well,
        # from the command as written and as joined, and once more as the text without its
        # comments, those right after a ``,`` or a parameter's ``:`` too; each only adds targets
        uncommented = [
            _ps_without_block_comments(t, glued)
            for t in (command, joined)
            if "<#" in t
            for glued in (False, True)
        ]
        # cmd drops a ``^`` and PowerShell a backtick and keeps the next character, so each
        # text above is read once more that way, by their delete readings and, for a Windows
        # spelling of rm (``rm.exe``), the rm reading: a bare ``rm`` is Git Bash's, which
        # keeps a ``^`` and runs a backtick span as a command (``rm -rf `find ~ -name x` ``)
        texts: "dict[str, bool | None]" = dict.fromkeys((command, joined, *uncommented), True)
        # and once more cut where PowerShell starts a command (``$x=Remove-Item …``, ``%{ … }``)
        if starts:
            texts.setdefault(_ps_without_block_comments(command, glued=True, starts=True), None)
        for text in [_windows_escapes_applied(t) for t in texts]:
            texts.setdefault(text, None)
        for text, rm_reads in texts.items():
            into = segments if rm_reads else escaped_segments  # list ``+=`` extends in place
            try:
                if text is not command:
                    into += [(s, rm_reads) for s in _segments(text)]
                # PowerShell and cmd read that ``\`` as a separator: ``C:\ -Recurse``, ``~\*``;
                # the view after a profile variable is one more view, so it only adds targets
                views = (rx.sub(r"\1/", text) for rx in (_ROOT_BACKSLASH_RE, _PROFILE_BACKSLASH_RE))
                for n, view in enumerate(dict.fromkeys(views)):
                    try:
                        into += [(s, rm_reads) for s in _segments(view)] if view != text else []
                        if "~" in text:  # PowerShell resolves a quoted ``~``; rm does not
                            into += [
                                (s, False) for s in _render_segments(view, True, quoted_tilde=True)
                            ]
                    except Exception:  # incl. RecursionError
                        if n == 0:  # an error in the profile view leaves the first view's targets
                            raise
            except Exception:  # incl. RecursionError
                # A comment or escape reading only adds: text it cannot read (the depth
                # cap stops at that ``#``) leaves the other readings' targets standing.
                if text in (command, joined):
                    raise
    for i, (segment, rm_reads) in enumerate([*segments, *escaped_segments]):
        try:
            tokens = _shell._shell_tokens(segment)
        except Exception:  # incl. RecursionError
            if i < len(segments):
                raise
            continue  # an escaped text's segment only adds targets too
        # bash expands a brace group before anything else: ``r{m,} -rf {~,}`` runs ``rm r -rf ~``
        braced = _commands.brace_expanded(segment, _shell._shell_tokens) if "{" in segment else None
        for argv in filter(None, (tokens, braced)):
            kinds |= _argv_wipe_targets(argv, rm_reads, i < len(segments))
    return kinds


def _argv_wipe_targets(tokens: "list[str]", rm_reads: "bool | None", must_read: bool) -> "set[str]":
    """The targets one segment's argv *tokens* wipes, for :func:`_rm_wipe_targets`; an error
    is raised only when *must_read* (an escaped text's segment only adds targets)."""
    kinds: set[str] = set()
    try:
        # ``sudo ${x}rm -rf ~`` runs ``rm`` too: the program word is cleared past each
        # launcher, and one it exposes (``env ${x}env rm``) is walked; each pass shortens
        words = _program_words(tokens)
        while (launched := _program_words(_past_wrappers(words))) != words:
            words = launched
        name = _shell._program_basename(words[0]) if words else ""
        if platform_compat.IS_WINDOWS:
            kinds |= _windows_wipe_targets(name.lower(), words[1:])
    except Exception:  # incl. RecursionError
        if must_read:
            raise
        return kinds
    if not (rm_reads or (rm_reads is None and name.lower() in _RM_WORDS - {"rm"})):
        return kinds
    # any case: a case-insensitive file system (macOS, Windows) runs ``RM`` as ``rm``
    if name.lower() not in _RM_WORDS:
        return kinds
    recursive = force = done = False
    sure_force = False  # force from a word GNU rm itself reads as options
    operands = []
    for arg in words[1:]:
        if done or not arg.startswith("-") or arg == "-":
            operands.append(arg)
        elif arg == "--":
            done = True
        elif arg.startswith("--"):
            recursive = recursive or arg == "--recursive"
            force = force or arg == "--force"
            sure_force = sure_force or arg == "--force"
        else:
            recursive = recursive or "r" in arg or "R" in arg
            if "f" in arg:
                force = True
                sure_force = sure_force or _GNU_RM_SHORT_RE.fullmatch(arg) is not None
    if recursive and force:
        # The f of a word GNU rm cannot take as options (``-WhatIf``, ``-filter``,
        # ``-fo``) is no GNU force: GNU rm rejects the word before deleting anything,
        # or reads it as a file name after the first operand. So a drive root, which
        # only the Windows reading counts, needs a real force word (``-f``, ``-rf``,
        # ``--force``); PowerShell's own reading of the same words is
        # ``_windows_wipe_targets``. Every other target keeps the plain reading, where
        # that f is force.
        kinds |= {
            kind
            for arg in operands
            if (kind := _target_kind(arg)) and (sure_force or not _is_drive_root(arg))
        }
    return kinds


def _ps_target_kind(word: str) -> "str | None":
    """:func:`_target_kind` for PowerShell, whose variable names ignore case: ``$home``,
    ``${Home}/*`` and ``$env:UserProfile`` are home there, while the rm reading keeps
    ``$HOME`` exact."""
    upper = word.upper() if word[:1] == "$" else word
    return _target_kind(upper, git_bash=False, home_words=_HOME_WORDS | _PS_HOME_WORDS)


def _windows_wipe_targets(name: str, args: "list[str]") -> "set[str]":
    """The targets a PowerShell ``Remove-Item -Recurse`` (or an alias) or a cmd
    ``rd``/``rmdir``/``del``/``erase /s`` wipes. Both readings are tried; each only adds."""
    kinds: set[str] = set()
    # PowerShell's ``rm`` alias shares its name with GNU rm: it is read here only when
    # both ``-Recurse`` and ``-Force`` bind, so a partial ``rm -r ~`` stays allowed
    ps_rm = name == "rm"
    if name in _PS_REMOVE_WORDS or ps_rm:
        flags = {"recurse": False, "whatif": False, "force": False}
        operands: list[str] = []
        waiting = ""  # the role of a parameter whose value is the next word
        # The word before ended in a comma, so this one is the next element of an array.
        # Whether that comma was quoted is not known here, so the word is read as a path
        # whatever it looks like: ``C:/*, -WhatIf`` binds ``-WhatIf`` as a second path,
        # and ``-Exclude *.tmp, ~`` is read with ``~`` as a target (over-refused).
        after_comma = False
        done = False  # after ``--`` every word is a path, ``-WhatIf`` and ``-Exclude`` too
        for arg in args:
            if arg == "--" and not waiting and not done and not after_comma:
                done = True
                continue
            if done or waiting or after_comma or arg[:1] != "-" or arg == "-":
                if waiting in ("", "path"):
                    operands.extend(arg.split(","))  # ``C:\,D:\`` is a list of two paths
                after_comma, waiting = arg.endswith(","), ""
                continue
            param, glued, value = arg[1:].partition(":")  # ``-Path:C:\``
            param = _ps_param(param.lower())
            if not param and "," in arg:  # an array its quotes made a word: ``"-x",C:\``
                operands.extend(arg.split(","))
            # Any word that ends in a comma goes on into the next word, a dash word too
            # (``"-old",C:/, -WhatIf`` reaches here as ``-old,C:/,``).
            after_comma = arg.endswith(",")
            role = _PS_PARAMS.get(param, "switch")
            if param == "whatif":
                flags[param] = _ps_preview_on(glued, value)
            elif role == "switch" and param in flags:
                flags[param] = not glued or value.lower() not in ("$false", "0")
            elif role != "switch" and glued:
                if role == "path":
                    operands.extend(value.split(","))
            elif role != "switch":
                waiting = role
        if flags["recurse"] and not flags["whatif"] and (flags["force"] or not ps_rm):
            # An ``-Include`` / ``-Filter`` exempts nothing: a recursive delete of a root
            # or home is refused whatever filter it carries.
            kinds |= {kind for arg in operands if (kind := _ps_target_kind(arg))}
    if name in _CMD_REMOVE_WORDS:
        switches = [arg for arg in args if _CMD_SWITCH_RE.fullmatch(arg)]
        if any(re.search(r"(?i)/s(?![a-z])", arg) for arg in switches):
            # cmd never expands ``~`` or ``$HOME``: its home is ``%USERPROFILE%``, any case
            kinds |= {
                kind
                for arg in args
                if arg not in switches
                and (kind := _target_kind(arg.upper(), git_bash=False, home_words=_CMD_HOME_WORDS))
            }
    return kinds


def _ps_preview_on(glued: str, value: str) -> bool:
    """A ``-WhatIf`` word turns the preview on only when that is certain: bare, or glued to
    ``$true`` / ``1``. An empty or expression value (``-WhatIf:($false)``, which the reader
    cuts at the paren) may be false, so it exempts nothing."""
    return not glued or value.lower() in _PS_TRUE_VALUES


def _ps_param(word: str) -> str:
    """The Remove-Item parameter *word* (lower case) binds to: its name, an alias, or the
    one name it is a prefix of; ``""`` when it binds none or is ambiguous (``-f``)."""
    word = _PS_ALIASES.get(word, word)
    if word in _PS_PARAMS:
        return word
    names = [name for name in _PS_PARAMS if name.startswith(word)] if word else []
    return names[0] if len(names) == 1 else ""


def _after_shell_verb(tokens: "list[str]", programs: "list[str]", index: int) -> bool:
    """True when *tokens[index]* is the argument of ``eval`` / ``source`` / ``.``."""
    before = index - 1
    while before >= 0 and tokens[before] == "--":
        before -= 1
    if before < 0 or programs[before] != tokens[before]:
        return False  # a redirect target named ``eval`` is a file, not the verb
    verbs = _shell._NESTED_SHELL_VERBS
    return tokens[before] in verbs or _shell._program_basename(tokens[before]) in verbs


def _without_bodies(text: str) -> str:
    """*text* with each heredoc body and the tag line that closed it cut out."""
    commands = _commands.read_commands(text, heredocs=True) if "<<" in text else []
    spans: list[list[int]] = []  # a body nested in another body's substitution merges
    for start, end in sorted((d.start, d.tail) for c in commands for d in c.heredocs):
        if spans and start <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end])
    for start, end in reversed(spans):
        text = text[:start] + text[end:]
    return text


def _heredoc_payloads(command: str) -> "list[str]":
    """Each heredoc body a shell reads as its script (``bash <<EOF``, ``cat <<EOF | sh``),
    and each command read from a substitution in an unquoted body, which bash runs."""
    commands = _commands.read_commands(command, heredocs=True)
    docs = [d for c in commands for d in c.heredocs if not d.quoted]
    firsts = sorted((c.steps[0].start, j) for j, c in enumerate(commands) if c.steps)
    bodies = sorted(d.start for c in commands for d in c.heredocs)
    out: list[str] = []
    for i, cmd in enumerate(commands):
        if cmd.steps and any(d.start <= cmd.steps[0].start < d.end for d in docs):
            out.append(command[cmd.steps[0].start : cmd.steps[-1].end])
        if cmd.heredocs and (
            _runs_shell(cmd)
            or cmd.separator == "|"
            and _forwards_stdin(cmd)
            and any(_reads_pipe(r) for r in _pipe_recipients(commands, i, firsts, bodies))
        ):
            out.extend(_stdin_body(cmd))
    return out


def _pipe_recipients(
    commands: "list[_commands.ShellCommand]",
    i: int,
    firsts: "list[tuple[int, int]]",
    bodies: "list[int]",
) -> "list[_commands.ShellCommand]":
    """The commands ``commands[i]``'s pipe may feed: the next one read (a substitution in
    the recipient's words, ``| grep "$(sh)"``, is read first and reads the pipe too) and
    the one starting first after it on its own line, as a quoted substitution's commands
    are read before the command holding them (``| sh -s "$(true)"``)."""
    out = commands[i + 1 : i + 2]
    end = commands[i].steps[-1].end  # it holds a heredoc: its ``<<`` is a step, its body later
    k = bisect.bisect_right(firsts, (end, len(commands)))
    b = bisect.bisect_right(bodies, end)
    if k < len(firsts) and firsts[k][0] < bodies[b]:
        out.append(commands[firsts[k][1]])
    return out


def _reads_pipe(cmd: "_commands.ShellCommand") -> bool:
    """*cmd* is a shell reading its script from a pipe: no stdin of its own replaces it."""
    return _runs_shell(cmd) and not _stdin_redirect(cmd)[0]


def _program(cmd: "_commands.ShellCommand") -> str:
    """The program *cmd* runs, wrappers and ``VAR=x`` stepped over (``""`` for none)."""
    from . import argv_rules  # argv_rules imports this module

    words = _shell._shell_tokens(" ".join(word.raw for word in cmd.argv))
    return (argv_rules._program_args(words) or ("",))[0]


def _forwards_stdin(cmd: "_commands.ShellCommand") -> bool:
    """*cmd* copies its stdin to its stdout (``cat``, ``tee``): only then does a piped
    shell read its heredoc; ``printf ... <<EOF | bash`` sends printf's output instead."""
    return _program(cmd) in ("cat", "tee")


def _stdin_body(cmd: "_commands.ShellCommand") -> "list[str]":
    """The heredoc body that is *cmd*'s stdin, if its last fd 0 redirection is one."""
    op, index = _stdin_redirect(cmd)
    reads = op.startswith("<<") and not op.startswith("<<<") and index < len(cmd.heredocs)
    return [cmd.heredocs[index].body] if reads else []


def _stdin_redirect(cmd: "_commands.ShellCommand") -> "tuple[str, int]":
    """*cmd*'s last fd 0 redirection operator (``""`` for none) and how many heredocs come
    before it: a later ``</dev/null`` or ``<<`` replaces an earlier one; ``3<<B`` is not fd 0."""
    last, heredocs = ("", 0), 0
    for word, _target in cmd.redirects:
        op = word.raw.lstrip("0123456789")
        if op[:1] == "<" and word.raw[: len(word.raw) - len(op)] in ("", "0"):
            last = (op, heredocs)
        heredocs += op.startswith("<<") and not op.startswith("<<<")
    return last


def _runs_shell(cmd: "_commands.ShellCommand") -> bool:
    """*cmd* is a shell reading its script from stdin (``bash``, ``sudo -u x sh -s``): the
    program behind any wrapper is a shell given no ``-c`` and no script file."""
    from . import argv_rules  # argv_rules imports this module

    words = _shell._shell_tokens(" ".join(word.raw for word in cmd.argv))
    # A launcher that runs nothing (``sudo -l sh <<EOF``) feeds no shell its stdin.
    launched = _launched(words, argv_rules._WRAPPERS)
    if not launched:
        return False
    program, args = _shell._program_basename(launched[0]), launched[1:]
    if program == "busybox" and args:  # busybox's next word is the applet
        program, args = _shell._program_basename(args[0]), args[1:]
    if program not in _LITERAL_SHELLS:
        return False
    rest, from_stdin = iter(args), False
    for arg in rest:
        if arg in _SHELL_VALUE_OPTIONS or arg[:1] in "-+" and arg[1:2] != "-" and arg[-1:] in "oO":
            if next(rest, None) == "noexec" and arg[:1] == "-":
                return False  # ``-o noexec`` checks syntax and runs nothing
        elif arg[:1] == "-" and arg[1:2] != "-" and "n" in arg:
            return False  # ``-n`` checks syntax and runs nothing
        elif arg in ("--help", "--version"):
            return False  # prints and exits without reading stdin
        elif _shell._is_shell_command_flag(arg):
            return False  # ``-c`` wins, even after ``-s``: stdin is its data
        elif arg[:1] not in "-+":
            return from_stdin  # after ``-s`` an argument, else a script file
        elif arg[:1] == "-" and arg[1:2] != "-" and "s" in arg:
            from_stdin = True  # ``-s``: the script is stdin unless a later ``-c``
    return True


#: Characters one floor call may read across the command and all its nested payloads:
#: 16 times ``paths.MAX_SCANNABLE_COMMAND_CHARS``, so a capped input ends well under 1 s.
_WALK_BUDGET_CHARS = 16 * 20 * 1024
#: Shell options that take the next word as their value (``-o posix``).
_SHELL_VALUE_OPTIONS = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})


def _ansi_c_newlines(command: str) -> str:
    """*command* with each ``\\n`` escape in a ``$'…'`` span as a real newline. The
    tokenizer reads that escape as a blank, but a nested shell given it reads a new line."""

    def keep(match: "re.Match[str]") -> str:
        if match.group(1) is None:
            return match.group(0)
        body = re.sub(r"\\(.)", lambda m: "\n" if m.group(1) == "n" else m.group(0), match.group(1))
        return "$'" + body + "'"

    return _ANSI_C_QUOTE_RE.sub(keep, command)


def _expands_nothing(command: str) -> bool:
    """*command* is one command and bash hands it on verbatim: it holds a ``\\$``, every
    ``$`` is single-quoted, and there is no ``"``, backtick or ``\\\\``. Read once per call."""
    if "\\$" not in command or any(mark in command for mark in ('"', "`", "\\\\")):
        return False
    if len(_commands.read_commands(command)) != 1:
        return False
    return all(c.state == 1 for c in _shell._iter_shell_chars(command) if c.char == "$")


def _literal_shell_script(tokens: "list[str]") -> "str | None":
    """The script of exactly ``<shell> -c '<script>'`` or ``<shell> <<< '<script>'``
    (``bash``, ``sh`` …, never ``busybox``). Only that script, in a command that
    :func:`_expands_nothing`, keeps its ``\\$`` literal; any other payload (a forwarded
    ``sed …/e``, ``env -S``, ``xargs``) may be unescaped, so it keeps the fail-closed view."""
    if len(tokens) != 3 or _shell._program_basename(tokens[0]) not in _LITERAL_SHELLS:
        return None
    if tokens[1] != "<<<" and not _shell._is_shell_command_flag(tokens[1]):
        return None
    return tokens[2]


def _command_tokens(text: str, pipelines: bool = False) -> "list[list[str]]":
    """Dequoted argv of each command the shared reader finds in *text*, read every way
    so each reading only adds payloads. The reader alone cuts lines, comments and
    heredoc bodies, so a ``#`` or ``<<`` inside ``${…}`` / ``$[…]`` ends nothing (the
    untracked reading still runs). With *pipelines*, a pipeline whose later stage
    is a shell reading its script from the pipe is also read as its ``echo`` / ``printf``
    stages and its shells joined, so the text printed into that shell is a payload
    (``echo '<script>' | sh``)."""
    out: list[list[str]] = []
    for part in dict.fromkeys((text, _shell._fold_line_continuations(text))):
        for plain in dict.fromkeys((part, _commands.without_substitutions(part))):
            for track in (True, False) if "${" in plain or "$[" in plain else (True,):
                commands = _commands.read_commands(plain, track, heredocs=True)
                for cmd in commands:
                    out.append(
                        _shell._shell_tokens(" ".join(plain[w.start : w.end] for w in cmd.argv))
                    )
                    if "<<<" in plain and (s := cmd.steps):  # its own words, herestring kept
                        out.append(_shell._shell_tokens(plain[s[0].start : s[-1].end]))
                groups = _commands.pipelines(commands) if pipelines and "|" in plain else []
                if groups:  # a quoted substitution body's commands split no stage
                    flat = _commands.read_commands(plain, track, nested=False, heredocs=True)
                    groups += _commands.pipelines(flat) if len(flat) < len(commands) else []
                for pipe in groups:
                    if not any(_runs_shell(c) and not _stdin_redirect(c)[0] for c in pipe[1:]):
                        continue  # no later stage is a shell reading its script from the pipe
                    # the shell reads what a stage prints: ``echo`` / ``printf`` their own
                    # words, a filter its input (``sed 's/^/rm -rf -- /'`` wipes no ``/``)
                    kept = [c for c in pipe if _runs_shell(c) or _program(c) in _PRINTERS]
                    argvs = [" ".join(plain[w.start : w.end] for w in c.argv) for c in kept]
                    if len(argvs := [argv for argv in argvs if argv]) > 1:
                        out.append(_shell._shell_tokens(" | ".join(argvs)))
    return out


def _carrier_home(command: str) -> str:
    """*command* with each ``$HOME`` / ``${HOME}`` its own quoting leaves live as
    :data:`_EXPANDED_HOME`: bash expands it before a nested shell reads the payload, so
    no quote the payload adds keeps it literal (``bash -c "rm -fr '$HOME'"``)."""
    if "$HOME" not in command and "${HOME}" not in command:
        return command
    spans = []
    for cmd in _commands.read_commands(command, heredocs=True):
        for step in cmd.steps:
            if step.state == 1:
                continue  # a single-quoted ``$`` stays literal; an escaped one starts at ``\``
            at = step.start
            after = command[at + 5 : at + 6]
            if command.startswith("${HOME}", at):
                spans.append((at, at + 7))
            elif command.startswith("$HOME", at) and not (after.isalnum() or after == "_"):
                spans.append((at, at + 5))
    for start, end in sorted(set(spans), reverse=True):
        command = command[:start] + _EXPANDED_HOME + command[end:]
    return command


def _rm_wipe_targets_nested(command: str) -> "set[str]":
    """:func:`_rm_wipe_targets` over *command* and each nested-shell payload in it.

    A payload inert in its own command (``echo bash -c '...'``) or an ``eval`` / ``source``
    argument is skipped. A payload is shorter than its parent, so the walk ends.
    """
    kinds: set[str] = set()
    pending, seen = [command], {command}
    verbatim = _expands_nothing(command)
    walked = 0
    while pending:
        source = pending.pop()
        walked += len(source)
        if walked > _WALK_BUDGET_CHARS:  # deep nesting re-reads each suffix: fail closed
            raise RuntimeError(f"rm floor walk passed its budget of {_WALK_BUDGET_CHARS} chars")
        kinds |= _rm_wipe_targets(source)
        if "&>" in source and (split := source.replace("&>", "& >")) not in seen:
            # dash ends the command at that ``&`` and runs the rest, so a launcher that
            # runs nothing before it (``sudo -l x &>/dev/null sh -c '…'``) hides no script
            seen.add(split)
            pending.append(split)
        # a quoted heredoc body keeps its backslash-newlines, so fold only outside bodies
        folded = _shell._fold_line_continuations(
            _without_bodies(source) if "<<" in source else source
        )
        kinds |= _rm_wipe_targets(folded) if folded != source else set()  # bash folds them
        # a ``$(…)`` / backtick span whose output is known is that output (``$HOME$()``)
        try:
            read_out = _commands.substitutions_read_out(source)
        except Exception:  # incl. RecursionError: this reading only adds targets
            read_out = source
        kinds |= _rm_wipe_targets(read_out, starts=False) if read_out != source else set()
        for payload in _heredoc_payloads(source) if "<<" in source else ():
            if len(payload) < len(source) and payload not in seen:
                seen.add(payload)
                pending.append(payload)
        views = (source, _ansi_c_newlines(source)) if "$'" in source else (source,)
        readings = dict.fromkeys((*views, *map(_carrier_home, (*views, folded))))
        for tokens in (t for view in readings for t in _command_tokens(view, pipelines=True)):
            payloads = _shell._nested_shell_payloads(tokens, allow_join=False)
            if not payloads:
                continue
            if "|" not in tokens and _launched(tokens, _wrappers()) is None:
                continue  # ``sudo -l bash -c '…'`` runs no shell, so no script runs
            script = _literal_shell_script(tokens) if source == command and verbatim else None
            programs = _shell._argv_programs(tokens)
            disqualified = _shell._data_consumer_command_disqualified(tokens)
            joined = "\0".join(tokens)
            for payload in dict.fromkeys(payloads):
                spots = [i for i, token in enumerate(tokens) if token == payload]
                # a skip needs no glued copy elsewhere (``bash<<<'x'``)
                spots = spots if joined.count(payload) == len(spots) else []
                if spots and all(_after_shell_verb(tokens, programs, i) for i in spots):
                    continue  # an ``eval`` / ``source`` argument
                if spots and all(
                    _shell._data_consumer_exempt(
                        i, payload, programs, tokens, command_disqualified=disqualified
                    )
                    for i in spots
                ):
                    continue
                literal = payload == script
                payload_views = [payload] if literal else [payload, payload.replace("\\$", "$")]
                if "\\" in payload:  # an ``env -S`` payload reads ``\_`` / ``\t`` as blanks
                    payload_views.append(_ENV_SPLIT_BLANK_RE.sub(" ", payload))
                for view in payload_views:
                    if len(view) < len(source) and view not in seen:
                        seen.add(view)
                        pending.append(view)
    return kinds
