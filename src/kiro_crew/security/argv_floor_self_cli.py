"""How the self floors read the product CLI's own leading words.

The CLI parses its argv with argparse, which picks the subcommand from the first word
after the top-level flags; every later word belongs to that subcommand.
:func:`_operands_lead_with` matches a floor's subcommand words against those operands, and
:func:`_written_chat_lead` tells the credential-mint floor which CLI word of a command line
selects ``chat`` as written, so a word of its message is not the ``token`` subcommand.

``kiro_crew.security.argv_floor`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`). This module reads the shell reader
below it and nothing of the floors.
"""

from __future__ import annotations

from . import shell_normalizer as _shell_normalizer

#: Characters a plain word of an assignment value, of the program word or of a word after
#: it (``_only_arguments_follow``) may hold only inside the forms the readers parse: a
#: blank ends the word, as do a newline, ``;`` and ``&&`` after an assignment value, and
#: any other one stops the reading; a quoted part of the program word may hold only a
#: blank of them. A glob character could expand the program word into other words.
_WORD_STOP = frozenset(" \t\n;&|()<>'\"\\$`#{}*?[]")


def _operands_lead_with(operands: "list[str]", spec: "tuple[object, ...]") -> bool:
    """True if *operands* begins with the subcommand sequence *spec*.

    Each element of *spec* is an exact word, or a ``frozenset`` of accepted words
    (used for ``cloud <one of the destructive lifecycle subcommands>``).
    """
    if len(operands) < len(spec):
        return False
    for got, want in zip(operands, spec):
        if isinstance(want, frozenset):
            if got not in want:
                return False
        elif got != want:
            return False
    return True


def _quoted_end(source: str, k: int) -> int:
    """End of the quoted string opening at *k*, or -1 if it is open or expands anything.

    A single-quoted string is literal. A double-quoted one counts only without ``\\``,
    ``$`` or a backtick, so neither runs anything nor hides where it ends.
    """
    quote = source[k]
    end = source.find(quote, k + 1)
    if end < 0 or (quote == '"' and any(c in "\\$`" for c in source[k + 1 : end])):
        return -1
    return end + 1


def _substitution_end(source: str, k: int) -> int:
    """End of the ``$( )`` opening at *k*, or -1 unless its body is plain words and quotes.

    The body runs in a subshell, so no function or alias it defines reaches the shell that
    runs a later word of the line. A body holding a parenthesis, an expansion, an escape,
    a brace, a comment or an unquoted ``case`` word (each pattern of one ends in a ``)`` of
    its own) is not read, so the closing ``)`` found is the one bash closes it with.
    """
    k += 2
    plain: "list[str]" = []  # the body unquoted, each quoted string as one ``'``
    while k < len(source):
        c = source[k]
        if c == ")":
            words = "".join(plain).translate(str.maketrans(";&|", "   ")).split()
            return -1 if "case" in words else k + 1
        if c in "'\"":
            k = _quoted_end(source, k)
            if k < 0:
                return -1
            plain.append("'")
        elif c in "(\\$`#{}":
            return -1
        else:
            plain.append(c)
            k += 1
    return -1


def _assignment_prefix_end(source: str) -> int:
    """Offset of the first word after the plain assignments that open *source*, or -1.

    Each word read is ``NAME=value``, followed by a blank, ``;``, ``&&`` or a newline, and
    blanks and newlines before a word are skipped, as bash reads empty lines and a list
    continued after ``&&``. A value is plain characters, quoted strings and ``$( )``
    substitutions as the helpers above read them; anything else returns -1. Such a word
    defines no function or alias in the shell that runs the next word.
    """
    pos, n = 0, len(source)
    while True:
        while pos < n and source[pos] in " \t\n":
            pos += 1
        k = pos
        while k < n and (source[k].isascii() and source[k].isalnum() or source[k] == "_"):
            k += 1
        if k == pos or source[pos].isdigit() or k >= n or source[k] != "=":
            return pos
        k += 1
        while k < n and source[k] not in " \t\n;&":
            if source[k] in "'\"":
                k = _quoted_end(source, k)
            elif source.startswith("$(", k):
                k = _substitution_end(source, k)
            elif source[k] in _WORD_STOP:
                return -1
            else:
                k += 1
            if k < 0:
                return -1
        while k < n and source[k] in " \t":
            k += 1
        if source.startswith("&&", k):
            k += 2
        elif k < n and source[k] in ";\n":
            k += 1
        pos = k


def _only_arguments_follow(source: str, k: int) -> bool:
    """True if ``source[k:]`` holds only words that a non-interactive bash reads as arguments.

    A word is characters outside ``_WORD_STOP`` other than ``!``, single-quoted strings, and
    double-quoted strings with no backslash or backtick whose every ``$`` starts a NAME. None
    of them runs or ends a command, so every word to the end of the line (trailing blanks and
    line ends aside) belongs to the command before *k*. A ``!`` outside single quotes, which an
    interactive bash expands from its history, and a CR inside the line keep the scan too.
    """
    source = source.rstrip(" \t\r\n")
    if "\r" in source[k:]:
        return False
    while k < len(source):
        c = source[k]
        if c in "'\"":
            end = source.find(c, k + 1)
            body = source[k + 1 : end] if c == '"' else ""
            # Each ``$`` must start a NAME: ``$(``, ``${`` or ``$$`` could run or hide more.
            names = [p[:1] for p in body.split("$")[1:]]
            if (
                end < 0
                or "\\" in body
                or "`" in body
                or "!" in body
                or not all(x == "_" or x.isascii() and x.isalpha() for x in names)
            ):
                return False
            k = end + 1
        elif c in _WORD_STOP and c not in " \t" or c == "!":
            return False
        else:
            k += 1
    return True


def _written_chat_lead(source: str, tokens: "list[str]") -> int:
    """Index in *tokens* of the CLI word whose written ``chat`` the mint scan stops at, or -1.

    *source* is a whole command line as typed, lowered, and *tokens* the resolved argv the
    floor walks for it. The chat command has to end the line with words that only expand
    to its arguments (``_only_arguments_follow``); anything else after it keeps the whole
    scan. The CLI word has to open the line, after only plain assignments
    (``_assignment_prefix_end``): a function, an alias, ``eval`` or a wrapper there could
    run something else under that name. It is one word of plain characters and quoted
    parts that expand nothing. It and the ``chat`` right after it must be the words of
    *source* as written (quotes removed, nothing expanded) at the same positions, so a
    word the resolver made from a variable, an alias or a function keeps the floor's whole
    reading. So does a source holding ``<<``, whose here-document reading tokenizes the
    text differently. The resolver splits only an assignment word glued to an operator, so
    a written list as long as *tokens* is split at the same places and its words line up
    with them.
    """
    from kiro_crew.security import guest_platform as _guest_platform

    # A Windows hook can run the command under cmd.exe or PowerShell, which read quotes, a CR
    # and a backslash-newline differently, so the bash reading below may be the wrong shell.
    if _guest_platform.reads_windows():
        return -1
    n = _shell_normalizer
    # Bash removes a backslash-newline while it lexes, outside single quotes.
    source = n._fold_line_continuations(source)
    # kiro-cli titles a shell call ``Running: <command>`` and the hook judges that title
    # too, so one such prefix is read past, as the deny tiers do (*source* is lowered).
    lead = len("running: ") if source.startswith("running: ") else 0
    start = -1 if "<<" in source else _assignment_prefix_end(source[lead:])
    if start < 0:
        return -1
    start += lead
    end, word = start, ""
    while end < len(source) and source[end] not in " \t":
        if source[end] in "'\"":
            k = _quoted_end(source, end)
            if k < 0:
                return -1
            part = source[end + 1 : k - 1]
            if any(c in _WORD_STOP and c not in " \t" or c == "!" for c in part):
                return -1
            word, end = word + part, k
        elif source[end] in _WORD_STOP:
            return -1
        else:
            word, end = word + source[end], end + 1
    if not word or source[end : end + 1] not in (" ", "\t"):
        return -1
    i = len(n._split_glued_operators(n._self_tokens(source[:start], resolve=False)))
    written = n._split_glued_operators(n._self_tokens(source, resolve=False))
    j = i + 1
    if (
        len(written) != len(tokens)
        or j >= len(tokens)
        or tokens[j] != "chat"
        or written[i] != word
        or not n._is_self_program(written[i])
        or written[i : j + 1] != tokens[i : j + 1]
        or not _only_arguments_follow(source, end)
    ):
        return -1
    return i
