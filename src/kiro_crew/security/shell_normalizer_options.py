"""Shell text reader: the option run of a nested shell's argv.

``bash --rcfile f -x -c '<script>'`` carries its script after a run of options, some of
which take a value, and a redirection can sit glued to an option word. This module
reads that run: which long options take a following word, how many values an option
word consumes, and where the run ends, so the caller finds the word that is the
script.

Part of :mod:`kiro_crew.security.shell_normalizer`, which re-exports every name a
caller imports from it. It reads only :mod:`kiro_crew.security.shell_normalizer_walk`
below it and never imports ``shell_normalizer``. New shell option forms belong here.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .shell_normalizer_walk import _push_token_redirection

if TYPE_CHECKING:
    from collections.abc import Callable


#: The long options before ``-c`` that take a following word as their value.
_SHELL_LONG_VALUE_OPTIONS = frozenset({"--rcfile", "--init-file"})
#: A word that can only be a live redirection: its target has no blank or shell
#: syntax. One that has them may be a dequoted script (``'2>/dev/null <cmd>'``) or
#: a quoted target (``>'a b'``), so :func:`_nested_shell_payloads` reads it both ways.
_PLAIN_REDIRECTION_RE = re.compile(r"(?:\d*|&|\{\w+\})(?:<<-|[<>][<>&|]*)[^\s;|&()<>]*\Z")


#: The leading ``-``/``+`` option-letter run of a token, before any glued redirection,
#: ``=`` value or quote (``-x`` in ``-x>/dev/null``, ``-co`` in ``-co'x'``).
_OPTION_LETTERS_RE = re.compile(r"[-+][A-Za-z0-9]*")


def _shell_option_value_count(token: str, *, bash_mode: bool) -> "int | None":
    """How many FOLLOWING words *token* consumes as option values, or ``None`` when it
    is not an option (so it is the script word).

    bash reads each ``-o`` / ``-O`` in a cluster as taking the next word for its name
    (``-oo pipefail errexit`` is ``-o pipefail -o errexit``); a getopt shell (ksh/zsh)
    glues the name into the token (``-onoclobber``), so it takes none. A glued
    redirection (``-x>/dev/null``) or ``=`` value is part of the token, not an extra
    word. ``-`` / ``--`` are handled by the caller before this is reached.
    """
    if not token or token[0] not in "-+":
        return None
    if token.startswith("--"):
        return 0 if "=" in token else int(token.lower() in _SHELL_LONG_VALUE_OPTIONS)
    letters = _OPTION_LETTERS_RE.match(token).group()[1:]  # type: ignore[union-attr]
    if not letters:
        return None  # ``->x`` and the like are not an option cluster
    if bash_mode:
        return letters.lower().count("o")  # bash reads each ``-o`` as taking a word
    return int(letters[-1] in "oO")  # a getopt shell glues a mid-cluster name


def _shell_option_run(
    tokens: "list[str]",
    start: int,
    limit: int,
    *,
    memo: "dict[int, int]",
    bash_mode: bool,
    emit: "Callable[[int], None] | None",
) -> int:
    """The index where a shell's option run that begins at *start* ends -- its ``-c``
    script word, or ``limit`` when the run has no script -- in one forward walk.

    A shell keeps reading options after ``-c``, so ``bash -c -x '<script>'`` runs
    ``<script>``, the first word that is neither an option (a short cluster, zsh's
    ``-1``, a glued option+redirection ``-x>/dev/null``, or a long ``--word``;
    ``--rcfile`` / ``--init-file`` and each ``-o`` / ``-O`` take a value) nor a
    redirection the outer shell strips wherever it sits. ``emit`` receives every script
    CANDIDATE: the script word itself, and -- the over-approximating safe direction --
    an AMBIGUOUS redirection (a dequoted word the lexer could read as a redirect,
    ``>'a b'``, or as the script, ``'2>/dev/null <cmd>'``). *bash_mode* False follows a
    getopt shell's reading of an ``-o`` name (glued, ``-onoclobber``); the caller unions
    both. *memo* maps each visited position to the run end, so repeated carriers over
    one command (``bash -c -o bash -c -o ... x``) stay O(n) instead of O(n^2); it must
    be the memo built for this same ``bash_mode`` and ``emit`` identity.

    ``emit`` is called once per position across the whole walk graph (its callback
    dedupes), so a later walk that stops at a memoized position misses no candidate the
    earlier walk already emitted there.
    """

    def skip_redirects(j: int) -> int:
        while start <= j < limit:
            is_redirection, consumes = _push_token_redirection(tokens[j])
            if not is_redirection:
                return j
            if emit is not None and not _PLAIN_REDIRECTION_RE.match(tokens[j]):
                emit(j)  # ambiguous: this word could be the script / the value
            j = min(j + 1 + consumes, limit)
        return j

    path: "list[int]" = []
    j = min(start, limit)
    while True:
        if j >= limit:
            end = limit
            break
        if j in memo:
            end = memo[j]
            break
        path.append(j)
        token = tokens[j]
        is_redirection, consumes = _push_token_redirection(token)
        if is_redirection:
            if emit is not None and not _PLAIN_REDIRECTION_RE.match(token):
                emit(j)  # ambiguous redirection: could be the script
            j = min(j + 1 + consumes, limit)
            continue
        if token in ("-", "--"):
            j += 1  # options end; the script is the first operand after the run
            while start <= j < limit and tokens[j] == "--":
                j += 1
            j = skip_redirects(j)
            if emit is not None and j < limit:
                emit(j)
            end = min(j, limit)
            break
        values = _shell_option_value_count(token, bash_mode=bash_mode)
        if values is None:
            if emit is not None:
                emit(j)  # the script word
            end = j
            break
        j = min(j + 1, limit)
        for _ in range(values):  # consume the option's value words
            j = min(skip_redirects(j) + 1, limit)
    for position in path:
        memo[position] = end
    return end
