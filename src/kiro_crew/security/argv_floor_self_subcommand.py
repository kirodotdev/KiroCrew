"""The product CLI's own privileged subcommands, one floor predicate per verb.

Each predicate refuses the product CLI as the argv's own program with its leading
subcommand words, behind interposed global options and the shell dressing the self floor
reads (``_matches_self_subcommand``). ``restart``, ``update``, ``gateway restart``,
``stop``, ``service uninstall``, ``cloud <destructive>``, ``skills authority-retire``,
``cron remove`` and ``grants approve|resume`` each run a privileged self-action.

``kiro_crew.security.argv_floor`` serves every name defined here. This module reads the
self floor's subcommand matcher below it, and nothing else of the floor.
"""

from __future__ import annotations

import fnmatch
import re

from .argv_floor_self import _matches_self_subcommand

_SELF_CLOUD_DESTRUCTIVE_VERBS: frozenset[str] = frozenset(
    {"destroy", "stop", "start", "launch", "connect", "tunnel", "login", "logout"}
)
_SELF_GRANTS_OWNER_VERBS: frozenset[str] = frozenset({"approve", "resume"})


def _is_self_restart(text_lower: str) -> bool:
    """``kirocrew restart`` behind any shell dressing of interposed flags."""
    return _matches_self_subcommand(text_lower, ("restart",))


def _is_self_update(text_lower: str) -> bool:
    """``kirocrew update`` behind any shell dressing of interposed flags."""
    return _matches_self_subcommand(text_lower, ("update",))


def _is_self_gateway_restart(text_lower: str) -> bool:
    """``kirocrew gateway restart`` behind any shell dressing of interposed flags."""
    return _matches_self_subcommand(text_lower, ("gateway", "restart"))


def _is_self_cloud_destructive(text_lower: str) -> bool:
    """``kirocrew cloud <destructive>`` behind any shell dressing of interposed flags."""
    return _matches_self_subcommand(text_lower, ("cloud", _SELF_CLOUD_DESTRUCTIVE_VERBS))


def _is_self_stop(text_lower: str) -> bool:
    """``kirocrew stop`` behind any shell dressing of interposed flags."""
    return _matches_self_subcommand(text_lower, ("stop",))


def _is_self_service_uninstall(text_lower: str) -> bool:
    """``kirocrew service uninstall`` behind interposed shell dressing.

    The ``service uninstall`` subcommand stops the gateway's service and removes it,
    so it belongs with the stop family rather than the restart one.
    """
    return _matches_self_subcommand(text_lower, ("service", "uninstall"))


def _is_self_skills_authority_retire(text_lower: str) -> bool:
    """``kirocrew skills authority-retire`` behind interposed shell dressing."""
    return _matches_self_subcommand(text_lower, ("skills", "authority-retire"))


def _is_self_cron_remove(text_lower: str) -> bool:
    """``kirocrew cron remove`` behind interposed shell dressing."""
    return _matches_self_subcommand(text_lower, ("cron", "remove"))


_SHELL_WORD_DRESSING_RE = re.compile(r"\$\{[^}$]*\}|\$[a-z_0-9]*|%[^%]*%|![^!]*!|[`^]")
_SHELL_WORD_UNSURE_RE = re.compile(r"[$`^{}*?\[\]%()@!]")


def _read_command_word(word: str) -> "tuple[str, bool]":
    """*word* as the shell would most plausibly hand it to the CLI, and whether that is sure.

    The tokenizer has already taken off quotes and backslashes. What it leaves is the
    dressing each shell removes itself before the program runs: a ``$name`` or
    ``${name}`` (bash, zsh), a ``%name%``, ``!name!`` or ``^`` (cmd.exe) or a backtick
    (PowerShell). The reading drops them, as if a variable were unset. A word that held
    any of them, a glob, a brace list, an ``@`` or a parenthesised expression
    (PowerShell, extglob, zsh qualifiers) is not read surely.
    """
    return _SHELL_WORD_DRESSING_RE.sub("", word), bool(_SHELL_WORD_UNSURE_RE.search(word))


def _may_read_as_grants(raw: str, word: str) -> bool:
    """Whether an unsure first operand could reach the CLI as ``grants``.

    Its letters may spell it (``{grants,x}``, ``(gr+ants)``) or, as a glob holding a
    letter of it, it may match it (``gr*s``). A glob with none of its letters (``*``,
    ``??????``) may match it too; then an owner verb read surely after it is refused.
    """
    if "grants" in re.sub(r"[^a-z]", "", word):
        return True
    return bool(re.search(r"[grants]", raw)) and _glob_may_match_grants(raw)


def _glob_may_match_grants(raw: str) -> bool:
    """Whether the glob *raw* may match ``grants``; a very long glob is taken as matching.

    shortcut: fnmatch compiles the whole word, which costs more than linear on a long
    ``[`` class; no glob a person types to name ``grants`` comes near 256 characters.
    """
    return len(raw) > 256 or fnmatch.fnmatchcase("grants", raw)


def _grants_words_reach_owner_verb(words: "list[str]") -> bool:
    """Whether *words* (the CLI's words, ``-`` words kept) can run an owner verb.

    The first operand must be ``grants``. After it, any ``-`` word without ``=`` may
    take the next word as its value, whatever its spelling (``--port``, an argparse
    abbreviation such as ``--po``, a flag this floor does not know), so both readings
    are taken: a word right after such a flag may be skipped as a value, and any other
    operand ends the search. One pass: a word is skippable only right after a flag.

    Each word is compared as the shell reads it (``_read_command_word``). Once the
    words name ``grants``, an operand that is not read surely counts as an owner verb:
    the line is refused rather than guessed at.
    """
    seen_grants = False
    by_glob = False  # ``grants`` was only a glob's match: later words count when read surely
    after_flag = False
    for raw in words:
        if not raw:
            continue
        word, unsure = _read_command_word(raw)
        if word.startswith("-"):
            if unsure and seen_grants and not by_glob:
                return True
            after_flag = "=" not in word
            continue
        if not seen_grants:
            if not word:  # only an expansion: unset, the shell drops it
                continue
            if unsure and _may_read_as_grants(raw, word):
                return True
            if unsure and _glob_may_match_grants(raw):
                seen_grants = by_glob = True
                after_flag = False
                continue
            if word != "grants":
                return False
            seen_grants = True
        elif (unsure and not by_glob) or word in _SELF_GRANTS_OWNER_VERBS:
            return True
        elif not after_flag:
            return False
        after_flag = False
    return False


# The product CLI as a command (at the start of the line, after a separator or an
# opening brace or parenthesis, behind an optional ``cmd /c`` or ``powershell -c``,
# quoted or not) whose first non-flag operand is a parenthesised word, or ``grants``
# followed by one: PowerShell evaluates ``('gr'+'ants')`` as an argument, and the
# tokenizer ends the argv at ``(``, so those words are not read.
_SELF_GRANTS_PAREN_RE = re.compile(
    # ``[^\S\n]`` is a blank that is not a newline, so no match runs past its own line.
    r"(?:^|[;&|\n{(])[^\S\n]*[\"']?"
    r"(?:(?:cmd(?:\.exe)?|pwsh|powershell(?:\.exe)?)[^\S\n]+(?:[-/][^\s;&|\n({]*[^\S\n]+)*[\"']?)?"
    r"(?:[^\s;&|\n\"'({]*[/\\])?(?:kiro[-._]?crew(?:\.exe)?|python3?[^\S\n]+-m[^\S\n]+kiro_crew)"
    r"(?P<before>[^\S\n][^;&|\n({]*)\("
)
_GRANTS_LETTERS_RE = re.compile(r"g\W{0,4}r\W{0,4}a\W{0,4}n\W{0,4}t\W{0,4}s")
_OWNER_VERB_LETTERS_RE = re.compile(
    r"a\W{0,4}p\W{0,4}p\W{0,4}r\W{0,4}o\W{0,4}v\W{0,4}e|r\W{0,4}e\W{0,4}s\W{0,4}u\W{0,4}m\W{0,4}e"
)
_COMMAND_END_RE = re.compile(r"[;&|\n]")


def _close_paren(text_lower: str, start: int, stop: int) -> int:
    """Index of the ``)`` closing the ``(`` just before *start*, or -1 before *stop*."""
    depth = 1
    for i in range(start, stop):
        ch = text_lower[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _paren_first_operand_reaches_owner_verb(text_lower: str, start: int, stop: int) -> bool:
    """A parenthesised first operand: refused only when the words may still run a verb.

    When the parentheses hold ``grants``, the words after the ``)`` are read as the words
    after it; an owner verb's letters inside refuse too, since PowerShell hands an array's
    items to the program as separate words. When they do not, they may hand over nothing,
    so the words after the ``)`` are read as the CLI's own. Prose such as
    ``kirocrew (the CLI) now ...`` runs either way.
    """
    close = _close_paren(text_lower, start, stop)
    if close < 0:
        return bool(_GRANTS_LETTERS_RE.search(text_lower, start, stop))
    inside = False
    for m in _GRANTS_LETTERS_RE.finditer(text_lower, start, stop):
        if m.start() >= close:
            break
        if m.end() > close:  # ``(g)rants``: the letters run across the ``)``
            return True
        inside = True
    after = [w.strip("\"'") for w in text_lower[close + 1 : stop].split()]
    if not inside:  # ``(@())`` may hand over nothing: the words after it are the CLI's
        return _grants_words_reach_owner_verb(after)
    if _OWNER_VERB_LETTERS_RE.search(text_lower, start, close):
        return True
    return _grants_words_reach_owner_verb(["grants", *after])


def _grants_in_parenthesised_args(text_lower: str) -> bool:
    """True when a CLI command's grants word or verb sits in a parenthesised argument."""
    searched_end = -1  # a later start in the same command only searches less of it
    for m in _SELF_GRANTS_PAREN_RE.finditer(text_lower):
        operands = [w.strip("\"'") for w in m["before"].split() if not w.startswith("-")]
        if operands == ["grants"]:
            return True
        if operands:
            continue
        if m.end() <= searched_end:
            continue
        end = _COMMAND_END_RE.search(text_lower, m.end())
        stop = end.start() if end else len(text_lower)
        searched_end = stop
        if _paren_first_operand_reaches_owner_verb(text_lower, m.end(), stop):
            return True
    return False


# ``--opt="$name"`` or ``--opt="${name}"``: glued by ``=`` and wholly in double quotes,
# so the shell hands it over as one word whatever the variable holds.
_QUOTED_OPTION_VALUE_RE = re.compile(
    r"(?<=\s)(--?[a-z0-9][a-z0-9-]*)=\"\$(?:\{[a-z0-9_]+\}|[a-z0-9_]+)\"(?=[\s;&|)]|$)"
)


def _is_self_grants_approve(text_lower: str) -> bool:
    """``kirocrew grants approve|resume`` (an app's credential, a paused grant back)."""
    if _grants_in_parenthesised_args(text_lower):
        return True
    return _matches_self_subcommand(
        _QUOTED_OPTION_VALUE_RE.sub(r"\1=x", text_lower),
        ("grants", _SELF_GRANTS_OWNER_VERBS),
        _grants_words_reach_owner_verb,
    )
