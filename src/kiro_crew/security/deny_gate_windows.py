"""The whole command with each Windows-suffixed program word read as Windows runs it.

Windows runs ``curl.exe`` as ``curl``; :mod:`kiro_crew.security.deny_gate` matches this
view after the raw command, for the rows that span a separator. On Windows it also judges
:func:`script_block_view` first, the command with blanks added beside its braces.
Every submodule a function reads, other than ``shell_normalizer``, is imported when the
function runs, so importing this module loads none of them.
"""

from __future__ import annotations

import logging

from .shell_normalizer import _WIN_PROGRAM_SUFFIXES, _strip_win_program_suffix

logger = logging.getLogger("kiro_crew.security")


def _suffixed_program_words(text: str) -> set[str]:
    """The program words of *text* that end in ``.exe``, ``.cmd`` or ``.bat``.

    The program word of every command (``argv_rules._win_program_index``), at the top level
    and in every nested literal shell payload, as the parser reads it.
    """
    from . import argv_floor, argv_rules
    from . import shell_normalizer as shell

    words: set[str] = set()
    for source in {text, *argv_floor._shell_payload_sources(text)}:
        for piece in shell._CMD_SPLIT_RE.split(source):
            tokens = shell._shell_tokens(piece)
            at = argv_rules._win_program_index(tokens)
            if at is not None and _strip_win_program_suffix(tokens[at]) != tokens[at]:
                words.add(tokens[at])
    return words


def continued_lines_joined(text: str) -> str:
    """*text* with each line that ends in a cmd or PowerShell continuation joined to the next.

    cmd drops a ``^`` that ends a line, with the line end. PowerShell reads a backtick that
    ends a line after a blank, with the line end, as a blank; right after a word, as at the
    end of a code span in a commit message, it escapes the next character (the LF, or the CR
    of a CRLF) into that word instead (Windows PowerShell 5.1). ``kirocrew ^``, or ``kirocrew``
    with a blank and a backtick, with ``stop`` on the next line runs ``kirocrew stop`` there.
    Quotes are not read: a mark that ends a line inside a string is joined too.
    """
    text = text.replace("^\r\n", "").replace("^\n", "")
    out, at = [], 0
    while (i := text.find("`", at)) >= 0:
        end = 2 if text.startswith("\r\n", i + 1) else 1 if text.startswith("\n", i + 1) else 0
        if end and (i == 0 or text[i - 1].isspace()):
            out.append(text[at:i] + " ")
            at = i + 1 + end
        else:
            out.append(text[at : i + 1])
            at = i + 1
    return "".join(out) + text[at:]


def _unsuffixed_whole_views(lower: str) -> list[str]:
    """*lower*, already lowercase, with each Windows-suffixed program word read bare: a
    one-view list, empty when that view is *lower*.

    Each suffixed program word ``_suffixed_program_words`` finds (top level and nested
    literal payloads) is read bare wherever it is written and not followed by a letter,
    digit or ``_``, an argument spelled the same (``curl.exe … -o curl.exe``) included, so
    a nested script's spelling (``bash -c "curl.exe \\"…\\"" | sh``) and a pipe outside it
    read as their bare twins. Where the word goes on (``os.execvp(`` under a program word
    ``os.exe``) it stays as written. The view is matched after the raw string, so it adds
    refusals and never an allow. It is of the whole command because a row that spans a
    separator (``curl .* \\| sh``) is in no segment's view. A failure returns ``[]``: this
    runs in the permission gate, so it costs the view, never the call.
    """
    if not any(s in lower for s in _WIN_PROGRAM_SUFFIXES):
        return []
    view = lower
    try:
        # Longest word first; an occurrence a word character follows keeps its suffix.
        for word in sorted(_suffixed_program_words(lower), key=lambda w: (-len(w), w)):
            bare, parts = _strip_win_program_suffix(word), view.split(word)
            view = parts[0]
            for part in parts[1:]:
                view += (word if part[:1].isalnum() or part[:1] == "_" else bare) + part
    except Exception:
        logger.debug("unsuffixed view failed; raw text only", exc_info=True)
        return []
    return [view] if view != lower else []


def script_block_view(text: str) -> str:
    """*text* with blanks added beside its braces.

    PowerShell opens a script block at ``{`` and closes it at ``}`` with or without a space,
    so ``&{x}`` runs ``x`` while the shared reader takes ``{x`` for a program word. One pass
    that reads no quotes, comments or here-strings. A backtick with the character after it,
    ``{}``, a ``${name}`` whose name is only letters, digits, ``_`` and ``:``, and the ``${``
    of any other ``${`` stay as written; a ``$`` right after a ``$`` starts no ``${``. Every
    other ``{`` gets a blank after it where it touches a character that is not a blank, and
    one before it only where it touches ``&``, ``.`` or ``$``, the words the shared reader
    would keep it in (``&{x}``, ``.{x}``, ``$${x}``), so ``$HOME/*{a,b}`` keeps its prefix
    as one word; every other ``}`` gets a blank before it where it touches one, and none
    after it.
    """
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "`":
            ch, i = text[i : i + 2], i + 1
        elif text.startswith("${", i) and text[i - 1 : i] != "$":
            end = i + 2
            while end < n and (text[end].isalnum() or text[end] in "_:"):
                end += 1
            if end > i + 2 and text[end : end + 1] == "}":
                ch, i = text[i : end + 1], end
            else:
                ch, i = "${", i + 1
        elif text.startswith("{}", i):
            ch, i = "{}", i + 1
        elif ch in "{}":
            last = out[-1][-1] if out else " "
            before = " " if (last in "&.$" if ch == "{" else not last.isspace()) else ""
            after = " " if ch == "{" and text[i + 1 : i + 2].strip() else ""
            ch = before + ch + after
        out.append(ch)
        i += 1
    return "".join(out)
