"""The word helpers the git/tar self-target floor reads through ``argv_floor_ssh``.

Split out of ``argv_floor_ssh`` to keep that file under the 1,600-line working target. This
module holds the reverse of the quoted-separator mask (the ssh floor reads it too), the
outer-quote strip, git's ``-c`` / ``--config`` / ``--config-env`` option reader, the
active-glob word spellings, the masking of git's sq-quote apostrophe escape, the ``%HH``
decoding of a URL authority and a scp-style host, and the environment assignment reader
with the ``export`` prefix a rebuilt command is re-entered with. A change to how one of
these words is read goes here.

``kiro_crew.security.argv_floor`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`). This module reads the separator
sentinels in ``argv_floor_ssh_gate``, below it; ``argv_floor_ssh`` re-exports these names,
so every caller keeps importing them from there.
"""

from __future__ import annotations

import re
import shlex
from typing import TYPE_CHECKING
from urllib.parse import unquote

from ..trust_patterns import ENV_ASSIGNMENT_RE
from .argv_floor_ssh_gate import _QUOTED_SEP_SENTINELS
from .deny_audit_rows import unread

if TYPE_CHECKING:
    from collections.abc import Iterable


_SENTINEL_RE = re.compile("[" + re.escape("".join(_QUOTED_SEP_SENTINELS.values())) + "]")


def _unmask_separators(text: str) -> str:
    """Reverse :func:`_mask_quoted_separators` -- restore the boundary chars."""
    if _SENTINEL_RE.search(text) is None:
        return text
    for sep, sentinel in _QUOTED_SEP_SENTINELS.items():
        text = text.replace(sentinel, sep)
    return text


def _dequoted(text: str) -> str:
    """*text* without its outer quote pair and any unpaired end quote.

    A quote that pairs with one inside (``sh -c "git ls-remote localhost:x"``)
    is kept, so a nested script reaches the carried command's own read whole.
    """
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1]
    while text and text[-1] in "\"'" and text.count(text[-1]) % 2:
        text = text[:-1]
    while text and text[0] in "\"'" and text.count(text[0]) % 2:
        text = text[1:]
    return text


def _git_config_override(tokens: "list[str]", index: int) -> "tuple[str, str, int] | None":
    """Return ``(option, config, consumed)`` for a git config option at *index*."""
    tok = tokens[index]
    if tok in ("-c", "--config", "--config-env"):
        if index + 1 >= len(tokens):
            return None
        return tok, tokens[index + 1], 2
    if tok.startswith("--config-env="):
        return "--config-env", tok[len("--config-env=") :], 1
    if tok.startswith("--config="):
        return "--config", tok[len("--config=") :], 1
    if tok.startswith("-c") and len(tok) > 2:
        return "-c", tok[2:], 1
    return None


def _glob_word_spellings(source: str) -> "tuple[frozenset[str], str]":
    """The de-quoted words of *source*, and those whose glob is active, joined by NUL.

    Read by the shared shell reader (``read_commands``): a ``*?[`` step that is
    live syntax (unquoted, unescaped) is an active glob, so ``l"ocal"*:x`` and
    ``lo\\cal*:x`` have one and ``'local*:x'`` has none.  A quote that opens or
    closes a quoted run is dropped from the word.  A *source* the reader cannot
    read has no words, so every glob in it reads as active (fail closed).
    """
    from .shell_commands import read_commands

    try:
        commands = read_commands(_unmask_separators(source), nested=False)
    except Exception as exc:
        return unread(exc, (frozenset(), ""))
    words: "set[str]" = set()
    active: "list[str]" = []
    for word in (word for command in commands for word in command.words):
        steps = word.steps
        text = "".join(
            s.char for s in steps if s.text not in ("'", '"') or s.state and not s.active
        )
        words.add(text)
        if any(s.active and s.char in "*?[" for s in steps):
            active.append(text)
    return frozenset(words), "\0".join(active)


def _mask_sq_apostrophes(source: str) -> "tuple[str, bool]":
    """*source* with each ``'\\''`` inside an open quote masked, and whether *source*
    ends inside a quote.

    The quote state is ``_mask_quoted_separators``'s, the scan that decides which
    separators are data, so a ``'\\''`` is masked only where that scan is inside a
    quote: in a single quote it is git's sq-quote apostrophe escape (close,
    ``\\'``, reopen) and the quote stays open; in a double quote
    (``GIT_CONFIG_PARAMETERS="'a=it'\\''s'"``) its apostrophes are data.  Outside a
    quote, ``x'\\''abc'`` is ``x``, the quoted ``\\``, then ``'abc'``, and is copied as
    typed so the quote it opens closes.
    """
    out: "list[str]" = []
    quote: "str | None" = None
    i = 0
    while i < len(source):
        ch = source[i]
        if quote is not None and source.startswith("'\\''", i):
            out.append("\ue100")
            i += 4
            continue
        width = 1
        if quote is None:
            if ch == "\\":
                width = 2
            elif ch in "'\"":
                quote = ch
        elif quote == '"' and ch == "\\" and source[i + 1 : i + 2] in ('"', "\\", "$", "`"):
            width = 2
        elif ch == quote:
            quote = None
        out.append(source[i : i + width])
        i += width
    return "".join(out), quote is not None


def _decode_url_authority(url: str) -> str:
    """*url* with ``%HH`` escapes resolved in the authority only.

    git percent-decodes the host of a URL authority before dialing it
    (``ssh://local%68ost/x`` reaches ``localhost``), so the literal self check
    must read the decoded host.  Only the authority -- between ``//`` and the
    next ``/`` -- is decoded; a ``%`` in the path is left alone.
    """
    marker = url.find("://")
    if marker < 0:
        return url
    start = marker + len("://")
    end = url.find("/", start)
    if end < 0:
        end = len(url)
    authority = url[start:end]
    if "%" not in authority:
        return url
    return url[:start] + unquote(authority) + url[end:]


def _decode_scp_host(operand: str) -> str:
    """*operand* (``[user@]host:path``) with ``%HH`` resolved in the host part only."""
    if operand.startswith("["):
        close = operand.find("]")
        if close > 0:
            return "[" + unquote(operand[1:close]) + "]" + operand[close + 1 :]
    head, sep, rest = operand.partition(":")
    if not sep or "%" not in head:
        return operand
    return unquote(head) + sep + rest


def _env_assignment(stripped_tok: str) -> "tuple[str, str] | None":
    """``(name, value)`` of any ``NAME=value`` word, the name lowered, else None.

    The parser ``_FrameEnvironment`` reads git's environment with: every
    variable counts (``GIT_SSH*``, the numbered ``GIT_CONFIG_*`` config, and
    any name a ``--config-env`` points at).
    """
    if not ENV_ASSIGNMENT_RE.match(stripped_tok):
        return None
    name, _, value = stripped_tok.partition("=")
    return name.lower(), value


def _is_env_name(name: str) -> bool:
    """True if a bare ``export`` operand *name* is a variable name."""
    return ENV_ASSIGNMENT_RE.match(name + "=") is not None


def _exported_environment(env: "dict[str, list[str]]", extra: "Iterable[str]" = ()) -> str:
    """Shell text exporting every value in *env* (and the *extra* assignments).

    A rebuilt command is re-entered as text, so the environment the invocation
    runs with leads it as ``export NAME=value …;``: every value kept under a
    name is exported, the way ``_FrameEnvironment`` keeps them all.
    """
    assignments = [
        name + "=" + shlex.quote(_unmask_separators(value))
        for name, values in env.items()
        for value in values
    ]
    assignments.extend(extra)
    return "export " + " ".join(assignments) + "; " if assignments else ""
